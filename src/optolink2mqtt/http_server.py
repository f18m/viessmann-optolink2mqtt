"""
http_server.py
----------------
HTTP server running the register commands of register_commands.py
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

from __future__ import annotations

import hmac
import io
import json
import logging
import socket
import socketserver
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from . import register_commands

# HTTP status of the responses reporting an error, by error code
_ERROR_STATUS = {
    register_commands.ERROR_INVALID_REQUEST: HTTPStatus.BAD_REQUEST,
    register_commands.ERROR_DEVICE: HTTPStatus.BAD_GATEWAY,
    register_commands.ERROR_DISCONNECTED: HTTPStatus.SERVICE_UNAVAILABLE,
    register_commands.ERROR_BUSY: HTTPStatus.SERVICE_UNAVAILABLE,
    register_commands.ERROR_TIMEOUT: HTTPStatus.GATEWAY_TIMEOUT,
}


class _RequestRefused(Exception):
    """Raised when an HTTP request is refused before running any command."""

    def __init__(self, status: HTTPStatus, message: str, **headers: str) -> None:
        super().__init__(message)
        self.status = status
        self.headers = headers


class _DeadlineReader(io.RawIOBase):
    """
    Reads from a socket until a deadline. The timeout of the socket alone restarts at each
    received byte, so a slow client could keep its connection open forever.
    """

    def __init__(self, sock: socket.socket, timeout_sec: float) -> None:
        super().__init__()
        self._sock = sock
        self._deadline = time.monotonic() + timeout_sec

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        remaining_sec = self._deadline - time.monotonic()
        if remaining_sec <= 0:
            raise socket.timeout("the request was not received in time")
        previous_timeout_sec = self._sock.gettimeout()
        self._sock.settimeout(remaining_sec)
        try:
            return self._sock.recv_into(buffer)
        finally:
            # the response has its own time
            self._sock.settimeout(previous_timeout_sec)


class _RequestHandler(BaseHTTPRequestHandler):
    """Handles a single HTTP request, on its own thread."""

    server: HttpCommandServer

    # seconds a client has to send its whole request, and then to receive the response,
    # before its connection is closed
    timeout = 10

    server_version = "optolink2mqtt"
    sys_version = ""

    def setup(self) -> None:
        super().setup()
        # each connection carries a single request (HTTP/1.0)
        self.rfile.close()
        self.rfile = io.BufferedReader(_DeadlineReader(self.connection, self.timeout))

    def _handle(self) -> None:
        try:
            status, body = self._run_command()
            headers = {}
        except _RequestRefused as e:
            status, headers = e.status, e.headers
            body = {
                "success": False,
                "error": {
                    "code": register_commands.ERROR_INVALID_REQUEST,
                    "message": str(e),
                },
            }
        self._send_json(status, body, headers)

    # the methods other than POST are refused with a JSON response as well
    do_POST = do_GET = do_PUT = do_PATCH = do_DELETE = _handle

    def _run_command(self) -> tuple[HTTPStatus, dict[str, Any]]:
        payload = self._read_body()
        self._check_authorization()

        command = self.server.command_by_path.get(self.path.split("?", 1)[0])
        if command is None:
            raise _RequestRefused(HTTPStatus.NOT_FOUND, "unknown path")
        if self.command != "POST":
            raise _RequestRefused(
                HTTPStatus.METHOD_NOT_ALLOWED, "use the POST method", Allow="POST"
            )
        # browsers let any web page POST other content types to any host, without asking
        # the server first: requiring JSON keeps those pages from running commands
        if self.headers.get_content_type() != "application/json":
            raise _RequestRefused(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "the 'Content-Type' header must be 'application/json'",
            )

        response = self.server.run_command(command, payload)
        if response["success"]:
            return HTTPStatus.OK, response
        return _ERROR_STATUS[response["error"]["code"]], response

    def _read_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding") is not None:
            raise _RequestRefused(
                HTTPStatus.LENGTH_REQUIRED, "chunked requests are not supported"
            )
        length = self.headers.get("Content-Length", "0")
        if not (length.isascii() and length.isdigit()):
            raise _RequestRefused(HTTPStatus.BAD_REQUEST, "invalid 'Content-Length'")
        # compare the number of digits first: int() refuses very long strings
        if len(length) > 9 or int(length) > register_commands.MAX_PAYLOAD_LEN:
            raise _RequestRefused(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                f"the body is longer than {register_commands.MAX_PAYLOAD_LEN} bytes",
            )
        return self.rfile.read(int(length))

    def _check_authorization(self) -> None:
        token = self.server.auth_token
        if token is None:
            return
        scheme, _, credentials = self.headers.get("Authorization", "").partition(" ")
        # http.server decodes the headers as latin-1; compare in constant time
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            credentials.strip(" \t").encode("latin-1", errors="replace"),
            token.encode("utf-8"),
        ):
            raise _RequestRefused(
                HTTPStatus.UNAUTHORIZED,
                "missing or wrong bearer token",
                **{"WWW-Authenticate": "Bearer"},
            )

    def _send_json(
        self, status: HTTPStatus, body: dict[str, Any], headers: dict[str, str]
    ) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        # ascii() escapes the control characters sent by the client
        logging.info(f"HTTP {self.client_address[0]}: {ascii(format % args)}")


class HttpCommandServer(ThreadingHTTPServer):
    """
    HTTP server running the register commands received as JSON.

    Each request is handled on its own thread, which must never use the serial port: it
    calls run_command(name, payload), which hands the command over to the main thread and
    returns its response.
    """

    # requests handled at the same time; more connections are closed right away
    MAX_CONCURRENT_REQUESTS = 16
    # how often the server thread checks whether it must stop
    POLL_INTERVAL_SEC = 0.5

    daemon_threads = True
    # do not wait for the requests in progress when stopping
    block_on_close = False

    def __init__(
        self,
        host: str,
        port: int,
        auth_token: str | None,
        command_by_path: dict[str, str],
        run_command: Callable[[str, bytes], dict[str, Any]],
    ) -> None:
        """
        Binds the listening socket; raises OSError if that is not possible.
        Requests are served only after start() is called.
        """
        self.auth_token = auth_token
        self.command_by_path = command_by_path
        self.run_command = run_command
        self._free_slots = threading.BoundedSemaphore(self.MAX_CONCURRENT_REQUESTS)
        self._thread: threading.Thread | None = None
        if ":" in host:
            self.address_family = socket.AF_INET6
        super().__init__((host, port), _RequestHandler)

    def server_bind(self) -> None:
        # skip HTTPServer.server_bind(): it looks up the host name in the DNS, which can
        # block the startup for several seconds
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def start(self) -> None:
        """
        Starts serving requests on a background thread.
        """
        self._thread = threading.Thread(
            target=self.serve_forever,
            args=(self.POLL_INTERVAL_SEC,),
            name="http-server",
            daemon=True,
        )
        self._thread.start()
        logging.info(
            f"HTTP server listening on {self.server_name}:{self.server_port} "
            f"for {sorted(self.command_by_path)}"
        )

    def stop(self) -> None:
        """
        Stops accepting requests and closes the listening socket.
        """
        if self._thread is not None:
            self.shutdown()
            self._thread.join()
            self._thread = None
        self.server_close()

    def process_request(self, request, client_address) -> None:
        if not self._free_slots.acquire(blocking=False):
            logging.warning(
                f"HTTP request from {client_address[0]} refused: too many concurrent requests"
            )
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            # the thread that would release the slot was not started
            self._free_slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._free_slots.release()

    def handle_error(self, request, client_address) -> None:
        # e.g. the client disconnected before reading the response
        logging.warning(
            f"Error while serving the HTTP request of {client_address[0]}",
            exc_info=True,
        )
