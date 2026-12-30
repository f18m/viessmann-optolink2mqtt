"""
Tests for the commands reading or writing an arbitrary register (GitHub issue #113):
parsing, execution, and how the app runs those received over MQTT.
"""

import json
import os
import sched
import sys
import threading
import time
from datetime import timezone
from unittest.mock import Mock

import pytest
import serial

THIS_SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
SRC_DIR = os.path.realpath(THIS_SCRIPT_DIR + "/../src")
sys.path.append(SRC_DIR)

from optolink2mqtt.optolink2mqtt_app import Optolink2MqttApp  # noqa: E402
from optolink2mqtt.optolink_interface import OptolinkInterface  # noqa: E402
from optolink2mqtt.optolinkvs2_protocol import (  # noqa: E402
    MAX_DATA_LEN,
    ErrorCode,
    OptolinkVS2RxData,
)
from optolink2mqtt.optolinkvs2_register import OptolinkVS2Register  # noqa: E402
from optolink2mqtt.register_commands import (  # noqa: E402
    MAX_PAYLOAD_LEN,
    READ_REGISTER,
    WRITE_REGISTER,
    CommandError,
    RegisterCommand,
)

READ_TOPIC = "optolink2mqtt/read_register"
WRITE_TOPIC = "optolink2mqtt/write_register"


def parse(name, request) -> RegisterCommand:
    payload = request if isinstance(request, bytes) else json.dumps(request).encode()
    return RegisterCommand.parse(name, payload, timezone.utc)


#
# Parsing
#


def test_read_defaults_match_the_command_line():
    reg = parse(READ_REGISTER, {"address": "0x00F8", "length": 2}).register
    assert (reg.address, reg.length, reg.signed) == (0x00F8, 2, False)
    assert (reg.type, reg.encoding) == ("int", "little_endian")
    assert (reg.scale_factor, reg.byte_filter, reg.writable) == (1.0, None, False)


def test_read_with_every_parameter():
    command = parse(
        READ_REGISTER,
        {
            "address": 2048,
            "length": 4,
            "signed": True,
            "scale_factor": 0.1,
            "byte_filter": "b:0:1",
            "encoding": "big_endian",
            "request_id": 7,
        },
    )
    reg = command.register
    assert (reg.address, reg.length, reg.signed) == (0x0800, 4, True)
    assert (reg.type, reg.scale_factor) == ("float", 0.1)
    assert (reg.byte_filter, reg.encoding) == ("b:0:1", "big_endian")
    assert command.request_id == 7


@pytest.mark.parametrize(
    "extra",
    [
        {"address": -1},
        {"address": 0x10000},
        {"address": "zz"},
        {"address": True},
        {"address": 1.5},
        {"address": None},
        {"length": 0},
        {"length": 251},
        {"length": "2"},
        {"length": True},
        {"signed": "true"},
        {"scale_factor": 0},
        {"scale_factor": -1},
        {"scale_factor": "0.1"},
        {"scale_factor": 10**400},
        {"scale_factor": float("nan")},
        {"scale_factor": float("inf")},
        {"byte_filter": "b:0:5"},
        {"byte_filter": 1},
        {"type": "enum"},
        {"type": "bogus"},
        {"type": "datetime_bcd"},  # needs 8 bytes
        {"encoding": "middle_endian"},
        {"formatter": "{{ x }}"},
        {"value": 1},  # only for writes
        {"request_id": [1]},
        {"request_id": True},
    ],
)
def test_invalid_read_is_refused(extra):
    with pytest.raises(CommandError) as e:
        parse(READ_REGISTER, {"address": 0x0800, "length": 2, **extra})
    assert e.value.code == "invalid_request"


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"{",
        b"[]",
        b"1",
        b"null",
        b"{}",
        b'{"address": 1}',
        b"\xff\xfe",
        b"[" * MAX_PAYLOAD_LEN,
        b" " * MAX_PAYLOAD_LEN + b"{}",
    ],
)
def test_malformed_payload_is_refused(payload):
    with pytest.raises(CommandError) as e:
        parse(READ_REGISTER, payload)
    assert e.value.code == "invalid_request"


def test_request_id_is_returned_with_a_validation_error():
    with pytest.raises(CommandError) as e:
        parse(READ_REGISTER, {"request_id": "abc"})
    assert e.value.request_id == "abc"


