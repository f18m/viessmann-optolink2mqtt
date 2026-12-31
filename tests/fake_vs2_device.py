"""
Fake Viessmann device for end-to-end tests: it speaks the VS2 protocol on a file
descriptor, typically the master side of a pseudo-terminal.
"""

import os
import threading
from typing import Dict

from optolink2mqtt.optolinkvs2_protocol import OptolinkVS2Protocol


class FakeVS2Device(threading.Thread):
    """
    Answers the VS2 handshake, and the Virtual_READ and Virtual_WRITE requests for the
    given registers (bytes by address); any other address gets an error message.
    """

    READ = 0x01
    WRITE = 0x02

    def __init__(self, master_fd: int, registers: Dict[int, bytes]):
        super().__init__(daemon=True)
        self.fd = master_fd
        self.registers = dict(registers)
        self.stop = False

    def _respond(self, msgid: int, function: int, addr: bytes, data: bytes) -> None:
        payload = bytes([msgid, function]) + addr + bytes([len(data)]) + data
        telegram = bytes([0x41, len(payload)]) + payload
        telegram += bytes([OptolinkVS2Protocol.calc_crc(telegram + b"\x00")])
        os.write(self.fd, b"\x06" + telegram)

    def _handle_request(self, telegram: bytes) -> None:
        function, length = telegram[3], telegram[6]
        address = int.from_bytes(telegram[4:6], "big")
        stored = self.registers.get(address)
        if stored is None or len(stored) != length:
            self._respond(0x03, function, telegram[4:6], b"\x01")
        elif function == self.WRITE:
            self.registers[address] = telegram[7 : 7 + length]
            self._respond(0x01, function, telegram[4:6], b"")
        else:
            self._respond(0x01, function, telegram[4:6], stored)

    def run(self):
        buf = b""
        while not self.stop:
            try:
                buf += os.read(self.fd, 64)
            except OSError:
                return
            while buf:
                if buf[0] == 0x04:  # EOT
                    os.write(self.fd, b"\x05")
                    buf = buf[1:]
                elif buf.startswith(b"\x16\x00\x00"):  # START_VS2
                    os.write(self.fd, b"\x06")
                    buf = buf[3:]
                elif buf[0] == 0x41:
                    # STX + length + payload + CRC
                    if len(buf) < 2 or len(buf) < buf[1] + 3:
                        break  # wait for the rest of the telegram
                    end = buf[1] + 3
                    self._handle_request(buf[:end])
                    buf = buf[end:]
                else:
                    buf = buf[1:]
