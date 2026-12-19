"""Opt-in HTTPS acquisition of the exact independently pinned TrustLog head.

The transport is read-only. It neither discovers nor advances trust pins,
authenticates a UTC provider, or changes the live verifier.
"""
from __future__ import annotations

import re
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass

from veritas_os.audit.custody_tls_access import CustodyClientIdentity
from veritas_os.audit.custody_transport_deadline import ConnectionDeadline
from veritas_os.audit.freshness_bound_snapshot import (
    MAX_RECEIPT_BYTES,
    _digest,
    _identifier,
    _number,
    _require_current,
    _verify_head,
)
from veritas_os.audit.observed_ledger_linkage import HeadObservation

HEAD_PATH = "/v1/trustlog/snapshot-head/latest"
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_MAX_RESPONSE_HEAD_BYTES = 8192
_MAX_RESPONSE_LINE_BYTES = 2048
_MAX_RESPONSE_HEADERS = 32
_MAX_RESOLVED_ADDRESSES = 32
_HEADER_NAME = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_STATUS_LINE = re.compile(rb"HTTP/1\.[01] ([0-9]{3})(?: [\x20-\x7e]*)?")


class HttpsHeadError(ValueError):
    """No authenticated pinned-head observation can be returned."""


def _connect_tcp(hostname: str, port: int, deadline: ConnectionDeadline) -> socket.socket:
    """Resolve once; share the remaining budget across TCP address attempts.

    DNS itself is a blocking OS call. Reject late resolution, rather than
    claiming to cancel it. Never retry an HTTP request or failed TLS peer.
    """
    deadline.remaining()
    addresses = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    deadline.remaining()
    if not 1 <= len(addresses) <= _MAX_RESOLVED_ADDRESSES:
        raise HttpsHeadError("head_address_count_invalid")
    for family, kind, protocol, _, address in addresses:
        deadline.remaining()
        raw = socket.socket(family, kind, protocol)
        try:
            deadline.arm(raw)
            raw.connect(address)
            deadline.remaining()
            return raw
        except OSError:
            raw.close()
            deadline.remaining()
    raise HttpsHeadError("head_transport_unavailable")


def _recv(connection: ssl.SSLSocket, deadline: ConnectionDeadline, size: int) -> bytes:
    deadline.arm(connection)
    chunk = connection.recv(size)
    deadline.remaining()
    return chunk


def _read_response(connection: ssl.SSLSocket, deadline: ConnectionDeadline) -> bytes:
    """Read one strict HTTP response head and exact bounded receipt body.

    No buffered readline or read(size) across repeated socket waits.
    Only bytes already received beyond the declared body can be rejected;
    the client closes the connection without waiting for a remote EOF.
    """
    data = bytearray()
    while True:
        chunk = _recv(connection, deadline, min(4096, _MAX_RESPONSE_HEAD_BYTES + 1 - len(data)))
        if not chunk:
            raise HttpsHeadError("head_response_incomplete")
        data.extend(chunk)
        marker = data.find(b"\r\n\r\n")
        if marker >= 0:
            if marker + 4 > _MAX_RESPONSE_HEAD_BYTES:
                raise HttpsHeadError("head_response_headers_too_large")
            break
        if len(data) >= _MAX_RESPONSE_HEAD_BYTES:
            raise HttpsHeadError("head_response_headers_too_large")

    first, *lines = bytes(data[:marker]).split(b"\r\n")
    status = _STATUS_LINE.fullmatch(first)
    if len(first) > _MAX_RESPONSE_LINE_BYTES or status is None:
        raise HttpsHeadError("head_response_status_invalid")
    if status[1] != b"200":
        raise HttpsHeadError("head_http_not_ok")
    if len(lines) > _MAX_RESPONSE_HEADERS:
        raise HttpsHeadError("head_response_headers_too_large")
    headers: dict[bytes, list[bytes]] = {}
    for line in lines:
        name, separator, value = line.partition(b":")
        if (
            len(line) > _MAX_RESPONSE_LINE_BYTES
            or not separator or not _HEADER_NAME.fullmatch(name)
            or any(char != 9 and not 32 <= char <= 126 for char in value)
        ):
            raise HttpsHeadError("head_response_header_invalid")
        headers.setdefault(name.lower(), []).append(value.strip(b" \t"))
    types = headers.get(b"content-type", [])
    if len(types) != 1 or types[0].lower() != b"application/json":
        raise HttpsHeadError("head_content_type")
    if b"content-encoding" in headers:
        raise HttpsHeadError("head_encoding_unsupported")
    if b"transfer-encoding" in headers:
        raise HttpsHeadError("head_transfer_unsupported")
    lengths = headers.get(b"content-length", [])
    if (
        len(lengths) != 1 or not re.fullmatch(rb"[1-9][0-9]{0,4}", lengths[0])
        or int(lengths[0]) > MAX_RECEIPT_BYTES
    ):
        raise HttpsHeadError("head_size_invalid")

    size = int(lengths[0])
    body = data[marker + 4:]
    if len(body) > size:
        raise HttpsHeadError("head_body_surplus")
    while len(body) < size:
        chunk = _recv(connection, deadline, min(4096, size - len(body)))
        if not chunk:
            raise HttpsHeadError("head_body_incomplete")
        body.extend(chunk)
    deadline.remaining()
    return bytes(body)


