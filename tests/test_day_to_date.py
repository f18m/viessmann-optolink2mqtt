"""
Tests for the "day_to_date" register type (Viessmann DayToDate, issue #104), and for
the read-modify-write of writable registers with a partial byte_filter.
"""

import json
import os
import sys
from unittest.mock import Mock

import pytest

THIS_SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
SRC_DIR = os.path.realpath(THIS_SCRIPT_DIR + "/../src")
sys.path.append(SRC_DIR)

from optolink2mqtt import read_register  # noqa: E402
from optolink2mqtt.cli import parse_args  # noqa: E402
from optolink2mqtt.config import Config  # noqa: E402
from optolink2mqtt.optolink2mqtt_app import Optolink2MqttApp  # noqa: E402
from optolink2mqtt.optolink_interface import OptolinkInterface  # noqa: E402
from optolink2mqtt.optolinkvs2_protocol import (  # noqa: E402
    ErrorCode,
    OptolinkVS2RxData,
)
from optolink2mqtt.optolinkvs2_register import OptolinkVS2Register  # noqa: E402

SCHEMA = os.path.realpath(SRC_DIR + "/optolink2mqtt/schema/optolink2mqtt.schema.yaml")

# real reading of register 0xB100 (holiday program of heating circuit 1) of a heat pump
# with a CU401B_S control unit, see GitHub issue #104: start 2027-01-14 (20832 days),
# end 2027-01-17 (20835 days)
REAL_HW_SAMPLE = bytearray.fromhex("60516351")


def make_register(
    byte_filter="b:0:1", length=4, writable=True, platform="date", **overrides
):
    reg = {
        "name": "holiday_hk1_start",
        "register": {
            "address": 0xB100,
            "length": length,
            "signed": False,
            "writable": writable,
            "type": "day_to_date",
            "scale_factor": 1.0,
            "encoding": "little_endian",
            "enum": None,
        },
        "processing": {
            "sampling_period_seconds": 600,
            "byte_filter": byte_filter,
            "formatter": None,
        },
        "ha_discovery": (
            None
            if platform is None
            else {"name": "Holiday Start", "platform": platform}
        ),
    }
    for key, value in overrides.items():
        if key in reg["processing"]:
            reg["processing"][key] = value
        else:
            reg["register"][key] = value
    return OptolinkVS2Register(reg, "optolink2mqtt")


#
# decoding
#


@pytest.mark.parametrize(
    "byte_filter, expected", [("b:0:1", "2027-01-14"), ("b:2:3", "2027-01-17")]
)
def test_decode_real_hw_sample(byte_filter, expected):
    reg = make_register(byte_filter=byte_filter)
    assert reg.get_value_from_rawdata(REAL_HW_SAMPLE) == expected


def test_decode_whole_two_byte_register():
    reg = make_register(byte_filter=None, length=2)
    assert reg.get_value_from_rawdata(bytearray.fromhex("6051")) == "2027-01-14"


@pytest.mark.parametrize(
    "hexdata, expected",
    [("0000", "None"), ("0100", "1970-01-02"), ("ffff", "2149-06-06")],
)
def test_decode_limits(hexdata, expected):
    reg = make_register(byte_filter=None, length=2)
    assert reg.get_value_from_rawdata(bytearray.fromhex(hexdata)) == expected


#
# encoding
#


def test_write_start_keeps_the_end_date():
    reg = make_register(byte_filter="b:0:1")
    assert reg.writes_part_of_register()
    value = reg.get_rawdata_from_value("2027-01-31")
    assert value.hex() == "7151"  # 20849 days
    merged = reg.merge_value_into_rawdata(value, REAL_HW_SAMPLE)
    assert merged.hex() == "71516351"


def test_write_end_keeps_the_start_date():
    reg = make_register(byte_filter="b:2:3")
    merged = reg.merge_value_into_rawdata(
        reg.get_rawdata_from_value("2027-01-20"), REAL_HW_SAMPLE
    )
    assert merged.hex() == "60516651"


@pytest.mark.parametrize("payload", ["", "None", " none "])
def test_write_none_clears_the_date(payload):
    reg = make_register()
    assert reg.get_rawdata_from_value(payload).hex() == "0000"


@pytest.mark.parametrize("payload", ["1970-01-02", "2027-01-14", "2149-06-06"])
def test_write_roundtrip_through_published_value(payload):
    reg = make_register(byte_filter=None, length=2)
    assert reg.get_value_from_rawdata(reg.get_rawdata_from_value(payload)) == payload