@pytest.mark.parametrize(
    "extra,expected",
    [
        ({"value": 258}, "0201"),
        ({"value": "258"}, "0201"),
        ({"value": 258, "encoding": "big_endian"}, "0102"),
        ({"value": -1, "signed": True}, "ffff"),
        ({"value": 21.5, "scale_factor": 0.1}, "d700"),
        ({"value": "2027-01-14", "type": "day_to_date"}, "6051"),
        ({"value": 7, "byte_filter": "b:1:1"}, "07"),
    ],
)
def test_write_encodes_the_value(extra, expected):
    command = parse(WRITE_REGISTER, {"address": 0x2000, "length": 2, **extra})
    assert command.value_rawdata.hex() == expected
    assert command.register.writable


def test_write_converts_date_times_to_the_device_timezone():
    command = parse(
        WRITE_REGISTER,
        {
            "address": 0x088E,
            "length": 8,
            "type": "datetime_bcd",
            "value": "2026-12-24T01:00:00+01:00",
        },
    )
    assert command.value_rawdata.hex() == "2026122403000000"


@pytest.mark.parametrize("value", [None, True, [1], 65536, -1, 1.5, "abc", ""])
def test_write_of_an_invalid_value_is_refused(value):
    with pytest.raises(CommandError, match="value"):
        parse(WRITE_REGISTER, {"address": 0x2000, "length": 2, "value": value})


@pytest.mark.parametrize("tz", [timezone.utc, None])
@pytest.mark.parametrize(
    "value", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00"]
)
def test_write_of_a_date_time_overflowing_the_timezone_conversion(value, tz):
    request = {"address": 1, "length": 8, "type": "datetime_bcd", "value": value}
    with pytest.raises(CommandError) as e:
        RegisterCommand.parse(WRITE_REGISTER, json.dumps(request).encode(), tz)
    assert e.value.code == "invalid_request"


def test_write_without_value_is_refused():
    with pytest.raises(CommandError, match="value"):
        parse(WRITE_REGISTER, {"address": 0x2000, "length": 2})


#
# Execution
#


def success(data: bytes = b"") -> OptolinkVS2RxData:
    return OptolinkVS2RxData(ErrorCode.Success, 0, bytearray(data))


def make_interface(read=b"\x2a\x01") -> OptolinkInterface:
    interface = OptolinkInterface("/dev/null", False, 1, 1)
    interface.protocol = Mock()
    interface.protocol.get_total_errors.return_value = 0
    interface.protocol.read_datapoint_ext.return_value = success(read)
    interface.protocol.write_datapoint_ext.return_value = success()
    return interface


def test_read_response():
    command = parse(
        READ_REGISTER,
        {"address": 0x0800, "length": 2, "scale_factor": 0.1, "request_id": "a"},
    )
    assert command.execute(make_interface()) == {
        "success": True,
        "command": "read_register",
        "request_id": "a",
        "address": "0x0800",
        "length": 2,
        "raw": "2a01",
        "value": 29.8,
    }


def test_partial_write_preserves_the_other_bytes():
    interface = make_interface(read=b"\x01\x02\x03")
    command = parse(
        WRITE_REGISTER,
        {"address": 0x2000, "length": 3, "byte_filter": "b:1:1", "value": 9},
    )
    assert command.execute(interface)["success"] is True
    interface.protocol.write_datapoint_ext.assert_called_once_with(
        0x2000, bytearray(b"\x01\x09\x03")
    )


@pytest.mark.parametrize("read", [None, b"\x01"])
def test_partial_write_is_skipped_if_the_read_fails(read):
    interface = make_interface(read=read or b"")
    if read is None:
        interface.protocol.read_datapoint_ext.return_value = OptolinkVS2RxData(
            ErrorCode.Timeout, 0x2000, bytearray()
        )
    command = parse(
        WRITE_REGISTER,
        {"address": 0x2000, "length": 3, "byte_filter": "b:1:1", "value": 9},
    )
    with pytest.raises(CommandError) as e:
        command.execute(interface)
    assert e.value.code == "device_error"
    interface.protocol.write_datapoint_ext.assert_not_called()


def test_failures_do_not_request_a_reinitialization():
    interface = make_interface()
    interface.protocol.read_datapoint_ext.return_value = OptolinkVS2RxData(
        ErrorCode.ErrorMessage, 0x1234, bytearray()
    )
    command = parse(READ_REGISTER, {"address": 0x1234, "length": 2})
    for _ in range(interface.max_consecutive_failures_before_reinit + 1):
        with pytest.raises(CommandError, match="ErrorMessage") as e:
            command.execute(interface)
        assert e.value.code == "device_error"
    assert interface.consecutive_failures == 0


