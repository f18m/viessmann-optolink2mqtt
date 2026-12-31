"""
Tests for the HTTP server running the register commands (GitHub issue #113), up to a
whole app talking to a fake device.
"""

import http.client
import json
import os
import queue
import socket
import sys
import threading
import time
from unittest.mock import Mock

import pytest

THIS_SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
SRC_DIR = os.path.realpath(THIS_SCRIPT_DIR + "/../src")
sys.path.append(SRC_DIR)

from fake_vs2_device import FakeVS2Device  # noqa: E402

from optolink2mqtt.config import Config  # noqa: E402
from optolink2mqtt.http_server import HttpCommandServer, _RequestHandler  # noqa: E402
from optolink2mqtt.optolink2mqtt_app import Optolink2MqttApp  # noqa: E402

READ_PATH = "/api/read_register"
WRITE_PATH = "/api/write_register"
READ_REQUEST = {"address": "0x0800", "length": 2}


def request(port, path=READ_PATH, body=READ_REQUEST, method="POST", headers=None):
    """Returns the status, the decoded JSON body and the headers of the response."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    all_headers = {"Content-Type": "application/json", **(headers or {})}
    try:
        conn.request(method, path, data, all_headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read()), response.headers
    finally:
        conn.close()


@pytest.fixture
def make_server(monkeypatch):
    monkeypatch.setattr(HttpCommandServer, "POLL_INTERVAL_SEC", 0.01)
    servers = []

    def make(run_command=None, auth_token=None):
        server = HttpCommandServer(
            "127.0.0.1",
            0,  # any free port
            auth_token,
            {READ_PATH: "read_register"},
            run_command or Mock(return_value={"success": True}),
        )
        servers.append(server)
        server.start()
        return server

    yield make
    for server in servers:
        server.stop()


def test_command_is_run_with_the_body(make_server):
    server = make_server()
    status, body, headers = request(server.server_port, READ_PATH + "?x=1", b'{"a": 1}')
    assert (status, body) == (200, {"success": True})
    assert headers["Content-Type"] == "application/json"
    server.run_command.assert_called_once_with("read_register", b'{"a": 1}')


@pytest.mark.parametrize(
    "code,status",
    [
        ("invalid_request", 400),
        ("device_error", 502),
        ("optolink_disconnected", 503),
        ("busy", 503),
        ("timeout", 504),
    ],
)
def test_error_codes_are_mapped_to_http_statuses(make_server, code, status):
    response = {"success": False, "error": {"code": code, "message": "m"}}
    server = make_server(Mock(return_value=response))
    assert request(server.server_port)[:2] == (status, response)


@pytest.mark.parametrize(
    "kwargs,status",
    [
        ({"path": "/"}, 404),
        ({"path": WRITE_PATH}, 404),  # not enabled
        ({"method": "GET"}, 405),
        ({"method": "PUT"}, 405),
        ({"headers": {"Content-Type": "text/plain"}}, 415),
        ({"headers": {"Content-Type": "application/x-www-form-urlencoded"}}, 415),
        ({"headers": {"Content-Length": "-1"}, "body": b""}, 400),
        ({"headers": {"Content-Length": "9" * 5000}, "body": b""}, 413),
        ({"headers": {"Transfer-Encoding": "chunked"}, "body": b""}, 411),
    ],
)
def test_refused_requests_run_no_command(make_server, kwargs, status):
    server = make_server()
    got, body, _ = request(server.server_port, **kwargs)
    assert got == status
    assert body["success"] is False
    server.run_command.assert_not_called()


def test_too_long_body_is_refused(make_server):
    server = make_server()
    # only the header: the server answers without reading the body
    got, _, _ = request(
        server.server_port, body=b"", headers={"Content-Length": "100000"}
    )
    assert got == 413
    server.run_command.assert_not_called()


@pytest.mark.parametrize(
    "authorization",
    [None, "secret", "Basic secret", "Bearer", "Bearer wrong", "Bearer é"],
)
def test_wrong_token_is_refused(make_server, authorization):
    server = make_server(auth_token="secret")
    headers = {} if authorization is None else {"Authorization": authorization}
    status, _, response_headers = request(server.server_port, headers=headers)
    assert status == 401
    assert response_headers["WWW-Authenticate"] == "Bearer"
    server.run_command.assert_not_called()


def test_right_token_is_accepted(make_server):
    server = make_server(auth_token="secret")
    headers = {"Authorization": "Bearer secret"}
    assert request(server.server_port, headers=headers)[0] == 200


def test_non_ascii_token_is_accepted(make_server):
    # the last byte of "à" in UTF-8 is a non-breaking space in latin-1
    server = make_server(auth_token="segretà")
    headers = {"Authorization": "Bearer segretà".encode("utf-8")}
    assert request(server.server_port, headers=headers)[0] == 200


@pytest.mark.parametrize(
    "start",
    [
        b"",  # slow request line
        b"POST /api/read_register HTTP/1.0\r\nX: ",  # slow header
        b"POST /api/read_register HTTP/1.0\r\nContent-Length: 4000\r\n\r\n",  # slow body
    ],
)
def test_slow_request_is_closed_at_the_deadline(make_server, monkeypatch, start):
    monkeypatch.setattr(_RequestHandler, "timeout", 0.5)
    server = make_server()
    begin = time.monotonic()
    with socket.create_connection(("127.0.0.1", server.server_port)) as s:
        s.sendall(start)
        s.settimeout(0.05)
        closed = False
        # keep sending bytes, more often than the timeout
        while not closed and time.monotonic() < begin + 10:
            try:
                s.sendall(b"a")
                closed = s.recv(100) == b""
            except socket.timeout:
                pass
            except OSError:
                closed = True
    assert closed
    assert 0.4 < time.monotonic() - begin < 5
    server.run_command.assert_not_called()


def test_command_may_run_longer_than_the_request_deadline(make_server, monkeypatch):
    monkeypatch.setattr(_RequestHandler, "timeout", 0.3)

    def run_command(name, payload):
        time.sleep(0.6)
        return {"success": True}

    server = make_server(run_command)
    assert request(server.server_port)[0] == 200


def test_excess_connections_are_closed_and_slots_are_released(make_server):
    server = make_server()
    idle = [
        socket.create_connection(("127.0.0.1", server.server_port))
        for _ in range(HttpCommandServer.MAX_CONCURRENT_REQUESTS)
    ]
    try:
        with pytest.raises((http.client.HTTPException, OSError)):
            request(server.server_port)
    finally:
        for s in idle:
            s.close()

    deadline = time.monotonic() + 5
    while True:
        try:
            assert request(server.server_port)[0] == 200
            break
        except (http.client.HTTPException, OSError):
            assert time.monotonic() < deadline, "the slots were not released"
            time.sleep(0.05)


#
# App: hand-over from the HTTP threads to the main thread
#


def test_timed_out_command_is_cancelled(monkeypatch):
    monkeypatch.setattr(Optolink2MqttApp, "COMMAND_TIMEOUT_SEC", 0.05)
    app = Optolink2MqttApp()
    app.optolink_interface = Mock()
    payload = json.dumps({"address": 1, "length": 1, "value": 1}).encode()

    response = app.submit_command("write_register", payload)
    assert response["error"]["code"] == "timeout"
    assert "not executed" in response["error"]["message"]

    # the main thread gets to it too late: nothing must be written
    app._process_queue_item(app.message_queue.get_nowait())
    assert app.optolink_interface.method_calls == []


def test_command_is_refused_when_the_queue_is_full():
    app = Optolink2MqttApp()
    app.message_queue = queue.Queue(1)
    app.message_queue.put("something")
    response = app.submit_command("read_register", json.dumps(READ_REQUEST).encode())
    assert response["error"]["code"] == "busy"


def test_invalid_command_is_refused_without_queuing_it():
    app = Optolink2MqttApp()
    response = app.submit_command("read_register", b"{}")
    assert response["error"]["code"] == "invalid_request"
    assert app.message_queue.empty()


#
# End to end
#

CONFIG = """
config_version: 2
optolink:
  serial_port: {serial_port}
