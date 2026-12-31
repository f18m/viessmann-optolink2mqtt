"""
Tests for the "mqtt.commands" and "http" configuration sections (GitHub issue #113).
"""

import json
import os
import socket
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
  publish_topic_prefix: {prefix}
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


def write(tmp_path, mqtt="", http="", name="reg", prefix="my/prefix") -> str:
    path = tmp_path / "optolink2mqtt.yaml"
    path.write_text(
        CONFIG.format(mqtt=mqtt, http=http, name=name, prefix=prefix), encoding="utf-8"
    )
    return str(path)


def load(tmp_path, **kwargs) -> Config:
    config = Config()
    config.load(write(tmp_path, **kwargs))
    return config


@pytest.mark.parametrize("http", ["", "http:", "http:\n  commands:"])
def test_commands_are_disabled_by_default(tmp_path, http):
    config = load(tmp_path, http=http)
    assert config.config["mqtt"]["commands"] == {
        "read_register": {"enabled": False},
        "write_register": {"enabled": False},
    }
    assert config.config["http"] == {
        "host": "127.0.0.1",
        "port": 8080,
        "auth_token": None,
        "commands": {
            "read_register": {"enabled": False},
            "write_register": {"enabled": False},
        },
    }
    assert config.get_enabled_commands("mqtt") == {}
    assert config.get_enabled_commands("http") == {}


ENABLED = "commands: {read_register: {enabled: true}, write_register: {enabled: true}}"


@pytest.mark.parametrize("prefix", ["my/prefix", "my/prefix/"])
def test_topics_and_paths_of_the_enabled_commands(tmp_path, prefix):
    config = load(
        tmp_path, mqtt=f"  {ENABLED}", http=f"http: {{{ENABLED}}}", prefix=prefix
    )
    assert config.get_enabled_commands("mqtt") == {
        "my/prefix/read_register": "read_register",
        "my/prefix/write_register": "write_register",
    }
    assert config.get_enabled_commands("http") == {
        "/api/read_register": "read_register",
        "/api/write_register": "write_register",
    }


def test_only_the_enabled_command_is_returned(tmp_path):
    config = load(tmp_path, mqtt="  commands: {write_register: {enabled: true}}")
    assert list(config.get_enabled_commands("mqtt").values()) == ["write_register"]
    assert config.get_enabled_commands("http") == {}


def test_default_topics_start_with_the_hostname_like_the_registers(tmp_path):
    path = write(tmp_path, mqtt=f"  {ENABLED}")
    with open(path, encoding="utf-8") as f:
        text = f.read().replace("  publish_topic_prefix: my/prefix\n", "")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    config = Config()
    config.load(path)
    assert f"optolink2mqtt/{socket.gethostname()}/read_register" in (
        config.get_enabled_commands("mqtt")
    )


def test_topics_and_paths_are_not_configurable(tmp_path):
    with pytest.raises(ValueError, match="mqtt.commands.read_register.topic"):
        load(tmp_path, mqtt="  commands: {read_register: {enabled: true, topic: a}}")
    with pytest.raises(ValueError, match="http.commands.read_register.path"):
        load(tmp_path, http="http: {commands: {read_register: {path: /a}}}")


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
    "enabled,name,exit_code",
    [("true", "Read Register", 4), ("true", "reg", 0), ("false", "Read Register", 0)],
)
def test_register_sharing_the_topic_of_an_enabled_command_is_refused(
    tmp_path, monkeypatch, caplog, enabled, name, exit_code
):
    mqtt = f"  commands: {{read_register: {{enabled: {enabled}}}}}"
    monkeypatch.setenv("OPTOLINK2MQTT_CONFIG", write(tmp_path, mqtt=mqtt, name=name))
    monkeypatch.setattr(sys, "argv", ["optolink2mqtt"])
    monkeypatch.setattr(Config, "apply_logging_config", lambda self: None)
    monkeypatch.setattr("optolink2mqtt.optolink2mqtt_app.EnhancedMqttClient", Mock())
    monkeypatch.setattr(
        Optolink2MqttApp, "get_embedded_version", staticmethod(lambda: "test")
    )
    assert Optolink2MqttApp().setup() == exit_code
    assert ("used by 'mqtt.commands'" in caplog.text) == (exit_code == 4)
