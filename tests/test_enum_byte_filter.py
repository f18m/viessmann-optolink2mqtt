"""
Tests for "enum" registers with a byte_filter (GitHub issue #107): decoding, writes of
part of a register, and their Home Assistant discovery as "sensor" or "select".
"""

import json
import os
import sys
from unittest.mock import Mock

import pytest

THIS_SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
SRC_DIR = os.path.realpath(THIS_SCRIPT_DIR + "/../src")
sys.path.append(SRC_DIR)

from optolink2mqtt.config import Config  # noqa: E402
from optolink2mqtt.optolink2mqtt_app import Optolink2MqttApp  # noqa: E402
from optolink2mqtt.optolink_interface import OptolinkInterface  # noqa: E402
from optolink2mqtt.optolinkvs2_protocol import (  # noqa: E402
    ErrorCode,
    OptolinkVS2RxData,
)
from optolink2mqtt.optolinkvs2_register import OptolinkVS2Register  # noqa: E402

SCHEMA = os.path.realpath(SRC_DIR + "/optolink2mqtt/schema/optolink2mqtt.schema.yaml")

# register 0xA132 of a Vitoladens 300-C ("nvoAlarm_Fehlercode" in Vitosoft's
# ecnEventType.xml, see issue #107): a 29-byte block whose last byte is the error code
ERROR_BLOCK = bytearray(28) + bytearray([0x02])

# a 3-byte register holding three 1-byte operating modes
MODES_BLOCK = bytearray([0x01, 0x05, 0x07])

REGISTERS = """
  - name: error_code
    register:
      address: 0xA132
      length: 29
      type: enum
      enum:
        0: "No error"
        2: "Safety chain fault"
        4: "Burner fault 04"
    processing:
      sampling_period_seconds: 300
      byte_filter: "b:28:28"
    ha_discovery:
      name: "Error Code"
      platform: sensor
      entity_category: diagnostic
  - name: error_code_formatted
    register:
      copy_from: error_code
    processing:
      sampling_period_seconds: 300
      byte_filter: "b:28:28"
      formatter: "Error: {{ x }}"
    ha_discovery:
      name: "Error Code (formatted)"
      platform: sensor
  - name: mode_b
    register:
      address: 0x2000
      length: 3
      type: enum
      writable: true
      enum:
        5: "Normal"
        6: "Reduced"
    processing:
      sampling_period_seconds: 60
      byte_filter: "b:1:1"
    ha_discovery:
      name: "Mode B"
      platform: select
"""


def write_config(tmp_path, registers: str = REGISTERS) -> str:
    config_file = tmp_path / "optolink2mqtt.yaml"
    config_file.write_text(
        "config_version: 2\noptolink:\n  serial_port: /dev/null\n"
        + "mqtt:\n  broker:\n    host: localhost\n  publish_topic_prefix: prefix\n"
        + "registers_poll_list:"
        + registers
    )
    return str(config_file)


def load_registers(tmp_path, registers: str = REGISTERS) -> dict:
    config = Config()
    config.load(write_config(tmp_path, registers), SCHEMA)
    return {
        r["name"]: OptolinkVS2Register(r, "prefix")
        for r in config.config["registers_poll_list"]
    }


def discovery_payload(reg: OptolinkVS2Register) -> dict:
    return json.loads(reg.get_ha_discovery_payload("device", "1.0", {}, 0))


#
# decoding
#


def test_decodes_only_the_filtered_byte(tmp_path):
    reg = load_registers(tmp_path)["error_code"]
    assert reg.get_value_from_rawdata(ERROR_BLOCK) == "Safety chain fault"
    assert reg.get_value_from_rawdata(bytearray(29)) == "No error"


def test_unmapped_value_is_published_as_unknown(tmp_path):
    reg = load_registers(tmp_path)["error_code"]
    assert reg.get_value_from_rawdata(bytearray(28) + bytearray([0xF9])) == (
        "Unknown (249)"
    )


def test_formatter_receives_the_label_of_the_filtered_byte(tmp_path):
    reg = load_registers(tmp_path)["error_code_formatted"]
    assert reg.get_value_from_rawdata(ERROR_BLOCK) == "Error: Safety chain fault"


#
# Home Assistant discovery
#


def test_enum_sensor_defaults_to_the_enum_device_class(tmp_path):
    payload = discovery_payload(load_registers(tmp_path)["error_code"])
    assert payload["device_class"] == "enum"
    assert payload["options"] == ["No error", "Safety chain fault", "Burner fault 04"]
    # HomeAssistant refuses "options" together with a state class or a unit
    assert "state_class" not in payload
    assert "unit_of_measurement" not in payload


def test_formatted_enum_sensor_is_a_plain_text_sensor(tmp_path):
    # the formatted value is not one of the labels, so HomeAssistant would ignore it
    payload = discovery_payload(load_registers(tmp_path)["error_code_formatted"])
    assert "options" not in payload
    assert "device_class" not in payload
    assert "state_class" not in payload