def test_read_returning_the_wrong_number_of_bytes_is_an_error():
    command = parse(READ_REGISTER, {"address": 0x0800, "length": 2})
    with pytest.raises(CommandError, match="1 bytes"):
        command.execute(make_interface(read=b"\x01"))


@pytest.mark.parametrize("length", [127, 128, MAX_DATA_LEN])
@pytest.mark.parametrize("byte", [0x00, 0xFF])
def test_read_of_a_long_register(length, byte):
    data = bytes([byte] * length)
    command = parse(READ_REGISTER, {"address": 1, "length": length})
    response = command.execute(make_interface(read=data))
    assert response["value"] == int.from_bytes(data, "little")


@pytest.mark.parametrize("length,scale", [(2, 1e308), (MAX_DATA_LEN, 0.1)])
def test_read_of_a_value_too_large_for_a_float(length, scale):
    data = b"\xff" * length
    request = {"address": 1, "length": length, "scale_factor": scale}
    response = parse(READ_REGISTER, request).execute(make_interface(read=data))
    assert (response["raw"], response["value"]) == (data.hex(), None)
    json.dumps(response, allow_nan=False)  # valid JSON


def test_command_while_disconnected():
    interface = OptolinkInterface("/dev/null", False, 1, 1)
    command = parse(READ_REGISTER, {"address": 0x0800, "length": 2})
    with pytest.raises(CommandError) as e:
        command.execute(interface)
    assert e.value.code == "optolink_disconnected"


#
# App: commands received over MQTT
#


def make_app(interface=None) -> Optolink2MqttApp:
    app = Optolink2MqttApp()
    app.mqtt_commands = {READ_TOPIC: READ_REGISTER, WRITE_TOPIC: WRITE_REGISTER}
    app.optolink_interface = interface or make_interface()
    app.enhanced_mqtt_client = Mock()
    app.enhanced_mqtt_client.consume_disconnect_notification.return_value = False
    app.enhanced_mqtt_client.check_if_time_to_send_discovery_messages.return_value = (
        False
    )
    app.scheduler = sched.scheduler(time.monotonic, time.sleep)
    app.keep_running = True
    return app


def message(topic, request, retain=False):
    payload = request if isinstance(request, bytes) else json.dumps(request).encode()
    return Mock(topic=topic, payload=payload, retain=retain)


def responses(app):
    ret = []
    for call in app.enhanced_mqtt_client.publish.call_args_list:
        assert call.kwargs == {"retain": False}
        ret.append((call.args[0], json.loads(call.args[1])))
    return ret


def test_mqtt_read_publishes_the_response():
    app = make_app()
    app._process_queue_item(message(READ_TOPIC, {"address": "0x0800", "length": 2}))

    ((topic, response),) = responses(app)
    assert topic == READ_TOPIC + "/response"
    assert response["success"] is True
    assert response["value"] == 298


def test_mqtt_invalid_request_publishes_an_error():
    app = make_app()
    app._process_queue_item(message(READ_TOPIC, b"\xff"))

    ((_, response),) = responses(app)
    assert response["success"] is False
    assert response["error"]["code"] == "invalid_request"
    app.optolink_interface.protocol.read_datapoint_ext.assert_not_called()


def test_retained_mqtt_command_is_ignored():
    app = make_app()
    request = {"address": 0x2000, "length": 1, "value": 1}
    app._process_queue_item(message(WRITE_TOPIC, request, retain=True))

    assert responses(app) == []
    app.optolink_interface.protocol.write_datapoint_ext.assert_not_called()


def test_disabled_mqtt_command_is_not_executed():
    # a persistent session of the broker may still deliver the topics of disabled commands
    app = make_app()
    del app.mqtt_commands[WRITE_TOPIC]
    app._process_queue_item(
        message(WRITE_TOPIC, {"address": 0x2000, "length": 1, "value": 1})
    )

    assert responses(app) == []
    app.optolink_interface.protocol.write_datapoint_ext.assert_not_called()