@pytest.mark.parametrize(
    "payload",
    [
        "1969-12-31",  # before the epoch
        "2149-06-07",  # beyond 16 bits
        "2027-02-30",
        "14.01.2027",
        "20832",
        "2027-01-14T10:00:00",
        "garbage",
    ],
)
def test_write_invalid_payload_is_rejected(payload, caplog):
    reg = make_register()
    assert reg.get_rawdata_from_value(payload) is None
    assert "Invalid value" in caplog.text


def test_write_bounds_do_not_apply_to_dates():
    reg = make_register()
    assert reg.is_within_write_bounds(reg.get_rawdata_from_value("2027-01-14"))


#
# register definition
#


@pytest.mark.parametrize(
    "kwargs, match",
    [
        ({"byte_filter": None}, "decodes 4 bytes; expected 2"),
        ({"byte_filter": "b:0:2"}, "decodes 3 bytes; expected 2"),
        ({"byte_filter": None, "length": 1}, "decodes 1 bytes; expected 2"),
        ({"signed": True}, "cannot be combined with 'signed' or 'encoding'"),
        ({"encoding": "big_endian"}, "cannot be combined with 'signed' or 'encoding'"),
    ],
)
def test_invalid_day_to_date_definitions_are_rejected(kwargs, match):
    with pytest.raises(ValueError, match=match):
        make_register(**kwargs)


#
# HomeAssistant discovery
#


def test_ha_discovery_for_date_platform():
    reg = make_register()
    payload = json.loads(
        reg.get_ha_discovery_payload("vitocal", "1.0", {"name": "vitocal"}, 0)
    )
    assert payload["state_topic"] == "optolink2mqtt/holiday_hk1_start"
    assert payload["command_topic"] == "optolink2mqtt/holiday_hk1_start/set"
    assert "state_class" not in payload
    assert reg.get_ha_discovery_topic("homeassistant", "vitocal").startswith(
        "homeassistant/date/vitocal/"
    )


def test_date_platform_requires_day_to_date_type():
    with pytest.raises(ValueError, match="requires 'type: day_to_date'"):
        make_register(type="int")


def test_read_only_day_to_date_cannot_use_date_platform():
    with pytest.raises(ValueError, match="not writable"):
        make_register(writable=False)


def test_read_only_day_to_date_as_date_sensor():
    reg = make_register(writable=False, platform="sensor")
    assert reg.get_value_from_rawdata(REAL_HW_SAMPLE) == "2027-01-14"


#
# configuration file
#

HOLIDAY_REGISTERS = """
  - name: holiday_hk1_start
    register:
      address: 0xB100
      length: 4
      type: day_to_date
      writable: true
    processing:
      sampling_period_seconds: 600
      byte_filter: "b:0:1"
    ha_discovery:
      name: "Holiday Start"
      platform: date
  - name: holiday_hk1_end
    register:
      copy_from: holiday_hk1_start
    processing:
      sampling_period_seconds: 600
      byte_filter: "b:2:3"
    ha_discovery:
      name: "Holiday End"
      platform: date
  - name: holiday_hk1_end_sensor
    register:
      copy_from: holiday_hk1_start
      writable: false
    processing:
      sampling_period_seconds: 600
      byte_filter: "b:2:3"
    ha_discovery:
      name: "Holiday End (read-only)"
      platform: sensor
      device_class: date
"""


def write_config(tmp_path, registers=HOLIDAY_REGISTERS) -> str:
    config_file = tmp_path / "optolink2mqtt.yaml"
    config_file.write_text(
        "config_version: 2\noptolink:\n  serial_port: /dev/null\n"
        + "mqtt:\n  broker:\n    host: localhost\n  publish_topic_prefix: prefix\n"
        + "registers_poll_list:"
        + registers
    )
    return str(config_file)


def test_config_accepts_day_to_date(tmp_path):
    config = Config()
    config.load(write_config(tmp_path), SCHEMA)
    regs = config.config["registers_poll_list"]
    assert [r["register"]["type"] for r in regs] == ["day_to_date"] * 3
    # a date sensor is not a measurement
    assert "state_class" not in regs[2]["ha_discovery"]
    values = [
        OptolinkVS2Register(r, "prefix").get_value_from_rawdata(REAL_HW_SAMPLE)
        for r in regs
    ]
    assert values == ["2027-01-14", "2027-01-17", "2027-01-17"]


