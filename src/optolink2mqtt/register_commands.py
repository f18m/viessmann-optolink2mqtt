"""
register_commands.py
----------------
Commands reading or writing an arbitrary register, received as JSON over MQTT or HTTP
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

import json
from datetime import tzinfo
from typing import Any

from .optolink_interface import OptolinkInterface
from .optolinkvs2_protocol import MAX_ADDRESS, MAX_DATA_LEN
from .optolinkvs2_register import OptolinkVS2Register

# names of the commands, also used as keys of the "commands" sections of the config file
READ_REGISTER = "read_register"
WRITE_REGISTER = "write_register"
COMMANDS = (READ_REGISTER, WRITE_REGISTER)

# error codes found in the "error.code" key of a response
ERROR_INVALID_REQUEST = "invalid_request"
ERROR_DISCONNECTED = "optolink_disconnected"
ERROR_DEVICE = "device_error"
ERROR_BUSY = "busy"
ERROR_TIMEOUT = "timeout"

# largest JSON payload accepted, in bytes: a legitimate one is much shorter
MAX_PAYLOAD_LEN = 4096


class CommandError(Exception):
    """Raised when a command cannot be parsed or executed."""

    def __init__(self, code: str, message: str, request_id: str | int | None = None):
        super().__init__(message)
        self.code = code
        self.request_id = request_id


def error_response(
    name: str, code: str, message: str, request_id: str | int | None = None
) -> dict[str, Any]:
    """
    Returns the response to a command that failed.
    """
    return {
        "success": False,
        "command": name,
        "request_id": request_id,
        "error": {"code": code, "message": message},
    }


class RegisterCommand:
    """
    A validated request to read or write once an arbitrary register, whether or not it is
    in the configuration file. It does not know which transport (MQTT, HTTP) carried it.

    parse() can run on any thread; execute() talks to the device, so it must run on the
    main thread only.
    """

    # "enum" needs a dictionary of labels, which exists only in the configuration file
    SUPPORTED_TYPES = tuple(
        t
        for t in OptolinkVS2Register.SUPPORTED_TYPES
        if t != OptolinkVS2Register.TYPE_ENUM
    )

    REQUIRED_KEYS = {
        READ_REGISTER: ("address", "length"),
        WRITE_REGISTER: ("address", "length", "value"),
    }
    OPTIONAL_KEYS = (
        "signed",
        "scale_factor",
        "byte_filter",
        "type",
        "encoding",
        "request_id",
    )

    def __init__(
        self,
        name: str,
        register: OptolinkVS2Register,
        value_rawdata: bytearray | None = None,
        request_id: str | int | None = None,
    ) -> None:
        self.name = name
        self.register = register
        self.value_rawdata = value_rawdata  # only for WRITE_REGISTER
        self.request_id = request_id

    @classmethod
    def parse(
        cls, name: str, payload: bytes, device_timezone: tzinfo | None = None
    ) -> RegisterCommand:
        """
        Builds the command from its JSON payload, which comes from the network and cannot
        be trusted. Raises CommandError if it is not valid.
        """
        request = cls._load_json(payload)

        request_id = request.get("request_id")
        if request_id is not None and (
            isinstance(request_id, bool) or not isinstance(request_id, (str, int))
        ):
            raise CommandError(
                ERROR_INVALID_REQUEST, "'request_id' must be a string or an integer"
            )

        try:
            required = cls.REQUIRED_KEYS[name]
            missing = [k for k in required if k not in request]
            if missing:
                raise ValueError(f"missing keys: {missing}")
            unknown = sorted(set(request) - set(required) - set(cls.OPTIONAL_KEYS))
            if unknown:
                raise ValueError(f"unknown keys: {unknown}")

            register = OptolinkVS2Register.from_parameters(
                cls._get_address(request),
                cls._get_length(request),
                signed=cls._get_signed(request),
                scale_factor=cls._get_scale_factor(request),
                byte_filter=cls._get_string(request, "byte_filter", None),
                type=cls._get_type(request),
                encoding=cls._get_string(
                    request, "encoding", OptolinkVS2Register.ENCODING_LITTLE_ENDIAN
                ),
                writable=name == WRITE_REGISTER,
                device_timezone=device_timezone,
            )
            value_rawdata = None
            if name == WRITE_REGISTER:
                value_rawdata = cls._encode_value(register, request["value"])
        except ValueError as e:
            raise CommandError(ERROR_INVALID_REQUEST, str(e), request_id) from e

        return cls(name, register, value_rawdata, request_id)

    def execute(self, interface: OptolinkInterface) -> dict[str, Any]:
        """
        Runs the command on the device and returns the response.
        Raises CommandError if the Optolink is not connected or the device reports a
        failure, and serial.SerialException or termios.error if the serial port fails.

        The outcome is not counted towards the consecutive failures that re-initialize
        the VS2 protocol: probing addresses unknown to the device is a normal use.
        """
        if not interface.is_connected():
            raise CommandError(
                ERROR_DISCONNECTED,
                "the Optolink device is not connected; retry later",
                self.request_id,
            )

        reg = self.register
        if self.name == WRITE_REGISTER:
            rx_data = interface.write_register_rawdata(reg, self.value_rawdata)
        else:
            rx_data = interface.read_register_rawdata(reg)
        if not rx_data.is_successful():
            raise CommandError(
                ERROR_DEVICE,
                f"{self.name} failed on register 0x{reg.address:04X} with length "
                f"{reg.length}: {rx_data.receive_code.name}",
                self.request_id,
            )

        response = {
            "success": True,
            "command": self.name,
            "request_id": self.request_id,
            "address": f"0x{reg.address:04X}",
            "length": reg.length,
        }
        if self.name == READ_REGISTER:
            data = bytearray(rx_data.data)
            if len(data) != reg.length:
                raise CommandError(
                    ERROR_DEVICE,
                    f"the device returned {len(data)} bytes ({data.hex()}) instead of {reg.length}",
                    self.request_id,
                )
            response["raw"] = data.hex()
            response["value"] = reg.get_value_from_rawdata(data)
        return response

    #
    # Validation of the JSON payload: these methods raise ValueError
    #

    @staticmethod
    def _load_json(payload: bytes) -> dict[str, Any]:
        if len(payload) > MAX_PAYLOAD_LEN:
            raise CommandError(
                ERROR_INVALID_REQUEST,
                f"the payload is longer than {MAX_PAYLOAD_LEN} bytes",
            )

        try:
            # UnicodeDecodeError and JSONDecodeError are ValueErrors; deeply nested
            # arrays raise RecursionError
            request = json.loads(payload.decode("utf-8"))
        except (ValueError, RecursionError) as e:
            raise CommandError(
                ERROR_INVALID_REQUEST, f"the payload is not valid JSON: {e}"
            ) from e
        if not isinstance(request, dict):
            raise CommandError(
                ERROR_INVALID_REQUEST, "the payload must be a JSON object"
            )
        return request

    @staticmethod
    def _is_int(value: Any) -> bool:
        # in Python a bool is an int as well
        return isinstance(value, int) and not isinstance(value, bool)

    @classmethod
    def _get_address(cls, request: dict[str, Any]) -> int:
        address = request["address"]
        if isinstance(address, str):
            # JSON has no hexadecimal numbers
            try:
                address = int(address, 0)
            except ValueError:
                pass  # reported below
        if not cls._is_int(address) or not 0 <= address <= MAX_ADDRESS:
            raise ValueError(
                f"'address' must be a string like \"0x00F8\" or an integer, between 0 and 0x{MAX_ADDRESS:04X}"
            )
        return address

    @classmethod
    def _get_length(cls, request: dict[str, Any]) -> int:
        length = request["length"]
        if not cls._is_int(length) or not 1 <= length <= MAX_DATA_LEN:
            raise ValueError(
                f"'length' must be an integer between 1 and {MAX_DATA_LEN}"
            )
        return length

    @staticmethod
    def _get_signed(request: dict[str, Any]) -> bool:
        signed = request.get("signed", False)
        if not isinstance(signed, bool):
            raise ValueError("'signed' must be true or false")
        return signed

    @classmethod
    def _get_scale_factor(cls, request: dict[str, Any]) -> float:
        error = "'scale_factor' must be a finite number greater than zero"
        scale = request.get("scale_factor", 1.0)
        if not cls._is_int(scale) and not isinstance(scale, float):
            raise ValueError(error)
        try:
            scale = float(scale)
        except OverflowError:
            raise ValueError(error)
        # NOTE: this also rejects NaN
        if not 0.0 < scale < float("inf"):
            raise ValueError(error)
        return scale

    @staticmethod
    def _get_string(request: dict[str, Any], key: str, default: str | None):
        value = request.get(key)
        if value is None:
            return default
        if not isinstance(value, str):
            raise ValueError(f"'{key}' must be a string")
        return value

    @classmethod
    def _get_type(cls, request: dict[str, Any]) -> str | None:
        type_ = cls._get_string(request, "type", None)
        if type_ is not None and type_ not in cls.SUPPORTED_TYPES:
            raise ValueError(f"'type' must be one of {list(cls.SUPPORTED_TYPES)}")
        return type_

    @classmethod
    def _encode_value(cls, register: OptolinkVS2Register, value: Any) -> bytearray:
        if not cls._is_int(value) and not isinstance(value, (float, str)):
            raise ValueError("'value' must be a number or a string")
        # same conversion as the payload of a "<register>/set" MQTT topic
        rawdata = register.get_rawdata_from_value(str(value))
        if rawdata is None:
            raise ValueError(
                f"'value' {value!r} cannot be written as type '{register.type}' in "
                f"{register.value_length} {'signed' if register.signed else 'unsigned'} byte(s)"
            )
        return rawdata
