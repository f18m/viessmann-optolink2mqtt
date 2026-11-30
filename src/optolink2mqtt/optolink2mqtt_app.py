"""
optolink2mqtt_app.py
----------------
Optolink2Mqtt main application class
Copyright (C) 2026 Francesco Montorsi

Licensed under the GNU GENERAL PUBLIC LICENSE, Version 3 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    https://www.gnu.org/licenses/gpl-3.0.html

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
"""

import argparse
import logging
import queue
import sched
import signal
import socket
import termios
import threading
import time
from typing import Dict, List, Optional, Tuple

import paho.mqtt.client as paho  # pip install paho-mqtt
import serial

from .cli import parse_args
from .config import Config
from .datetime_bcd import parse_timezone
from .enhanced_mqtt_client import EnhancedMqttClient
from .optolink_interface import (
    OptolinkConnectionFailed,
    OptolinkInterface,
    OptolinkReinitializationRequired,
)
from .optolinkvs2_register import OptolinkVS2Register


class Optolink2MqttApp:

    MAX_PENDING_MESSAGES = 1000

    HIGH_SCHEDULER_PRIORITY = 1
    NORMAL_SCHEDULER_PRIORITY = 10
    LOW_SCHEDULER_PRIORITY = 100

    def __init__(self) -> None:
        # the app is composed by 4 major components:
        self.config = None  # instance of Config
        self.message_queue = queue.Queue(Optolink2MqttApp.MAX_PENDING_MESSAGES)
        self.enhanced_mqtt_client = None  # instance of EnhancedMqttClient
        self.scheduler = None  # instance of sched.scheduler
        self.optolink_interface = None  # instance of OptolinkInterface
        self.last_logged_status = (None, None, None)

        # set by request_stop() (e.g. on SIGTERM/SIGINT) to leave the main loop;
        # all waits in the main loop go through this event so they wake up immediately
        self.keep_running = False
        self._stop_event = threading.Event()

        # dict of OptolinkVS2Register instances keyed by their COMMAND TOPIC
        self.register_list_by_cmd_topic = {}

        # the registers sharing the same (address, length), which are read from the device
        # once and decoded for each of them, e.g. different byte_filter slices of a register
        self.read_groups: Dict[Tuple[int, int], List[OptolinkVS2Register]] = {}

    def log_status(self) -> None:
        """
        Logs summary of how well this app is running.
        """

        logging.info(
            f"optolink2mqtt status: "
            f"{self.enhanced_mqtt_client.get_human_friendly_stats()}"
            f"{self.optolink_interface.get_human_friendly_stats()}"
        )

    def _sample_read_group(self, regs: List[OptolinkVS2Register]) -> int:
        """
        Reads once the register shared by the given entries (same address and length),
        then decodes and publishes on MQTT the value of each of them.
        Returns the number of values published.
        """

        rawdata = self.optolink_interface.sample_register_rawdata(regs[0])
        if rawdata is None:
            self.enhanced_mqtt_client.publish_status_metrics(
                self.optolink_interface.get_total_errors()
            )
            return 0

        npublished = 0
        for reg in regs:
            # publish on MQTT the "value" obtained from the raw data
            value = reg.get_value_from_rawdata(rawdata)
            if value is not None:
                self.enhanced_mqtt_client.publish(reg.get_mqtt_state_topic(), value)
                npublished += 1
        return npublished

    def _sample_all_registers(self) -> None:
        """
        Samples all registers and publishes their values on MQTT.
        """

        nregs = 0
        for regs in self.read_groups.values():
            nregs += self._sample_read_group(regs)
        logging.info(f"Sampled {nregs} registers successfully and published on MQTT")

    @staticmethod
    def on_schedule_timer(
        app: "Optolink2MqttApp", regs: List[OptolinkVS2Register]
    ) -> None:
        """
        Callback invoked by the scheduler when it's time to read a register, shared by
        the given entries.
        Please note that this is a static method, so all data must be accessed
        through the 'app' parameter.

        IMPORTANT: since this callback is also self-requeuing, the main body should
        call this only once per read group.
        """

        logging.debug(
            f"Optolink2MqttApp.on_schedule_timer(names={[r.name for r in regs]}, addr=0x{regs[0].address:02x})",
        )

        # reschedule next occurrence for this register; Config ensures that all the
        # entries of a read group have the same sampling period
        app.scheduler.enter(
            regs[0].get_next_occurrence_in_seconds(),
            Optolink2MqttApp.NORMAL_SCHEDULER_PRIORITY,
            Optolink2MqttApp.on_schedule_timer,
            (app, regs),
        )

        # sample the register after scheduling the next occurrence
        app._sample_read_group(regs)
        return

    @staticmethod
    def on_log_timer(app: "Optolink2MqttApp") -> None:
        """
        Periodically prints the status of optolink2mqtt
        """

        new_status = (
            app.enhanced_mqtt_client.get_num_disconnects(),
            app.optolink_interface.get_total_rx_frames(),
            app.optolink_interface.get_total_errors(),
        )
        if new_status != app.last_logged_status:
            app.enhanced_mqtt_client.publish_status_metrics(new_status[2])

            # publish status on log
            app.log_status()

            app.last_logged_status = new_status

        # reschedule next occurrence for status log
        log_period_sec = int(app.config.config["logging"]["report_status_period_sec"])
        app.scheduler.enter(
            log_period_sec,
            Optolink2MqttApp.LOW_SCHEDULER_PRIORITY,
            Optolink2MqttApp.on_log_timer,
            tuple([app]),
        )
        return

    @staticmethod
    def get_embedded_version() -> str:
        """
        Returns the embedded version of optolink2mqtt, forged at build time
        by the "hatch-vcs" plugin.

        In particular the "hatch-vcs" plugin writes a _optolink2mqtt_version.py file
        that contains a 'version' variable with the version string.
        """

        from ._optolink2mqtt_version import version as __version__

        return __version__

    def _publish_connection_status(self, force: bool = False) -> None:
        """
        Publishes (retained) the Optolink connection status when it changes
        or when a new MQTT connection was established.
        """
        self.enhanced_mqtt_client.publish_optolink_connection_status(
            self.optolink_interface.is_connected(), force
        )

    def request_stop(self, reason: str) -> None:
        """
        Asks the main loop to exit: run() then disconnects cleanly from the MQTT broker.
        Safe to call from a signal handler.
        """
        logging.warning(f"{reason}: stopping optolink2mqtt")
        self.keep_running = False
        self._stop_event.set()

    def _on_stop_signal(self, signum: int, frame) -> None:
        self.request_stop(f"{signal.Signals(signum).name} received")

    def _wait(self, delay_sec: float) -> bool:
        """
        Waits up to delay_sec seconds, returning early (True) if a stop was requested.
        """
        return self._stop_event.wait(delay_sec)

    def setup(self, args: Optional[argparse.Namespace] = None) -> int:
        """
        Application setup, for the "run" mode.
        args are the parsed command line arguments; when None, sys.argv is parsed.
        Returns 0 on success, -1 when the process must exit successfully right away
        (e.g. --version), or a positive exit code on failure:
        2 = the config file cannot be loaded, 3 = no registers to poll,
        4 = invalid register definition.
        """

        if args is None:
            args = parse_args()
        if args.version:
            print(f"Version: {Optolink2MqttApp.get_embedded_version()}")
            return -1

        # start with DEBUG logging level till we load the config file:
        logging.basicConfig(level=logging.DEBUG)

        # read config file:
        self.config = Config()
        try:
            self.config.load()
        except Exception as e:
            logging.error(f"Cannot load configuration: {e}. Aborting.")
            return 2

        self.config.apply_logging_config()

        #
        # hello message
        #

        logging.info(
            f"Optolink2MqttApp version {Optolink2MqttApp.get_embedded_version()} starting"
        )

        ha_discovery_config = self.config.config["mqtt"]["ha_discovery"]

        #
        # create OptolinkInterface (the serial port is opened later, in run())
        #
        self.optolink_interface = OptolinkInterface(
            self.config.config["optolink"]["serial_port"],
            self.config.config["optolink"]["show_received_bytes"],
            self.config.config["optolink"]["reconnect_period_sec"],
            self.config.config["optolink"]["reconnect_timeout_sec"],
            self.config.config["optolink"]["max_consecutive_failures_before_reinit"],
        )

        #
        # parse list of registers & build a schedule
        #
        register_list = self.config.config["registers_poll_list"]
        assert isinstance(register_list, list)
        if not register_list:
            logging.error("No registers to read and poll, exiting")
            return 3

        # NOTE: use a monotonic clock: the wall clock can jump (e.g. NTP sync on a
        # Single Board Computer without RTC), which would stall or burst the polling
        self.scheduler = sched.scheduler(time.monotonic, time.sleep)
        i = 0
        for reg in register_list:
            try:
                register_instance = OptolinkVS2Register(
                    reg,
                    self.config.config["mqtt"]["publish_topic_prefix"],
                    parse_timezone(self.config.config["optolink"]["timezone"]),
                )
            except ValueError as e:
                logging.error(f"Cannot parse register definition #{i}: {e}. Aborting.")
                return 4

            # two registers sharing the same topics would overwrite each other's values
            cmd_topic = register_instance.get_mqtt_command_topic()
            other = self.register_list_by_cmd_topic.get(cmd_topic)
            if other is not None:
                logging.error(
                    f"Register definition #{i} '{register_instance.name}' maps to the same "
                    f"MQTT topic '{register_instance.get_mqtt_state_topic()}' as register "
                    f"'{other.name}': register names must be unique once sanitized. Aborting."
                )
                return 4

            logging.info(
                f"Definition of register#{i}: {register_instance.get_human_readable_description()}"
            )
            i += 1

            # store the OptolinkVS2Register also locally, in a dict that helps later
            # to process incoming MQTT write requests:
            self.register_list_by_cmd_topic[cmd_topic] = register_instance
            self.read_groups.setdefault(
                (register_instance.address, register_instance.length), []
            ).append(register_instance)

        # schedule one read per group of entries sharing the same address and length:
        # upon startup optolink2mqtt will immediately run all scheduling rules, just
        # scattered 100ms one from each other
        for n, regs in enumerate(self.read_groups.values()):
            if len(regs) > 1:
                logging.info(
                    f"Register 0x{regs[0].address:04X} (length {regs[0].length}) is read once "
                    f"for {len(regs)} entries: {', '.join(r.name for r in regs)}"
                )
            self.scheduler.enter(
                0.1 * (n + 1),
                Optolink2MqttApp.NORMAL_SCHEDULER_PRIORITY,
                Optolink2MqttApp.on_schedule_timer,
                (self, regs),
            )

        #
        # create enhanced MQTT client
        #
        self.enhanced_mqtt_client = EnhancedMqttClient(
            self.message_queue,
            self.config.config["mqtt"]["clientid"],
            False,  # clean_session
            self.config.config["mqtt"]["publish_topic_prefix"],
            self.config.config["mqtt"]["request_topic"],
            self.config.config["mqtt"]["qos"],
            self.config.config["mqtt"]["retain"],
            self.config.config["mqtt"]["reconnect_period_sec"],
            ha_discovery_config,
            self.register_list_by_cmd_topic.values(),
            Optolink2MqttApp.get_embedded_version(),
        )

        # add periodic log to schedule
        log_period_sec = int(self.config.config["logging"]["report_status_period_sec"])
        if log_period_sec > 0:
            logging.info(
                f"optolink2mqtt status metrics will be published every {log_period_sec}sec"
            )
            self.scheduler.enter(
                log_period_sec,
                Optolink2MqttApp.LOW_SCHEDULER_PRIORITY,
                Optolink2MqttApp.on_log_timer,
                tuple([self]),
            )
        # else: logging of the status has been disabled

        # success
        return 0

    def _process_received_mqtt_message(self, msg: paho.MQTTMessage) -> None:
        """
        Processes a message received over MQTT from the subscribed topics.
        """

        topic = msg.topic
        try:
            payload = msg.payload.decode("utf-8")
        except UnicodeDecodeError:
            logging.error(
                f"Ignoring MQTT message on topic '{topic}': payload is not valid UTF-8"
            )
            return

        if topic not in self.register_list_by_cmd_topic:
            logging.error(f"Received message from unknown topic: {topic}")
            return

        logging.debug(f"Processing received MQTT message on topic '{topic}'")

        reg = self.register_list_by_cmd_topic[topic]
        if not reg.writable:
            logging.error(
                f"Received a write request on topic '{topic}' but the associated register '{reg.name}' is not writable"
            )
            return

        # try to convert the payload into raw bytes to be written to the register
        raw_data = reg.get_rawdata_from_value(payload)
        if raw_data is not None and not reg.is_within_write_bounds(raw_data):
            raw_data = None

        # a value occupying only part of the register (byte_filter) is written with a
        # read-modify-write, to preserve the other bytes; both run on this thread, so no
        # other write can happen in between
        if raw_data is not None:
            current_data = None
            if reg.writes_part_of_register():
                current_data = self.optolink_interface.sample_register_rawdata(reg)
            raw_data = reg.merge_value_into_rawdata(raw_data, current_data)

        # perform the write operation
        if raw_data is not None:
            if self.optolink_interface.write_register(reg, raw_data):
                logging.info(
                    f"Successfully wrote value [{raw_data.hex()}], obtained from MQTT payload '{payload}' to register '{reg.name}' (0x{reg.address:04x})"
                )
            else:
                self.enhanced_mqtt_client.publish_status_metrics(
                    self.optolink_interface.get_total_errors()
                )
            # on failure keep going -- need to schedule a read later anyway

        # now schedule to read back the register to publish the updated value on MQTT ASAP;
        # otherwise other MQTT clients will not see the updated value till the next
        # scheduled read which could be minutes later !!
        # This is useful to do even in case of write failure, because we need to inform ASAP
        # the other MQTT clients that the actual value of the register did not change !
        # The entries sharing the same read are published too, since their bytes may have changed.
        self.scheduler.enter(
            0.01,  # close-to-zero delay
            Optolink2MqttApp.HIGH_SCHEDULER_PRIORITY,
            self._sample_read_group,
            (self.read_groups[(reg.address, reg.length)],),
        )

    def _core_loop(self) -> None:
        """
        Runs the logic of optolink2mqtt application.
        Every "sleep quantum" the app wakes up and checks whether
        * it's time to read a register
        * some write request has been received over MQTT
        * MQTT discovery messages were requested
        * etc

        This function exits only in case an exception is thrown
        """
        sleep_quantum_sec = 0.5

        while self.keep_running:
            if self.enhanced_mqtt_client.consume_disconnect_notification():
                raise socket.error("MQTT client disconnected")

            self._publish_connection_status()

            if self.enhanced_mqtt_client.check_if_time_to_send_discovery_messages():
                self._sample_all_registers()

            # execute all sampling operations that are due
            delay_for_next_register_sec = self.scheduler.run(blocking=False)

            # wait for an MQTT message until the next sampling operation is due, but
            # wake up at least every quantum to run the checks above; a message is
            # processed as soon as it arrives, and the next one (if any) right after
            # the next scheduler run, so this thread is reused for everything
            # (instead of resorting to a multithread Python app)
            timeout_sec = sleep_quantum_sec
            if delay_for_next_register_sec is not None:
                timeout_sec = min(max(delay_for_next_register_sec, 0), timeout_sec)
            try:
                msg = self.message_queue.get(timeout=timeout_sec)
            except queue.Empty:
                continue  # no message to process
            self._process_received_mqtt_message(msg)

    def run(self) -> int:
        """
        Start the main application loop.
        This function blocks the main thread till the application is stopped.
        Returns the exit code.
        """

        # estabilish a connection to the MQTT broker
        broker = self.config.config["mqtt"]["broker"]
        try:
            self.enhanced_mqtt_client.connect(
                broker["host"],
                broker["port"],
                broker["username"],
                broker["password"],
                tls=broker["tls"],
                ca_certs=broker["ca_certs"],
                certfile=broker["certfile"],
                keyfile=broker["keyfile"],
            )
        except ConnectionRefusedError as e:
            logging.error(f"Cannot connect to MQTT broker: {e}. Retrying shortly.")
            # IMPORTANT: there's no need to abort here -- paho MQTT client loop_start() will keep trying to reconnect
            # so, if and when the MQTT broker will be available, the connection will be established
        except OSError as e:
            logging.error(f"Cannot connect to MQTT broker: {e}. Retrying shortly.")
            # IMPORTANT: there's no need to abort here -- paho MQTT client loop_start() will keep trying to reconnect
            # so, if and when the MQTT broker will be available, the connection will be established

        # if a register is writable, subscribe to its 'command' topic:
        for cmd_topic, reg in self.register_list_by_cmd_topic.items():
            if reg.writable:
                self.enhanced_mqtt_client.subscribe(cmd_topic)
        logging.info(
            f"Executed {self.enhanced_mqtt_client.num_subscriptions} MQTT subscriptions for writable registers."
        )

        # block the main thread on the MQTT client loop
        self.keep_running = True
        self._stop_event.clear()

        # Docker/systemd stop the process with SIGTERM: handle it (and SIGINT) by
        # leaving the main loop, so that we can disconnect cleanly from the broker
        previous_handlers = {
            signum: signal.signal(signum, self._on_stop_signal)
            for signum in (signal.SIGTERM, signal.SIGINT)
        }

        # Start MQTT processing before Optolink setup so failures during startup can
        # publish status metrics while the interface is retrying.
        self.enhanced_mqtt_client.loop_start()
        try:
            return self._main_loop()
        finally:
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)
            self._shutdown()

    def _main_loop(self) -> int:
        """
        Keeps the Optolink connection up and runs the core loop till a stop is requested
        or the Optolink connection cannot be recovered. Returns the exit code.
        """

        # at the start of the application we need to establish the Optolink connection
        # and that might be required later on as well in case of serial port errors
        new_optolink_conn_required = True

        while self.keep_running:
            try:
                if new_optolink_conn_required:
                    self.optolink_interface.connect()

                    # if we get here, the Optolink connection was successfully established
                    logging.warning(
                        "New Optolink connection established; publishing all sensor values (regardless of their schedule)..."
                    )
                    new_optolink_conn_required = False
                    self._publish_connection_status()

                    # immediately after a new Optolink connection is established,
                    # publish all registers to MQTT
                    self._sample_all_registers()

                # run till an exception is thrown:
                self._core_loop()

            # try to recover from NETWORK exceptions:
            except socket.error as e:
                reconn_period_sec = self.config.config["mqtt"]["reconnect_period_sec"]
                logging.error(
                    f"socket/network error caught: {e}, sleeping for {reconn_period_sec} sec..."
                )
                self._wait(reconn_period_sec)

            # try to recover from SERIAL/OPTOLINK exceptions:
            except (
                OptolinkConnectionFailed,
                OptolinkReinitializationRequired,
                termios.error,
                serial.SerialException,
            ) as e:
                # termios is used by the pyserial POSIX implementation
                # sometimes it throws errors when the serial port is disconnected
                # so catch them here and trigger a new serial-port reinitialization
                self.enhanced_mqtt_client.publish_status_metrics(
                    self.optolink_interface.get_total_errors()
                )
                reconnect_delay_sec = self.optolink_interface.handle_serial_error(e)
                if reconnect_delay_sec is None:
                    # exceeded max time for reconnecting... exit the application
                    return 2 if isinstance(e, OptolinkConnectionFailed) else 1

                if self._wait(reconnect_delay_sec):
                    break  # stop requested

                # ask for a new optolink connection on the next loop iteration
                new_optolink_conn_required = True

                # update the connection status on MQTT to reflect the failed Optolink connection
                self._publish_connection_status()

            except KeyboardInterrupt:
                logging.warning("KeyboardInterrupt caught, exiting")
                break

        return 0

    def _shutdown(self) -> None:
        """
        Disconnects from the MQTT broker and stops the MQTT client loop.
        """
        # publish the "offline" status (a clean disconnect does not trigger the last-will)
        # and disconnect, then stop the event loop of MQTT client
        self.enhanced_mqtt_client.disconnect()
        self.enhanced_mqtt_client.loop_stop()

        # log status one last time
        self.log_status()

        logging.warning("Exiting gracefully")
