"""Bounded connection and strict request-head reader for loopback custody.

Limits apply from accepted socket through response writes. No worker
cancellation, public listener or general-purpose HTTP implementation.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import socket
from time import monotonic

MAX_REQUEST_HEAD_BYTES = 8192
MAX_REQUEST_LINE_BYTES = 2048
MAX_HEADER_COUNT = 32
_HEADER_NAME = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_METHOD = _HEADER_NAME


class RequestHeadError(ValueError):
    """A bounded request cannot be parsed safely."""

    def __init__(self, status: int) -> None:
        super().__init__("custody_request_head_rejected")
        self.status = status


@dataclass(frozen=True)
class ConnectionDeadline:
    """One absolute monotonic deadline; incoming progress never extends it."""

    started: float
    duration_seconds: float
    operation_timeout_seconds: float | None = None

    def remaining(self) -> float:
        elapsed = monotonic() - self.started
        if not 0 <= elapsed < self.duration_seconds:
            raise TimeoutError("custody_connection_deadline_exceeded")
        return self.duration_seconds - elapsed

    def arm(self, connection: socket.socket) -> None:
        """Use the stricter of the original operation cap and remaining budget."""
        remaining = self.remaining()
        if self.operation_timeout_seconds is not None:
            remaining = min(remaining, self.operation_timeout_seconds)
        connection.settimeout(remaining)


def read_request_head(
    connection: socket.socket, deadline: ConnectionDeadline,
) -> tuple[bytes, bytes] | None:
    """Read one CRLF-delimited head, bounded in time, bytes, lines and syntax."""
    data = bytearray()
    while True:
        deadline.arm(connection)
        chunk = connection.recv(min(4096, MAX_REQUEST_HEAD_BYTES + 1 - len(data)))
        deadline.remaining()
        if not chunk:
            if not data:
                return None
            raise RequestHeadError(400)
        data.extend(chunk)
        if len(data) > MAX_REQUEST_HEAD_BYTES:
            raise RequestHeadError(431)
        marker = data.find(b"\r\n\r\n")
        if marker >= 0:
            if marker + 4 != len(data):
                raise RequestHeadError(400)
            break
        if len(data) == MAX_REQUEST_HEAD_BYTES:
            raise RequestHeadError(431)
        if b"\r\n" not in data and len(data) > MAX_REQUEST_LINE_BYTES:
            raise RequestHeadError(414)

    lines = bytes(data[:-4]).split(b"\r\n")
    first, headers = lines[0], lines[1:]
    if len(first) > MAX_REQUEST_LINE_BYTES:
        raise RequestHeadError(414)
    if len(headers) > MAX_HEADER_COUNT:
        raise RequestHeadError(431)
    parts = first.split(b" ")
    if (
        len(parts) != 3 or not _METHOD.fullmatch(parts[0])
        or not parts[1] or any(not 33 <= char <= 126 for char in parts[1])
        or parts[1].startswith(b"//")
        or parts[2] not in (b"HTTP/1.0", b"HTTP/1.1")
    ):
        raise RequestHeadError(400)
    hosts = []
    for line in headers:
        name, separator, value = line.partition(b":")
        if (
            len(line) > MAX_REQUEST_LINE_BYTES
            or not separator or not _HEADER_NAME.fullmatch(name)
            or any(char != 9 and not 32 <= char <= 126 for char in value)
        ):
            raise RequestHeadError(400)
        if name.lower() == b"host":
            hosts.append(value.strip())
    if len(hosts) > 1 or any(not host for host in hosts) or (
        parts[2] == b"HTTP/1.1" and len(hosts) != 1
    ):
        raise RequestHeadError(400)
    return first + b"\r\n", b"".join(line + b"\r\n" for line in headers) + b"\r\n"