@dataclass(frozen=True)
class HttpsPinnedHeadObserver:
    """Deployment-controlled adapter for the composed snapshot verifier.

    All fields, including the CA and clock callback, are trusted operator
    configuration. Never derive them from ledger rows, HTTP input or a
    receipt. Exact head/sequence pins are mandatory and never advanced.
    """

    hostname: str
    port: int
    ca_pem: str
    trusted_custody_key: bytes
    expected_head_sha256: str
    expected_sequence: int
    deployment_id: str
    ledger_id: str
    observe_utc_interval: Callable[[], tuple[int, int]]
    max_snapshot_age_seconds: int
    max_clock_uncertainty_seconds: int
    timeout_seconds: float = 5.0
    client_identity: CustodyClientIdentity | None = None

    def _validate(self) -> None:
        if (
            type(self.hostname) is not str or not 0 < len(self.hostname) <= 253
            or any(not _LABEL.fullmatch(label) for label in self.hostname.split("."))
            or not _number(self.port, 1, 65535)
            or type(self.ca_pem) is not str or not 0 < len(self.ca_pem) <= 65536
            or type(self.trusted_custody_key) is not bytes
            or len(self.trusted_custody_key) != 32
            or not _digest(self.expected_head_sha256)
            or not _number(self.expected_sequence, 1)
            or not _identifier(self.deployment_id) or not _identifier(self.ledger_id)
            or not callable(self.observe_utc_interval)
            or not _number(self.max_snapshot_age_seconds, 1)
            or not _number(self.max_clock_uncertainty_seconds)
            or type(self.timeout_seconds) not in (int, float)
            or not 0.1 <= self.timeout_seconds <= 10
            or (self.client_identity is not None
                and type(self.client_identity) is not CustodyClientIdentity)
        ):
            raise HttpsHeadError("independent_https_configuration_required")

    def _fetch(self) -> bytes:
        # Explicit CA only, no ambient root fallback or environment proxy.
        deadline = ConnectionDeadline(time.monotonic(), self.timeout_seconds)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.hostname_checks_common_name = False
        context.load_verify_locations(cadata=self.ca_pem)
        if self.client_identity is not None:
            self.client_identity.configure(context)
        with _connect_tcp(self.hostname, self.port, deadline) as raw:
            deadline.arm(raw)
            with context.wrap_socket(raw, server_hostname=self.hostname) as connection:
                deadline.remaining()
                if self.client_identity is not None:
                    self.client_identity.require_server(connection)
                request = (
                    f"GET {HEAD_PATH} HTTP/1.1\r\n"
                    f"Host: {self.hostname}:{self.port}\r\n"
                    "Accept: application/json\r\n"
                    "Connection: close\r\n"
                    "Cache-Control: no-cache, no-store\r\n\r\n"
                ).encode("ascii")
                deadline.arm(connection)
                connection.sendall(request)
                deadline.remaining()
                return _read_response(connection, deadline)

    def __call__(self) -> HeadObservation:
        self._validate()
        started = time.monotonic()
        try:
            receipt = self._fetch()
        except (OSError, ValueError) as exc:
            if isinstance(exc, HttpsHeadError):
                raise
            raise HttpsHeadError("head_transport_unavailable") from None

        payload = _verify_head(
            receipt, trusted_public_key=self.trusted_custody_key,
            expected_head_sha256=self.expected_head_sha256,
            expected_sequence=self.expected_sequence,
            deployment_id=self.deployment_id, ledger_id=self.ledger_id,
        )
        # Obtain time only from independently supplied policy, after receipt
        # authentication; never trust a server Date header or a local fallback.
        try:
            interval = self.observe_utc_interval()
        except Exception:  # noqa: BLE001 -- no fallback on observer failure
            raise HttpsHeadError("clock_observation_unavailable") from None
        if type(interval) is not tuple or len(interval) != 2:
            raise HttpsHeadError("clock_observation_invalid")
        _require_current(
            payload, earliest_utc=interval[0], latest_utc=interval[1],
            max_snapshot_age_seconds=self.max_snapshot_age_seconds,
            max_clock_uncertainty_seconds=self.max_clock_uncertainty_seconds,
        )
        # Transport uses one absolute budget; this additional elapsed check
        # includes receipt and clock verification. DNS and trusted callbacks
        # can block; late results are refused, not forcibly cancelled.
        elapsed = time.monotonic() - started
        if not 0 <= elapsed <= self.timeout_seconds:
            raise HttpsHeadError("head_observation_elapsed_exceeded")
        return HeadObservation(
            receipt, self.expected_head_sha256, self.expected_sequence,
            interval[0], interval[1],
        )
