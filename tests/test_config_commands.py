"""
Tests for the "mqtt.commands" and "http" configuration sections (GitHub issue #113).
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

CONFIG = """
config_version: 2
optolink:
  serial_port: /dev/ttyUSB0
mqtt:
  publish_topic_prefix: optolink2mqtt
  broker:
    host: localhost
{mqtt}
{http}
registers_poll_list:
  - name: {name}
    register:
      address: 0x0800
      length: 2
    processing:
      sampling_period_seconds: 60
"""


@pytest.fixture(autouse=True)
def no_token_in_env(monkeypatch):
    monkeypatch.delenv("HTTP_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("HTTP_AUTH_TOKEN_FILE", raising=False)


def write(tmp_path, mqtt="", http="", name="reg") -> str:
    path = tmp_path / "optolink2mqtt.yaml"
    path.write_text(CONFIG.format(mqtt=mqtt, http=http, name=name), encoding="utf-8")
    return str(path)


def load(tmp_path, **kwargs) -> Config:
    config = Config()
    config.load(write(tmp_path, **kwargs))
    return config


def commands(key: str, read: str, write: str, indent: str = "  ") -> str:
    return (
        f"{indent}commands:\n"
        f"{indent}  read_register: {{enabled: true, {key}: '{read}'}}\n"
        f"{indent}  write_register: {{enabled: true, {key}: '{write}'}}\n"
    )


@pytest.mark.parametrize("http", ["", "http:", "http:\n  commands:"])
def test_commands_are_disabled_by_default(tmp_path, http):
    config = load(tmp_path, http=http)
    assert config.config["mqtt"]["commands"] == {
        "read_register": {"enabled": False, "topic": "optolink2mqtt/read_register"},
        "write_register": {"enabled": False, "topic": "optolink2mqtt/write_register"},
    }
    assert config.config["http"] == {
        "host": "127.0.0.1",
        "port": 8080,
        "auth_token": None,
        "commands": {
            "read_register": {"enabled": False, "path": "/api/read_register"},
            "write_register": {"enabled": False, "path": "/api/write_register"},
        },
    }
    assert config.get_enabled_commands("mqtt") == {}
    assert config.get_enabled_commands("http") == {}


def test_enabled_commands(tmp_path):
    config = load(
        tmp_path,
        mqtt="  commands: {read_register: {enabled: true}}",
        http="http: {commands: {write_register: {enabled: true, path: /w}}}",
    )
    assert config.get_enabled_commands("mqtt") == {
        "optolink2mqtt/read_register": "read_register"
    }
    assert config.get_enabled_commands("http") == {"/w": "write_register"}


@pytest.mark.parametrize(
    "read,write", [("a", "a"), ("a/+", "b"), ("#", "b"), ("", "b"), ("a", "a/response")]
)
def test_invalid_topics_are_refused(tmp_path, read, write):
    with pytest.raises(ValueError, match="mqtt.commands"):
        load(tmp_path, mqtt=commands("topic", read, write))


def test_home_assistant_status_topic_is_refused_only_with_discovery(tmp_path):
    mqtt = commands("topic", "ha/status", "b") + (
        "\n  ha_discovery: {enabled: ENABLED, topic: ha}"
    )
    with pytest.raises(ValueError, match="status topic of HomeAssistant"):
        load(tmp_path, mqtt=mqtt.replace("ENABLED", "true"))
    assert "ha/status" in load(
        tmp_path, mqtt=mqtt.replace("ENABLED", "false")
    ).get_enabled_commands("mqtt")


@pytest.mark.parametrize(
    "read,write", [("/a", "/a"), ("a", "/b"), ("/a?b", "/b"), ("//a", "/b")]
)
def test_invalid_paths_are_refused(tmp_path, read, write):
    with pytest.raises(ValueError, match="http.commands"):
        load(tmp_path, http="http:\n" + commands("path", read, write))


def test_request_topic_is_ignored_with_a_warning(tmp_path, caplog):
    config = load(tmp_path, mqtt="  request_topic: foo")
    assert "request_topic" not in config.config["mqtt"]
    assert "'mqtt.request_topic' setting is deprecated" in caplog.text


HTTP_WRITE = "http: {{commands: {{write_register: {{enabled: true}}}}{extra}}}"


def test_auth_token_sources(tmp_path, monkeypatch):
    http = HTTP_WRITE.format(extra=", auth_token: from_config")
    assert load(tmp_path, http=http).config["http"]["auth_token"] == "from_config"

    token_file = tmp_path / "token"
    token_file.write_text("from_file\n")
    monkeypatch.setenv("HTTP_AUTH_TOKEN_FILE", str(token_file))
    assert load(tmp_path, http=http).config["http"]["auth_token"] == "from_file"

    monkeypatch.setenv("HTTP_AUTH_TOKEN", "from_env")
    assert load(tmp_path, http=http).config["http"]["auth_token"] == "from_env"


def test_empty_auth_token_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTP_AUTH_TOKEN", "")
    with pytest.raises(ValueError, match="token is empty"):
        load(tmp_path, http=HTTP_WRITE.format(extra=""))


@pytest.mark.parametrize("token", [" secret", "secret ", "secret\t"])
def test_auth_token_with_surrounding_whitespace_is_refused(tmp_path, token):
    http = HTTP_WRITE.format(extra=f", auth_token: {json.dumps(token)}")
    with pytest.raises(ValueError, match="whitespace"):
        load(tmp_path, http=http)


def test_http_writes_without_token_log_a_warning(tmp_path, caplog):
    load(tmp_path, http=HTTP_WRITE.format(extra=", auth_token: secret"))
    assert "auth_token" not in caplog.text
    load(tmp_path, http=HTTP_WRITE.format(extra=""))
    assert "set 'http.auth_token'" in caplog.text


@pytest.mark.parametrize(
    "name,topic",
    [
        ("read_register", "optolink2mqtt/read_register"),
        ("reg", "optolink2mqtt/reg/set"),
        ("response", "optolink2mqtt"),
    ],
)
def test_register_sharing_a_command_topic_is_refused(
    tmp_path, monkeypatch, caplog, name, topic
):
    mqtt = f"  commands: {{read_register: {{enabled: true, topic: {topic}}}}}"
    monkeypatch.setenv("OPTOLINK2MQTT_CONFIG", write(tmp_path, mqtt=mqtt, name=name))
    monkeypatch.setattr(sys, "argv", ["optolink2mqtt"])
    monkeypatch.setattr(Config, "apply_logging_config", lambda self: None)
    monkeypatch.setattr("optolink2mqtt.optolink2mqtt_app.EnhancedMqttClient", Mock())
    monkeypatch.setattr(
        Optolink2MqttApp, "get_embedded_version", staticmethod(lambda: "test")
    )
    assert Optolink2MqttApp().setup() == 4
    assert "used by 'mqtt.commands'" in caplog.text
