"""
optolinkvs2_register.py
----------------
Definition of OptolinkVS2Register class
Copyright 2026 Francesco Montorsi (object-oriented rewrite)
Copyright 2024 philippoo66 (get_value)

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

from datetime import date, datetime, timedelta, tzinfo
from typing import Dict, Any

# import hashlib
import json
import logging
import math
import re

from jinja2 import StrictUndefined, TemplateError, meta
from jinja2.sandbox import SandboxedEnvironment

from . import datetime_bcd


class OptolinkVS2Register:
    """
    Represents a register to be read or written inside the Viessmann device, via the Optolink interface.
    Each register is defined by its metadata (name, address, length, signed/unsigned, scale factor, etc.)
    and possibly HomeAssistant discovery information.

    Notably, this class does NOT store a specific VALUE for the register itself; rather it provides methods
    to EXTRACT the value from raw data read from the device, or to CONVERT a value into raw data suitable
    to be written into the device.
    """

    MAX_DECIMALS = 2

    # supported values for the "type" register attribute:
    #  - int:          integer, little-endian unless "encoding" says otherwise
    #  - float:        integer multiplied by the scale factor
    #  - enum:         integer mapped to a label by the "enum" dictionary
    #  - datetime_bcd: 8-byte Viessmann DateTimeBCD, published as ISO 8601
    #  - day_to_date:  Viessmann DayToDate, an unsigned 16-bit little-endian count of
    #                  days since 1970-01-01, published as an ISO 8601 date
    TYPE_INT = "int"
    TYPE_FLOAT = "float"
    TYPE_ENUM = "enum"
    TYPE_DATETIME_BCD = "datetime_bcd"
    TYPE_DAY_TO_DATE = "day_to_date"
    SUPPORTED_TYPES = (
        TYPE_INT,
        TYPE_FLOAT,
        TYPE_ENUM,
        TYPE_DATETIME_BCD,
        TYPE_DAY_TO_DATE,
    )

    # DayToDate: number of bytes, epoch and the day count meaning "not set"
    DAY_TO_DATE_LENGTH = 2
    DAY_TO_DATE_EPOCH = date(1970, 1, 1)
    DAY_TO_DATE_UNSET = 0
    # payload published on MQTT for a date that is not set; HomeAssistant shows it as "unknown"
    UNSET_PAYLOAD = datetime_bcd.UNSET_PAYLOAD

    # supported values for the "encoding" register attribute, i.e. the byte order of
    # int/float/enum registers, mapped to the int.from_bytes()/int.to_bytes() byteorder
    ENCODING_LITTLE_ENDIAN = "little_endian"
    ENCODING_BIG_ENDIAN = "big_endian"
    SUPPORTED_ENCODINGS = {ENCODING_LITTLE_ENDIAN: "little", ENCODING_BIG_ENDIAN: "big"}

    # name of the variable holding the decoded value inside a "formatter" template
    FORMATTER_VARIABLE = "x"

    # formatters are user-provided Jinja2 templates: render them in a sandbox, and fail
    # on any undefined name instead of silently rendering it as an empty string
    _FORMATTER_ENV = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False)

    # characters removed from register names by _sanitize_name()
    _DROPPED_CHARS = re.compile(r"[()\[\]{}\"']")
    # runs of characters replaced by a single underscore by _sanitize_name()
    _SEPARATOR_CHARS = re.compile(r"[^a-z0-9]+")

    def __init__(
        self,
        reg: Dict[str, Any],
        mqtt_base_topic: str,
        device_timezone: tzinfo | None = None,
    ):
        """
        reg is an entry of 'registers_poll_list', with its "register" and "processing"
        sections, as returned by Config.load() (i.e. with every default filled in).
        device_timezone is the timezone of the Viessmann device clock, used only by
        datetime_bcd registers; None means the local timezone of the host.
        """
        # basic metadata
        self.name = reg["name"]
        self.sanitized_name = self._sanitize_name(self.name)
        register = reg["register"]
        processing = reg["processing"]
        self.sampling_period_sec = processing["sampling_period_seconds"]
        self.mqtt_base_topic = mqtt_base_topic
        if self.mqtt_base_topic.endswith("/"):
            self.mqtt_base_topic = self.mqtt_base_topic[:-1]

        # register definition
        self.address = int(register["address"])
        self.length = int(register["length"])
        self.signed = bool(register["signed"])
        self.writable = bool(register["writable"])
        self.scale_factor = float(register["scale_factor"])
        self.enum_dict = register["enum"]
        self.type = register["type"]
        self.encoding = register["encoding"]

        # processing applied to the raw data read from the device:
        # byte_filter is either None or a string in the format "b:<start>:<end>" (inclusive)
        self.byte_filter = processing["byte_filter"]
        self._byte_filter_slice = self._parse_byte_filter(self.byte_filter)
        # the bytes that hold the value: those selected by the byte filter, or all of them
        self._value_slice = self._byte_filter_slice or slice(0, self.length)
        self.value_length = self._value_slice.stop - self._value_slice.start
        self.device_timezone = device_timezone
        self.check_type_validity()
        self._byteorder = OptolinkVS2Register.SUPPORTED_ENCODINGS[self.encoding]

        # optional Jinja2 template applied to the decoded value before publishing it
        self.formatter = processing["formatter"]
        self._formatter_template = self._compile_formatter(self.formatter)

        # the type cannot change, so the decoder and encoder are chosen once here
        cls = OptolinkVS2Register
        codecs = {
            cls.TYPE_INT: (self._get_int_from_rawdata, self._get_rawdata_from_int),
            cls.TYPE_FLOAT: (
                self._get_float_from_rawdata,
                self._get_rawdata_from_float,
            ),
            cls.TYPE_ENUM: (self._get_enum_from_rawdata, self._get_rawdata_from_enum),
            cls.TYPE_DATETIME_BCD: (
                self._get_datetime_bcd_from_rawdata,
                self._get_rawdata_from_datetime_bcd,
            ),
            cls.TYPE_DAY_TO_DATE: (
                self._get_day_to_date_from_rawdata,
                self._get_rawdata_from_day_to_date,
            ),
        }
        self._value_from_rawdata, self._rawdata_from_value = codecs[self.type]

        # optional Home Assistant discovery configuration
        self.ha_discovery = reg["ha_discovery"]
        if self.ha_discovery is not None:
            self.check_ha_discovery_validity()

    @classmethod
    def from_parameters(
        cls,
        address: int,
        length: int,
        signed: bool = False,
        scale_factor: float = 1.0,
        byte_filter: str | None = None,
        type: str | None = None,
        encoding: str = ENCODING_LITTLE_ENDIAN,
        writable: bool = False,
        device_timezone: tzinfo | None = None,
    ) -> OptolinkVS2Register:
        """
        Builds a register that is not in the configuration file, to read or write it once.
        When type is None, it is "float" if there is a scale factor and "int" otherwise.
        Raises ValueError if the parameters do not describe a valid register.
        """
        if type is None:
            type = cls.TYPE_FLOAT if scale_factor != 1.0 else cls.TYPE_INT
        return cls(
            {
                "name": f"register_0x{address:04x}",
                "register": {
                    "address": address,
                    "length": length,
                    "type": type,
                    "encoding": encoding,
                    "signed": signed,
                    "scale_factor": scale_factor,
                    "enum": None,
                    "writable": writable,
                },
                "processing": {
                    "sampling_period_seconds": 60,
                    "byte_filter": byte_filter,
                    "formatter": None,
                },
                "ha_discovery": None,
            },
            mqtt_base_topic="",
            device_timezone=device_timezone,
        )

    def _sanitize_name(self, name: str) -> str:
        """
        Returns a sanitized version of the given name, suitable to be used as MQTT topic part
        or HomeAssistant unique ID part: only lowercase ASCII letters, digits and single
        underscores, never at the start or end.
        Brackets, quotes and non-ASCII characters are dropped; any other run of characters
        (spaces, punctuation, MQTT wildcards '+' and '#', ...) becomes a single underscore.
        Raises ValueError if nothing is left.
        """
        sanitized = name.lower()
        sanitized = OptolinkVS2Register._DROPPED_CHARS.sub("", sanitized)
        sanitized = sanitized.encode("ascii", errors="ignore").decode("ascii")
        sanitized = OptolinkVS2Register._SEPARATOR_CHARS.sub("_", sanitized).strip("_")
        if not sanitized:
            raise ValueError(
                f"Register name '{name}' contains no letters or digits usable in an MQTT topic"
            )
        return sanitized

    def _parse_byte_filter(self, byte_filter: str | None) -> slice | None:
        """
        Parses a byte filter in the format "b:<start>:<end>" (both indexes inclusive)
        into a slice. Returns None if no byte filter is configured.
        Raises ValueError if the byte filter is malformed or out of the register bounds.
        """
        if byte_filter is None:
            return None

        parts = str(byte_filter).split(":")
        try:
            if len(parts) != 3 or parts[0] != "b":
                raise ValueError("expected format 'b:<start>:<end>'")
            start = int(parts[1])
            end = int(parts[2])
        except ValueError as e:
            raise ValueError(
                f"Register '{self.name}' has invalid byte_filter '{byte_filter}': {e}"
            )
        if not 0 <= start <= end < self.length:
            raise ValueError(
                f"Register '{self.name}' has invalid byte_filter '{byte_filter}': "
                f"indexes must satisfy 0 <= start <= end < length ({self.length})"
            )
        return slice(start, end + 1)

    def check_type_validity(self) -> None:
        """
        Checks that the register "type" is coherent with the rest of the register definition.
        Raises ValueError if it is not.
        """
        cls = OptolinkVS2Register
        if self.type not in cls.SUPPORTED_TYPES:
            raise ValueError(
                f"Register '{self.name}' has invalid type '{self.type}'; expected one of {list(cls.SUPPORTED_TYPES)}"
            )

        if self.encoding not in cls.SUPPORTED_ENCODINGS:
            raise ValueError(
                f"Register '{self.name}' has invalid encoding '{self.encoding}'; expected one of {list(cls.SUPPORTED_ENCODINGS)}"
            )

        if self.enum_dict is not None and self.type != cls.TYPE_ENUM:
            raise ValueError(
                f"Register '{self.name}' has an 'enum' dictionary but type '{self.type}'; "
                f"set 'type: {cls.TYPE_ENUM}'"
            )
        if self.type == cls.TYPE_ENUM and self.enum_dict is None:
            raise ValueError(
                f"Register '{self.name}' has type '{cls.TYPE_ENUM}' but no 'enum' dictionary"
            )

        if self.scale_factor != 1.0 and self.type != cls.TYPE_FLOAT:
            raise ValueError(
                f"Register '{self.name}' has scale_factor {self.scale_factor:g} but type '{self.type}'; "
                f"a scale factor is allowed only with 'type: {cls.TYPE_FLOAT}'"
            )

        if self.type == cls.TYPE_DATETIME_BCD:
            if self.length != datetime_bcd.DATETIME_BCD_LENGTH:
                raise ValueError(
                    f"Register '{self.name}' has type '{cls.TYPE_DATETIME_BCD}' but length {self.length}; "
                    f"expected {datetime_bcd.DATETIME_BCD_LENGTH}"
                )
            if (
                self.signed
                or self.byte_filter is not None
                or self.encoding != cls.ENCODING_LITTLE_ENDIAN
            ):
                raise ValueError(
                    f"Register '{self.name}' has type '{cls.TYPE_DATETIME_BCD}', "
                    "which cannot be combined with 'signed', 'byte_filter' or 'encoding'"
                )

        if self.type == cls.TYPE_DAY_TO_DATE:
            if self.value_length != cls.DAY_TO_DATE_LENGTH:
                raise ValueError(
                    f"Register '{self.name}' has type '{cls.TYPE_DAY_TO_DATE}' but decodes "
                    f"{self.value_length} bytes; expected {cls.DAY_TO_DATE_LENGTH} (set 'length: "
                    f"{cls.DAY_TO_DATE_LENGTH}', or a 2-byte 'byte_filter' on a longer register)"
                )
            if self.signed or self.encoding != cls.ENCODING_LITTLE_ENDIAN:
                raise ValueError(
                    f"Register '{self.name}' has type '{cls.TYPE_DAY_TO_DATE}', "
                    "which cannot be combined with 'signed' or 'encoding'"
                )

    def _compile_formatter(self, formatter: str | None):
        """
        Compiles the "formatter" Jinja2 template, or returns None if no formatter is configured.
        Raises ValueError if the template is invalid, uses a variable other than the decoded
        value, or is configured on a writable register.
        """
        if formatter is None:
            return None

        var = OptolinkVS2Register.FORMATTER_VARIABLE
        if self.writable:
            # values written over MQTT are parsed as plain (unformatted) values, so a
            # formatted state would not round-trip
            raise ValueError(
                f"Register '{self.name}' has a 'formatter' but is writable; "
                "a formatter is allowed only on read-only registers"
            )
        env = OptolinkVS2Register._FORMATTER_ENV
        try:
            unknown = meta.find_undeclared_variables(env.parse(formatter)) - {var}
            template = env.from_string(formatter)
        except TemplateError as e:
            raise ValueError(
                f"Register '{self.name}' has invalid formatter '{formatter}': {e}"
            )
        if unknown:
            raise ValueError(
                f"Register '{self.name}' has invalid formatter '{formatter}': it uses the "
                f"undefined variable(s) {sorted(unknown)}; only '{var}' (the decoded value) is available"
            )
        return template

    def _apply_formatter(
        self, value: str | int | float | None
    ) -> str | int | float | None:
        """
        Renders the formatter template with the given decoded value, if a formatter is configured.
        Returns None (nothing to publish) if the value is None or the template fails to render.
        """
        if self._formatter_template is None or value is None:
            return value
        try:
            return self._formatter_template.render(
                {OptolinkVS2Register.FORMATTER_VARIABLE: value}
            )
        except Exception as e:
            # the template is user-provided: any error it raises must not stop the app
            logging.error(
                f"Register '{self.name}' formatter '{self.formatter}' failed on value {value!r}: {e}"
            )
            return None

    def get_human_readable_description(self) -> str:
        """
        Returns a human-readable description for this register
        """
        return f"name=[{self.name}], addr=0x{self.address:04X}, len={self.length}, type={self.type}, encoding={self.encoding}, signed={self.signed}, scale={self.scale_factor}, byte_filter={self.byte_filter}, enum={self.enum_dict}, formatter={self.formatter}, has HA discovery={self.ha_discovery is not None}"

    def get_next_occurrence_in_seconds(self) -> float:
        """
        Returns the sampling period in seconds
        """
        return self.sampling_period_sec

    def get_value_from_rawdata(self, rawdata: bytearray) -> str | int | float | None:
        """
        Returns the value of the register from the given raw data.
        NOTE: This function was named "bytesval" in original optolink-splitter codebase.

        This function will return a string for "enum", "datetime_bcd" and "day_to_date" registers,
        an integer for "int" registers and a float for "float" registers.
        If a "formatter" is configured, the decoded value is passed through it and
        the rendered string is returned instead.
        In case of invalid conversion, None is returned.
        """
        return self._apply_formatter(self._value_from_rawdata(rawdata))

    def get_rawdata_from_value(self, str_value: str) -> bytearray | None:
        """
        Converts a generic string into the raw data (bytearray) of the value, i.e. the
        bytes selected by the byte filter, or the whole register if there is none.
        Use merge_value_into_rawdata() to obtain the bytes to write into the device.
        Returns None in case of conversion error.
        """
        return self._rawdata_from_value(str_value)

    def writes_part_of_register(self) -> bool:
        """
        Returns True if the value occupies only part of the register (because of a byte
        filter), so a write must first read the register to preserve the other bytes.
        """
        return self.value_length != self.length

    def merge_value_into_rawdata(
        self, value_rawdata: bytearray, current_rawdata: bytearray | None = None
    ) -> bytearray | None:
        """
        Returns the raw data of the whole register to write into the device: the value
        raw data (as returned by get_rawdata_from_value()) placed at the bytes selected
        by the byte filter, the other bytes being taken from current_rawdata, i.e. the
        register as just read from the device.
        current_rawdata is needed only if writes_part_of_register() is True.
        Returns None if current_rawdata is missing or does not have the register length.
        """
        if not self.writes_part_of_register():
            return bytearray(value_rawdata)
        if current_rawdata is None or len(current_rawdata) != self.length:
            logging.error(
                f"Cannot write register '{self.name}': the bytes outside its byte_filter "
                f"'{self.byte_filter}' must be read first, but the read returned "
                f"{'nothing' if current_rawdata is None else bytes(current_rawdata).hex()}"
            )
            return None
        merged = bytearray(current_rawdata)
        merged[self._value_slice] = value_rawdata
        return merged

    #
    # Decoders: one per register type, selected in __init__
    #

    def _get_int_from_rawdata(self, rawdata: bytearray) -> int:
        """
        Decodes the register (or the bytes selected by its byte filter) as an integer,
        in the byte order given by its encoding.
        """
        rawdata = rawdata[self._value_slice]

        val = int.from_bytes(rawdata, byteorder=self._byteorder, signed=self.signed)

        if not self.signed:
            maxpossible_value = int.from_bytes(
                [0xFF] * self.value_length, byteorder="little", signed=False
            )
            # integers only: a long register does not fit a float
            if val * 10 > maxpossible_value * 9:
                logging.warning(
                    f"Register '{self.name}' read value {rawdata.hex()} is suspiciously close to the max possible value {maxpossible_value} for a {self.value_length}-long value, which might indicate a SIGNED value was read in a register declared as UNSIGNED. Did you forget to declare this register as SIGNED?"
                )
        return val

    def _get_float_from_rawdata(self, rawdata: bytearray) -> float | None:
        """
        Decodes the register as an integer multiplied by the scale factor.
        Returns None if the result is too large for a float.
        """
        try:
            val = self._get_int_from_rawdata(rawdata) * self.scale_factor
            finite = math.isfinite(val)
        except OverflowError:
            finite = False
        if not finite:
            logging.error(
                f"Register '{self.name}' read value {bytes(rawdata).hex()} is too large once "
                f"multiplied by the scale factor {self.scale_factor}"
            )
            return None
        return round(val, OptolinkVS2Register.MAX_DECIMALS)

    def _get_enum_from_rawdata(self, rawdata: bytearray) -> str:
        """
        Decodes the register (or the bytes selected by its byte filter) as an integer
        and maps it to its label in the enum dictionary.
        """
        val = int.from_bytes(
            rawdata[self._value_slice], byteorder=self._byteorder, signed=self.signed
        )
        return self.enum_dict.get(val, f"Unknown ({val})")

    def _get_datetime_bcd_from_rawdata(self, rawdata: bytearray) -> str | None:
        """
        Decodes a DateTimeBCD register into an ISO 8601 string carrying the UTC offset
        of the device timezone, e.g. "2026-11-27T11:53:53+01:00".
        Returns "None" if the date/time is not set on the device, or None if the raw
        data is not a valid DateTimeBCD value.
        """
        try:
            naive = datetime_bcd.decode(bytes(rawdata))
        except ValueError as e:
            logging.error(
                f"Register '{self.name}' read value {bytes(rawdata).hex()} is not a valid DateTimeBCD: {e}"
            )
            return None
        if naive is None:
            return datetime_bcd.UNSET_PAYLOAD
        if self.device_timezone is not None:
            aware = naive.replace(tzinfo=self.device_timezone)
        else:
            try:
                aware = naive.astimezone()  # interpret as host local time
            except (ValueError, OverflowError, OSError) as e:
                logging.error(
                    f"Register '{self.name}' read value {bytes(rawdata).hex()} cannot be "
                    f"converted to the host timezone: {e}"
                )
                return None
        return aware.isoformat()

    def _get_day_to_date_from_rawdata(self, rawdata: bytearray) -> str:
        """
        Decodes a DayToDate value (the 2 bytes selected by the byte filter, or the whole
        register) into an ISO 8601 date, e.g. "2027-01-14".
        Returns "None" for day 0 (1970-01-01), which Viessmann uses for "not set".
        """
        days = int.from_bytes(rawdata[self._value_slice], byteorder="little")
        if days == OptolinkVS2Register.DAY_TO_DATE_UNSET:
            return OptolinkVS2Register.UNSET_PAYLOAD
        return (
            OptolinkVS2Register.DAY_TO_DATE_EPOCH + timedelta(days=days)
        ).isoformat()

    #
    # Encoders: one per register type, selected in __init__.
    # The payload comes from MQTT and cannot be trusted.
    #

    def _get_rawdata_from_int(self, str_value: str) -> bytearray | None:
        """
        Encodes an integer payload, e.g. "42".
        """
        try:
            val = int(str_value)
        except ValueError:
            return self._log_invalid_number(str_value)
        return self._int_to_rawdata(val, str_value)

    def _get_rawdata_from_float(self, str_value: str) -> bytearray | None:
        """
        Encodes a number payload, e.g. "21.5", dividing it by the scale factor.
        """
        # float() accepts "nan" and "inf", which cannot be converted to int
        try:
            val = int(
                round(
                    float(str_value) / self.scale_factor,
                    OptolinkVS2Register.MAX_DECIMALS,
                )
            )
        except (ValueError, OverflowError):
            return self._log_invalid_number(str_value)
        return self._int_to_rawdata(val, str_value)

    def _get_rawdata_from_enum(self, str_value: str) -> bytearray | None:
        """
        Encodes one of the labels of the enum dictionary.
        """
        reverse_enum = {v: k for k, v in self.enum_dict.items()}
        if str_value not in reverse_enum:
            logging.error(
                f"Invalid value '{str_value}' for register '{self.name}'; valid values are: {list(self.enum_dict.values())}"
            )
            return None
        return self._int_to_rawdata(reverse_enum[str_value], str_value)

    def _get_rawdata_from_datetime_bcd(self, str_value: str) -> bytearray | None:
        """
        Converts an ISO 8601 date/time into DateTimeBCD raw data.
        A date/time with a timezone (e.g. the UTC one sent by HomeAssistant) is converted
        to the device timezone; one without timezone is taken as device local time.
        An empty payload, "None", or any date before year 2000 clears the date/time.
        """
        s = str_value.strip()
        if s == "" or s.lower() == datetime_bcd.UNSET_PAYLOAD.lower():
            return datetime_bcd.encode(None)
        if s.endswith(("Z", "z")):
            # fromisoformat() accepts the "Z" suffix only since Python 3.11
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            logging.error(
                f"Invalid value '{str_value}' for register '{self.name}': not an ISO 8601 date/time"
            )
            return None
        if dt.tzinfo is not None:
            # astimezone(None) converts to the host local timezone; it fails close to
            # the first and last years supported by datetime
            try:
                dt = dt.astimezone(self.device_timezone).replace(tzinfo=None)
            except (ValueError, OverflowError, OSError) as e:
                logging.error(
                    f"Invalid value '{str_value}' for register '{self.name}': it cannot be "
                    f"converted to the device timezone: {e}"
                )
                return None
        return datetime_bcd.encode(dt.replace(microsecond=0))

    def _get_rawdata_from_day_to_date(self, str_value: str) -> bytearray | None:
        """
        Converts an ISO 8601 date, e.g. "2027-01-14" as sent by the HomeAssistant "date"
        platform, into DayToDate raw data.
        An empty payload or "None" clears the date (day 0, i.e. 1970-01-01).
        """
        cls = OptolinkVS2Register
        s = str_value.strip()
        if s == "" or s.lower() == cls.UNSET_PAYLOAD.lower():
            days = cls.DAY_TO_DATE_UNSET
        else:
            try:
                days = (date.fromisoformat(s) - cls.DAY_TO_DATE_EPOCH).days
            except ValueError:
                logging.error(
                    f"Invalid value '{str_value}' for register '{self.name}': not an ISO 8601 date (YYYY-MM-DD)"
                )
                return None
        max_days = (1 << (8 * cls.DAY_TO_DATE_LENGTH)) - 1
        if not 0 <= days <= max_days:
            last = cls.DAY_TO_DATE_EPOCH + timedelta(days=max_days)
            logging.error(
                f"Invalid value '{str_value}' for register '{self.name}': a DayToDate "
                f"must be between {cls.DAY_TO_DATE_EPOCH.isoformat()} and {last.isoformat()}"
            )
            return None
        return bytearray(days.to_bytes(cls.DAY_TO_DATE_LENGTH, byteorder="little"))

    def _log_invalid_number(self, str_value: str) -> None:
        logging.error(
            f"Invalid value '{str_value}' for register '{self.name}': not a valid finite number"
        )
        return None

    def _int_to_rawdata(self, val: int, str_value: str) -> bytearray | None:
        """
        Returns the bytes of the given integer, in the byte order given by the register
        encoding, or None if it does not fit the value length (the bytes selected by the
        byte filter, or the whole register) and signedness.
        """
        try:
            return bytearray(
                val.to_bytes(
                    self.value_length, byteorder=self._byteorder, signed=self.signed
                )
            )
        except OverflowError:
            logging.error(
                f"Value '{str_value}' for register '{self.name}' cannot be represented in {self.value_length} "
                f"{'signed' if self.signed else 'unsigned'} bytes."
            )
            return None

    def is_within_write_bounds(self, rawdata: bytearray) -> bool:
        """
        Returns True if the value encoded in the given raw data (as returned by
        get_rawdata_from_value()) respects the 'min' and 'max' limits configured
        in the HomeAssistant discovery metadata, if any.
        These limits are enforced here as well, since any MQTT client (not only
        HomeAssistant) can publish on the command topic.
        """
        if (
            self.type
            not in (OptolinkVS2Register.TYPE_INT, OptolinkVS2Register.TYPE_FLOAT)
            or self.ha_discovery is None
        ):
            return True

        # compare the value that will actually be written, after rounding to the
        # register resolution
        val = int.from_bytes(rawdata, byteorder=self._byteorder, signed=self.signed)
        val = round(val * self.scale_factor, OptolinkVS2Register.MAX_DECIMALS)

        min_val = self.ha_discovery.get("min")
        max_val = self.ha_discovery.get("max")
        if (min_val is not None and val < min_val) or (
            max_val is not None and val > max_val
        ):
            logging.error(
                f"Value {val} for register '{self.name}' is outside the configured range "
                f"[{min_val if min_val is not None else '-inf'}, {max_val if max_val is not None else '+inf'}]"
            )
            return False
        return True

    #
    # MQTT helpers
    #

    def get_mqtt_state_topic(self) -> str:
        return f"{self.mqtt_base_topic}/{self.sanitized_name}"

    def get_mqtt_command_topic(self) -> str:
        return f"{self.mqtt_base_topic}/{self.sanitized_name}/set"

    #
    # MQTT/HomeAssistant Discovery Message helpers
    #

    def check_ha_discovery_validity(self) -> None:
        """
        Checks if HA discovery information are coherent with the register definition.
        Raises ValueError if they are not.
        """
        # ensure ha_discovery is a dict
        if not isinstance(self.ha_discovery, dict):
            raise ValueError(
                f"Register '{self.name}' has invalid HA discovery configuration."
            )

        # required parameters: name & platform
        if self.ha_discovery["name"] is None or self.ha_discovery["name"] == "":
            raise ValueError(
                f"Register '{self.name}' has invalid HA discovery 'name' property."
            )
        if self.ha_discovery["platform"] is None or self.ha_discovery["platform"] == "":
            raise ValueError(
                f"Register '{self.name}' has invalid HA discovery 'platform' property."
            )

        HA_PLATFORMS_WRITABLE = ["switch", "select", "number", "datetime", "date"]

        if self.writable and self.ha_discovery["platform"] not in HA_PLATFORMS_WRITABLE:
            raise ValueError(
                f"Register '{self.name}' is writable but has incompatible HA discovery 'platform' property '{self.ha_discovery['platform']}'."
            )
        if not self.writable and self.ha_discovery["platform"] in HA_PLATFORMS_WRITABLE:
            raise ValueError(
                f"Register '{self.name}' is not writable but has incompatible HA discovery 'platform' property '{self.ha_discovery['platform']}'."
            )

        # the "datetime" platform publishes ISO 8601 date/times, which only datetime_bcd registers produce
        if (
            self.ha_discovery["platform"] == "datetime"
            and self.type != OptolinkVS2Register.TYPE_DATETIME_BCD
        ):
            raise ValueError(
                f"Register '{self.name}' uses HA discovery 'platform' property 'datetime', "
                f"which requires 'type: {OptolinkVS2Register.TYPE_DATETIME_BCD}' (found '{self.type}')."
            )

        # the "date" platform publishes ISO 8601 dates, which only day_to_date registers produce
        if (
            self.ha_discovery["platform"] == "date"
            and self.type != OptolinkVS2Register.TYPE_DAY_TO_DATE
        ):
            raise ValueError(
                f"Register '{self.name}' uses HA discovery 'platform' property 'date', "
                f"which requires 'type: {OptolinkVS2Register.TYPE_DAY_TO_DATE}' (found '{self.type}')."
            )

        # HomeAssistant discards the whole discovery message of a sensor with "options"
        # unless its device class is "enum", and it has no state class or unit
        if (
            self.ha_discovery["platform"] == "sensor"
            and self.ha_discovery_has_options()
        ):
            if self.ha_discovery.get("device_class") != "enum":
                raise ValueError(
                    f"Register '{self.name}' has 'type: {OptolinkVS2Register.TYPE_ENUM}' and HA discovery "
                    f"'platform' property 'sensor', which requires 'device_class: enum' "
                    f"(found '{self.ha_discovery.get('device_class')}')."
                )
            for key in ("state_class", "unit_of_measurement"):
                if self.ha_discovery.get(key) is not None:
                    raise ValueError(
                        f"Register '{self.name}' has 'type: {OptolinkVS2Register.TYPE_ENUM}' and HA discovery "
                        f"'platform' property 'sensor', which cannot have a '{key}'."
                    )

    def ha_discovery_has_options(self) -> bool:
        """
        Returns True if the HomeAssistant discovery message lists the labels of the enum
        dictionary as "options": for "select" and "sensor" enum registers whose published
        value is the label itself, i.e. without a formatter.
        """
        return (
            self.ha_discovery is not None
            and self.ha_discovery["platform"] in ("select", "sensor")
            and self.enum_dict is not None
            and self._formatter_template is None
        )

    def get_ha_unique_id(self, device_name: str) -> str:
        """
        Returns a reasonable-unique ID to be used inside HA discovery messages
        """
        sanitized_address = self.address.to_bytes(2, "little").hex()
        return f"{device_name}-{self.sanitized_name}-{sanitized_address}"

    def get_ha_discovery_payload(
        self,
        device_name: str,
        optolink2mqtt_ver: str,
        device_dict: Dict[str, str],
        default_expire_after: int,
    ) -> str:
        """
        Returns an HomeAssistant MQTT discovery message associated with this register.
        This method is only available for registers having their "ha_discovery" metadata
        populated in the configuration file.
        See https://www.home-assistant.io/integrations/mqtt/#discovery-messages
        """
        if self.ha_discovery is None:
            return None

        # basic MQTT discovery message structure:
        msg = {
            "name": self.ha_discovery["name"],
            "device": device_dict,
            "origin": {
                "name": "optolink2mqtt",
                "sw": optolink2mqtt_ver,
                "url": "https://github.com/f18m/viessmann-optolink2mqtt",
            },
            # unique_id is required when used with device-based discovery
            "unique_id": self.get_ha_unique_id(device_name),
            # the state topic is always populated as it's mandatory for all platforms
            "state_topic": self.get_mqtt_state_topic(),
        }

        # parameters that are optionals from optolink2mqtt perspective:
        # note that HomeAssistant might require some of them depending on the 'platform' used
        optional_parameters = [
            "icon",
            "device_class",
            "state_class",
            "unit_of_measurement",
            "entity_category",
            "payload_on",
            "payload_off",
            "availability_topic",
            "payload_available",
            "payload_not_available",
            "min",
            "max",
            "step",
            "mode",
            "optimistic",
            "value_template",
        ]
        for o in optional_parameters:
            # NOTE: compare against None, since falsy values like "optimistic: false"
            # or "min: 0" are meaningful and must be forwarded to HomeAssistant
            if self.ha_discovery.get(o) is not None:
                msg[o] = self.ha_discovery[o]

        if self.ha_discovery_has_options():
            msg["options"] = list(self.enum_dict.values())

        # "command_topic" is populated only for platforms that allow HomeAssistant to send commands / write values:
        if self.writable:
            msg["command_topic"] = self.get_mqtt_command_topic()

        # expire_after is populated with user preference or a meaningful default value:
        if self.ha_discovery.get("expire_after") is not None:
            msg["expire_after"] = self.ha_discovery["expire_after"]
        elif default_expire_after:
            msg["expire_after"] = default_expire_after

        return json.dumps(msg)

    def get_ha_discovery_topic(self, ha_topic: str, device_name: str) -> str:
        """
        Returns the TOPIC associated with the PAYLOAD returned by get_ha_discovery_payload()
        """
        # the topic shall be in format
        #   <discovery_prefix>/<component>/[<node_id>/]<object_id>/config
        # where
        #   "component" is the platform (sensor, switch, select, number, etc.)
        #   "node_id" is the name of the device that groups all the entities
        #   "object_id" is an ID unique inside the component
        # see https://www.home-assistant.io/integrations/mqtt/#discovery-topic
        unique_id = self.get_ha_unique_id(device_name)
        return f"{ha_topic}/{self.ha_discovery['platform']}/{device_name}/{unique_id}/config"