mqtt:
  publish_topic_prefix: prefix
  broker:
    host: localhost
http:
  port: {port}
  commands:
    read_register:
      enabled: true
    write_register:
      enabled: true
registers_poll_list:
  - name: polled
    register:
      address: 0x2000
      length: 1
    processing:
      sampling_period_seconds: 600
"""


def make_app(monkeypatch, tmp_path, serial_port, port) -> Optolink2MqttApp:
    config_file = tmp_path / "optolink2mqtt.yaml"
    config_file.write_text(CONFIG.format(serial_port=serial_port, port=port))
    monkeypatch.setenv("OPTOLINK2MQTT_CONFIG", str(config_file))
    monkeypatch.setattr(sys, "argv", ["optolink2mqtt"])
    monkeypatch.setattr(Config, "apply_logging_config", lambda self: None)
    monkeypatch.setattr(
        Optolink2MqttApp, "get_embedded_version", staticmethod(lambda: "test")
    )
    client = Mock()
    client.consume_disconnect_notification.return_value = False
    client.check_if_time_to_send_discovery_messages.return_value = False
    monkeypatch.setattr(
        "optolink2mqtt.optolink2mqtt_app.EnhancedMqttClient", Mock(return_value=client)
    )
    app = Optolink2MqttApp()
    assert app.setup() == 0
    return app


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_run_fails_when_the_http_port_is_taken(monkeypatch, tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        app = make_app(monkeypatch, tmp_path, "/dev/null", s.getsockname()[1])
        assert app.run() == 8
    app.enhanced_mqtt_client.connect.assert_not_called()


def test_end_to_end(monkeypatch, tmp_path):
    pty = pytest.importorskip("pty")
    master, slave = pty.openpty()
    device = FakeVS2Device(master, {0x0800: b"\x2a\x01", 0x2000: b"\x05"})
    device.start()
    port = free_port()
    app = make_app(monkeypatch, tmp_path, os.ttyname(slave), port)
    results = {}

    def client():
        try:
            results["read"] = request(port)
            results["unknown"] = request(port, body={"address": 1, "length": 1})
            results["write"] = request(
                port, WRITE_PATH, {"address": "0x2000", "length": 1, "value": 9}
            )
            deadline = time.monotonic() + 5
            publish = app.enhanced_mqtt_client.publish
            while time.monotonic() < deadline:
                if any(c.args == ("prefix/polled", 9) for c in publish.mock_calls):
                    results["read_back"] = True
                    break
                time.sleep(0.02)
        finally:
            app.request_stop("test")

    thread = threading.Thread(target=client)

    # the first command arrives once run() is executing: before that, keep_running is reset
    connect = app.optolink_interface.connect

    def connect_and_start_client():
        connect()
        thread.start()

    app.optolink_interface.connect = connect_and_start_client
    try:
        assert app.run() == 0
        thread.join()
    finally:
        app.optolink_interface.disconnect()
        device.stop = True
        os.close(slave)
        os.close(master)

    status, body, _ = results["read"]
    assert (status, body["raw"], body["value"]) == (200, "2a01", 298)
    status, body, _ = results["unknown"]
    assert (status, body["error"]["code"]) == (502, "device_error")
    assert results["write"][0] == 200
    assert device.registers[0x2000] == b"\x09"
    # the polled register is published again, with the new value
    assert results["read_back"] is True
    # the port is closed when the app stops
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