def test_reference_config_holiday_example():
    config = Config()
    config.load(os.path.realpath(THIS_SCRIPT_DIR + "/../optolink2mqtt.yaml"), SCHEMA)
    regs = {r["name"]: r for r in config.config["registers_poll_list"]}
    start = OptolinkVS2Register(regs["holiday_hk1_start"], "prefix")
    end = OptolinkVS2Register(regs["holiday_hk1_end"], "prefix")
    assert start.get_value_from_rawdata(REAL_HW_SAMPLE) == "2027-01-14"
    assert end.get_value_from_rawdata(REAL_HW_SAMPLE) == "2027-01-17"
    assert start.writable and end.writable


#
# app: read-modify-write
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


def send(app, name: str, payload: bytes) -> None:
    app._process_received_mqtt_message(
        Mock(topic=f"prefix/{name}/set", payload=payload)
    )


def assert_read_back_scheduled(app) -> None:
    args = app.scheduler.enter.call_args.args
    assert args[2] == app._sample_read_group
    assert [r.name for r in args[3][0]] == [
        "holiday_hk1_start",
        "holiday_hk1_end",
        "holiday_hk1_end_sensor",
    ]


def test_write_reads_the_register_then_writes_it_whole(monkeypatch, tmp_path):
    app = setup_app(monkeypatch, tmp_path)
    app.optolink_interface.protocol.read_datapoint_ext.return_value = OptolinkVS2RxData(
        ErrorCode.Success, 0xB100, bytearray(REAL_HW_SAMPLE)
    )

    send(app, "holiday_hk1_end", b"2027-01-31")

    protocol = app.optolink_interface.protocol
    protocol.read_datapoint_ext.assert_called_once_with(0xB100, 4)
    address, raw = protocol.write_datapoint_ext.call_args.args
    assert address == 0xB100
    assert raw.hex() == "60517151"  # start unchanged, end = 20849 days
    assert_read_back_scheduled(app)


def test_write_is_skipped_if_the_read_fails(monkeypatch, tmp_path):
    app = setup_app(monkeypatch, tmp_path)
    app.optolink_interface.protocol.read_datapoint_ext.return_value = OptolinkVS2RxData(
        ErrorCode.Timeout, 0xB100, bytearray()
    )

    send(app, "holiday_hk1_start", b"2027-02-01")

    app.optolink_interface.protocol.write_datapoint_ext.assert_not_called()
    assert_read_back_scheduled(app)


def test_invalid_payload_does_not_touch_the_device(monkeypatch, tmp_path):
    app = setup_app(monkeypatch, tmp_path)

    send(app, "holiday_hk1_start", b"not a date")

    app.optolink_interface.protocol.read_datapoint_ext.assert_not_called()
    app.optolink_interface.protocol.write_datapoint_ext.assert_not_called()
    assert_read_back_scheduled(app)


def test_full_register_write_does_not_read_first(monkeypatch, tmp_path):
    app = setup_app(monkeypatch, tmp_path)
    # replace the register with a whole 2-byte DayToDate one
    reg = make_register(byte_filter=None, length=2)
    app.register_list_by_cmd_topic = {reg.get_mqtt_command_topic(): reg}
    app.read_groups = {(reg.address, reg.length): [reg]}

    app._process_received_mqtt_message(
        Mock(topic=reg.get_mqtt_command_topic(), payload=b"2027-01-14")
    )

    app.optolink_interface.protocol.read_datapoint_ext.assert_not_called()
    _, raw = app.optolink_interface.protocol.write_datapoint_ext.call_args.args
    assert raw.hex() == "6051"


#
# read-register mode
#


def test_read_register_report_shows_day_to_date_pairs():
    reg = read_register.build_register(parse_args(["read-register", "0xB100", "4"]))
    rx = OptolinkVS2RxData(ErrorCode.Success, 0xB100, REAL_HW_SAMPLE)

    report = read_register.format_register_details(reg, rx, 0.05)

    assert "DayToDate:" in report
    assert "b:0:1 = 2027-01-14, b:2:3 = 2027-01-17" in report


def test_read_register_report_shows_single_day_to_date():
    reg = read_register.build_register(parse_args(["read-register", "0xB100", "2"]))
    rx = OptolinkVS2RxData(ErrorCode.Success, 0xB100, bytearray.fromhex("0000"))

    report = read_register.format_register_details(reg, rx, 0.05)

    assert "DayToDate:" in report
    assert "not set" in report