def test_enum_select_gets_options_and_no_device_class(tmp_path):
    payload = discovery_payload(load_registers(tmp_path)["mode_b"])
    assert payload["options"] == ["Normal", "Reduced"]
    assert payload["command_topic"] == "prefix/mode_b/set"
    assert "device_class" not in payload


def test_explicit_enum_device_class_is_accepted(tmp_path):
    registers = REGISTERS.replace(
        "entity_category: diagnostic",
        "entity_category: diagnostic\n      device_class: enum",
    )
    payload = discovery_payload(load_registers(tmp_path, registers)["error_code"])
    assert payload["device_class"] == "enum"


@pytest.mark.parametrize(
    "extra, match",
    [
        ("device_class: temperature", "requires 'device_class: enum'"),
        ("state_class: measurement", "cannot have a 'state_class'"),
        ('unit_of_measurement: "°C"', "cannot have a 'unit_of_measurement'"),
    ],
)
def test_enum_sensor_incompatible_with_options_is_rejected(tmp_path, extra, match):
    registers = REGISTERS.replace(
        "entity_category: diagnostic", f"entity_category: diagnostic\n      {extra}"
    )
    config = Config()
    config.load(write_config(tmp_path, registers), SCHEMA)
    entry = config.config["registers_poll_list"][0]
    with pytest.raises(ValueError, match=match):
        OptolinkVS2Register(entry, "prefix")


def test_reference_config_error_code_example():
    config = Config()
    config.load(os.path.realpath(THIS_SCRIPT_DIR + "/../optolink2mqtt.yaml"), SCHEMA)
    (entry,) = [
        r for r in config.config["registers_poll_list"] if r["name"] == "error_code"
    ]
    reg = OptolinkVS2Register(entry, "prefix")
    assert reg.get_value_from_rawdata(ERROR_BLOCK) == "Safety chain fault"
    assert discovery_payload(reg)["device_class"] == "enum"


#
# app: writes of part of a register
#


def setup_app(monkeypatch, tmp_path) -> Optolink2MqttApp:
    monkeypatch.setenv("OPTOLINK2MQTT_CONFIG", write_config(tmp_path))
    monkeypatch.setenv("OPTOLINK2MQTT_CONFIGSCHEMA", SCHEMA)
    monkeypatch.setattr("optolink2mqtt.optolink2mqtt_app.EnhancedMqttClient", Mock())
    monkeypatch.setattr(
        Optolink2MqttApp, "get_embedded_version", staticmethod(lambda: "test")
    )
    monkeypatch.setattr(sys, "argv", ["optolink2mqtt"])
    # setup() would set the level of the root logger, leaking it into other tests
    monkeypatch.setattr(Config, "apply_logging_config", lambda self: None)
    app = Optolink2MqttApp()
    assert app.setup() == 0
    app.optolink_interface = OptolinkInterface("/dev/null", False, 1, 1)
    app.optolink_interface.protocol = Mock()
    app.optolink_interface.protocol.get_total_errors.return_value = 0
    app.optolink_interface.protocol.write_datapoint_ext.return_value = (
        OptolinkVS2RxData(ErrorCode.Success, 0, bytearray())
    )
    app.enhanced_mqtt_client = Mock()
    app.scheduler = Mock()
    return app


def send(app, payload: bytes) -> None:
    app._process_received_mqtt_message(Mock(topic="prefix/mode_b/set", payload=payload))


def test_write_changes_only_the_filtered_byte(monkeypatch, tmp_path):
    app = setup_app(monkeypatch, tmp_path)
    app.optolink_interface.protocol.read_datapoint_ext.return_value = OptolinkVS2RxData(
        ErrorCode.Success, 0x2000, bytearray(MODES_BLOCK)
    )

    send(app, b"Reduced")

    protocol = app.optolink_interface.protocol
    protocol.read_datapoint_ext.assert_called_once_with(0x2000, 3)
    address, raw = protocol.write_datapoint_ext.call_args.args
    assert address == 0x2000
    assert raw.hex() == "010607"
    # the register is read back, so every client sees the value actually written
    assert app.scheduler.enter.call_args.args[2] == app._sample_read_group


def test_write_is_skipped_if_the_read_fails(monkeypatch, tmp_path):
    app = setup_app(monkeypatch, tmp_path)
    app.optolink_interface.protocol.read_datapoint_ext.return_value = OptolinkVS2RxData(
        ErrorCode.Timeout, 0x2000, bytearray()
    )

    send(app, b"Reduced")

    app.optolink_interface.protocol.write_datapoint_ext.assert_not_called()


def test_unknown_label_does_not_touch_the_device(monkeypatch, tmp_path):
    app = setup_app(monkeypatch, tmp_path)

    send(app, b"Turbo")

    app.optolink_interface.protocol.read_datapoint_ext.assert_not_called()
    app.optolink_interface.protocol.write_datapoint_ext.assert_not_called()