def test_write_reads_back_only_the_overlapping_polled_registers():
    app = make_app()
    regs = {
        (address, length): [OptolinkVS2Register.from_parameters(address, length)]
        for address, length in ((0x1FFE, 2), (0x1FFF, 2), (0x2001, 1), (0x2002, 2))
    }
    app.read_groups = regs
    app._process_queue_item(
        message(WRITE_TOPIC, {"address": 0x2000, "length": 2, "value": 1})
    )

    assert [e.argument[0] for e in app.scheduler.queue] == [
        regs[(0x1FFF, 2)],
        regs[(0x2001, 1)],
    ]


def test_failed_write_is_not_read_back():
    app = make_app()
    app.read_groups = {
        (0x2000, 2): [OptolinkVS2Register.from_parameters(0x2000, 2)],
    }
    app.optolink_interface.protocol.write_datapoint_ext.return_value = (
        OptolinkVS2RxData(ErrorCode.NACK, 0x2000, bytearray())
    )
    app._process_queue_item(
        message(WRITE_TOPIC, {"address": 0x2000, "length": 2, "value": 1})
    )

    assert responses(app)[0][1]["error"]["code"] == "device_error"
    assert app.scheduler.queue == []


def test_serial_port_failure_is_answered_and_reaches_the_main_loop():
    app = make_app()
    app.optolink_interface.protocol.read_datapoint_ext.side_effect = (
        serial.SerialException("unplugged")
    )
    with pytest.raises(serial.SerialException):
        app._process_queue_item(message(READ_TOPIC, {"address": 1, "length": 1}))

    assert responses(app)[0][1]["error"]["code"] == "device_error"


#
# App: waiting for a reconnection
#


def test_commands_are_answered_while_waiting_and_other_messages_kept_in_order():
    app = make_app(OptolinkInterface("/dev/null", False, 1, 1))  # not connected
    writes = [message(f"prefix/reg{i}/set", b"1") for i in range(3)]
    app.message_queue.put(writes[0])
    app.message_queue.put(message(READ_TOPIC, {"address": 1, "length": 1}))
    app.message_queue.put(writes[1])

    assert app._wait(0.2) is False
    assert responses(app)[0][1]["error"]["code"] == "optolink_disconnected"

    app.message_queue.put(writes[2])
    processed = []

    def process(msg):
        processed.append(msg)
        app.keep_running = len(processed) < 3

    app._process_received_mqtt_message = process
    app._core_loop()
    assert processed == writes


def test_wait_returns_when_a_stop_is_requested():
    app = make_app()
    timer = threading.Timer(0.1, app.request_stop, ("test",))
    timer.start()
    start = time.monotonic()
    assert app._wait(30) is True
    assert time.monotonic() - start < 5


def test_serial_failure_of_a_command_during_the_mqtt_wait_does_not_stop_the_app():
    app = make_app()
    app.config = Mock(config={"mqtt": {"reconnect_period_sec": 0.3}})
    app.optolink_interface.connect = Mock()
    app.optolink_interface.protocol.read_datapoint_ext.side_effect = (
        serial.SerialException("unplugged")
    )
    core_loops = []

    def core_loop():
        core_loops.append(1)
        if len(core_loops) == 1:
            app.message_queue.put(message(READ_TOPIC, {"address": 1, "length": 1}))
            raise OSError("MQTT client disconnected")
        app.keep_running = False

    app._core_loop = core_loop
    assert app._main_loop() == 0
    assert len(core_loops) == 2
    assert responses(app)[0][1]["error"]["code"] == "device_error"


def test_serial_failure_of_a_command_reconnects_the_optolink():
    app = make_app()
    app.optolink_interface.protocol.read_datapoint_ext.side_effect = (
        serial.SerialException("unplugged")
    )
    app.optolink_interface.connect = Mock()
    app.optolink_interface.handle_serial_error = Mock(return_value=None)
    app.message_queue.put(message(READ_TOPIC, {"address": 1, "length": 1}))
    # the reconnection timeout expired: the app exits
    assert app._main_loop() == 1
    app.optolink_interface.handle_serial_error.assert_called_once()
    assert responses(app)[0][1]["error"]["code"] == "device_error"


def test_serial_port_that_cannot_be_opened_follows_the_optolink_policy():
    app = make_app()
    app.optolink_interface.connect = Mock(side_effect=serial.SerialException("absent"))
    app.optolink_interface.handle_serial_error = Mock(side_effect=[0.01, 0.01, None])
    assert app._main_loop() == 1
    assert app.optolink_interface.connect.call_count == 3
