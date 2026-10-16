from __future__ import annotations

import socket
import struct

from universal_plugins.util import CliError, strip_colors

AUTH, EXEC, RESPONSE = 3, 2, 0


class Rcon:
    def __init__(self, host: str, port: int, password: str, timeout: float = 10.0):
        self.host, self.port, self.password, self.timeout = host, port, password, timeout
        self.sock: socket.socket | None = None
        self.next_id = 1

    def __enter__(self) -> "Rcon":
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as e:
            raise CliError(f"RCON connection to {self.host}:{self.port} failed: {e}") from None
        try:
            request_id = self._send(AUTH, self.password)
            while True:
                response_id, kind, _ = self._read()
                if kind == EXEC:
                    break
            if response_id == -1 or response_id != request_id:
                raise CliError("RCON authentication failed (check rcon.password in server.properties)")
        except (CliError, OSError) as e:
            self.sock.close()
            raise CliError(str(e)) from None
        return self

    def __exit__(self, *_):
        if self.sock:
            self.sock.close()

    def command(self, command: str) -> str:
        request_id = self._send(EXEC, command)
        response_id, _, body = self._read()
        while response_id != request_id:
            response_id, _, body = self._read()
        parts = [body]
        while len(parts[-1]) >= 4000:
            self.sock.settimeout(0.5)
            try:
                response_id, _, body = self._read()
            except CliError:
                break
            finally:
                self.sock.settimeout(self.timeout)
            if response_id != request_id:
                break
            parts.append(body)
        return strip_colors("".join(parts)).rstrip()

    def _send(self, kind: int, body: str) -> int:
        request_id = self.next_id
        self.next_id += 1
        payload = struct.pack("<ii", request_id, kind) + body.encode("utf-8") + b"\x00\x00"
        self.sock.sendall(struct.pack("<i", len(payload)) + payload)
        return request_id

    def _read(self) -> tuple[int, int, str]:
        length = struct.unpack("<i", self._exact(4))[0]
        data = self._exact(length)
        request_id, kind = struct.unpack("<ii", data[:8])
        return request_id, kind, data[8:-2].decode("utf-8", "replace")

    def _exact(self, size: int) -> bytes:
        buf = b""
        while len(buf) < size:
            try:
                chunk = self.sock.recv(size - len(buf))
            except socket.timeout:
                raise CliError("RCON response timed out") from None
            if not chunk:
                raise CliError("RCON connection closed by server")
            buf += chunk
        return buf
