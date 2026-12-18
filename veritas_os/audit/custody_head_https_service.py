"""Bounded loopback HTTPS rehearsal for the separately retained custody store.

No production listener, signing key, pin advancement, or write route.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import socket
import ssl
from time import monotonic_ns

from veritas_os.audit.durable_head_history import CustodyScope, HistoryPin, read_pinned_head
from veritas_os.audit.freshness_bound_snapshot import _number, _require_current, _verify_head
from veritas_os.audit.https_pinned_head_observer import HEAD_PATH
from veritas_os.audit.signed_clock_observation import (
    SignedClockPolicy,
    make_clock_interval_observer,
)


class CustodyServiceError(ValueError):
    """The rehearsal service configuration or observation is invalid."""


class _LoopbackTLS(HTTPServer):
    allow_reuse_address = False

    def __init__(self, port: int, handler: type[BaseHTTPRequestHandler],
                 context: ssl.SSLContext, timeout: float) -> None:
        self._tls = context
        self._timeout = timeout
        super().__init__(("127.0.0.1", port), handler)

    def get_request(self) -> tuple[socket.socket, tuple[str, int]]:
        raw, address = super().get_request()
        try:
            raw.settimeout(self._timeout)
            return self._tls.wrap_socket(raw, server_side=True), address
        except (OSError, ValueError):
            raw.close()
            raise

    def handle_error(self, request: socket.socket, client_address: tuple[str, int]) -> None:
        # Never log request data, paths, receipt contents or callback errors.
        pass


@contextmanager
def open_loopback_custody_service(
    *,
    history_path: Path,
    scope: CustodyScope,
    expected_head: HistoryPin,
    clock_policy: SignedClockPolicy,
    request_clock_sample: Callable[[str, str], bytes],
    cert_path: Path,
    tls_key_path: Path,
    max_snapshot_age_seconds: int,
    max_clock_uncertainty_seconds: int,
    max_request_elapsed_ms: int = 5000,
    max_observations: int = 2,
    port: int = 0,
) -> Iterator[HTTPServer]:
    """Open a serial TLS server on IPv4 loopback with a fixed external pin.

    Caller owns serving and shutdown; the context closes the listening
    socket. Use only in a controlled, short-lived rehearsal. TLS private
    key is supplied by the operator, never generated or stored here.
    """
    if (
        not isinstance(history_path, Path) or not history_path.is_absolute()
        or not isinstance(cert_path, Path) or not cert_path.is_absolute()
        or not isinstance(tls_key_path, Path) or not tls_key_path.is_absolute()
        or type(scope) is not CustodyScope
        or type(expected_head) is not HistoryPin or expected_head.sequence == 0
        or type(clock_policy) is not SignedClockPolicy
        or clock_policy.public_key == scope.public_key
        or not callable(request_clock_sample)
        or not _number(max_snapshot_age_seconds, 1)
        or not _number(max_clock_uncertainty_seconds, 1)
        or clock_policy.max_interval_seconds > max_clock_uncertainty_seconds
        or not _number(max_request_elapsed_ms, 100, 10_000)
        or not _number(max_observations, 1, 16)
        or not _number(port, 0, 65535)
    ):
        raise CustodyServiceError("custody_service_configuration_invalid")

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=cert_path, keyfile=tls_key_path)
    attempts = 0
    digest = expected_head.receipt_sha256
    assert digest is not None

    def acquire() -> bytes:
        nonlocal attempts
        if attempts >= max_observations:
            raise CustodyServiceError("custody_service_observation_budget_exhausted")
        # Count failed attempts too; no cache, automatic retry or pin change.
        attempts += 1
        started = monotonic_ns()
        clock = make_clock_interval_observer(
            policy=clock_policy, request_sample=request_clock_sample,
        )
        earliest, latest = clock()
        receipt = read_pinned_head(
            history_path, scope=scope, expected_head=expected_head,
            earliest_utc=earliest, latest_utc=latest,
            max_snapshot_age_seconds=max_snapshot_age_seconds,
            max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
        )
        payload = _verify_head(
            receipt, trusted_public_key=scope.public_key,
            expected_head_sha256=digest, expected_sequence=expected_head.sequence,
            deployment_id=scope.deployment_id, ledger_id=scope.ledger_id,
        )
        elapsed = monotonic_ns() - started
        if not 0 <= elapsed <= max_request_elapsed_ms * 1_000_000:
            raise CustodyServiceError("custody_service_elapsed_exceeded")
        _require_current(
            payload, earliest_utc=earliest,
            latest_utc=latest + (elapsed + 999_999_999) // 1_000_000_000,
            max_snapshot_age_seconds=max_snapshot_age_seconds,
            max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
        )
        return receipt

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, _format: str, *args: object) -> None:
            pass

        def _respond(self, status: int, body: bytes) -> None:
            self.close_connection = True
            self.send_response_only(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def send_error(self, code: int, message: str | None = None,
                       explain: str | None = None) -> None:
            self._respond(code, b'{"error":"request_rejected"}')

        def do_GET(self) -> None:
            if self.path != HEAD_PATH:
                self._respond(404, b'{"error":"request_rejected"}')
                return
            lengths = self.headers.get_all("Content-Length") or []
            if (
                self.headers.get("Transfer-Encoding") is not None
                or self.headers.get("Expect") is not None
                or lengths not in ([], ["0"])
            ):
                self._respond(400, b'{"error":"request_rejected"}')
                return
            try:
                receipt = acquire()
            except Exception:  # noqa: BLE001 -- fail closed without revealing internals
                self._respond(503, b'{"error":"head_unavailable"}')
                return
            self._respond(200, receipt)

    server = _LoopbackTLS(port, Handler, context, max_request_elapsed_ms / 1000)
    try:
        yield server
    finally:
        server.server_close()
