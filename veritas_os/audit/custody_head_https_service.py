"""Bounded loopback HTTPS rehearsal for the separately retained custody store.

No production listener, signing key, pin advancement, or write route.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from pathlib import Path
import socket
import ssl
from time import monotonic, monotonic_ns

from veritas_os.audit.authenticated_epoch_observation import (
    EpochStatusSource,
    observe_authenticated_epoch,
)
from veritas_os.audit.custody_tls_access import CustodyClientAccess
from veritas_os.audit.custody_transport_deadline import (
    ConnectionDeadline,
    RequestHeadError,
    read_request_head,
)
from veritas_os.audit.durable_head_history import CustodyScope, HistoryPin, read_pinned_head
from veritas_os.audit.operational_epoch_observation import OperationalEpochContext
from veritas_os.audit.trust_epoch_pins import verify_current_trust_epoch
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
                 context: ssl.SSLContext, timeout: float,
                 client_access: CustodyClientAccess | None = None,
                 *, operation_timeout: float) -> None:
        self._tls = context
        self._timeout = timeout
        self._operation_timeout = operation_timeout
        self._client_access = client_access
        self.connection_deadline: ConnectionDeadline | None = None
        super().__init__(("127.0.0.1", port), handler)

    def get_request(self) -> tuple[socket.socket, tuple[str, int]]:
        raw, address = super().get_request()
        connection = None
        deadline = ConnectionDeadline(monotonic(), self._timeout, self._operation_timeout)
        self.connection_deadline = deadline
        try:
            deadline.arm(raw)
            connection = self._tls.wrap_socket(raw, server_side=True)
            deadline.remaining()
            if self._client_access is not None:
                self._client_access.require_peer(connection)
            deadline.remaining()
            return connection, address
        except (OSError, ValueError):
            if connection is not None:
                connection.close()
            raw.close()
            # BaseServer handles OSError from get_request as a refused connection.
            raise OSError("custody_tls_connection_refused") from None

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
    epoch_context: OperationalEpochContext | None = None,
    status_source: EpochStatusSource | None = None,
    trusted_witness_key: bytes | None = None,
    client_access: CustodyClientAccess | None = None,
    transport_timeout_ms: int = 10_000,
) -> Iterator[HTTPServer]:
    """Open a serial TLS server on IPv4 loopback with a fixed external pin.

    Caller owns serving and shutdown; the context closes the listening
    socket. Use only in a controlled, short-lived rehearsal. TLS private
    key is supplied by the operator, never generated or stored here.
    The optional authenticated-status configuration is all-or-nothing.
    Each eligible request must freshly satisfy it; no legacy fallback.
    Client access requires the authenticated-status configuration and
    checks the TLS peer before any HTTP request or observation budget.
    An absolute accepted-connection deadline covers TLS and HTTP I/O.
    The original max_request_elapsed_ms socket operation cap still applies;
    the stricter remaining budget is used for each operation.
    Trusted blocking callbacks are not forcibly cancelled.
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
        or not _number(transport_timeout_ms, 100, 30_000)
        or not _number(max_observations, 1, 16)
        or not _number(port, 0, 65535)
    ):
        raise CustodyServiceError("custody_service_configuration_invalid")

    if any(item is not None for item in (epoch_context, status_source, trusted_witness_key)):
        if (
            type(epoch_context) is not OperationalEpochContext
            or type(status_source) is not EpochStatusSource
            or type(trusted_witness_key) is not bytes or len(trusted_witness_key) != 32
            or epoch_context.anchor.deployment_id != scope.deployment_id
            or epoch_context.anchor.ledger_id != scope.ledger_id
            or len({scope.public_key, trusted_witness_key, clock_policy.public_key,
                    epoch_context.anchor.root_public_key, status_source.policy.public_key}) != 5
            or len({history_path, cert_path, tls_key_path,
                    epoch_context.source_path, epoch_context.retained_path}) != 5
        ):
            raise CustodyServiceError("custody_status_configuration_invalid")

    if client_access is not None and (
        type(client_access) is not CustodyClientAccess or status_source is None
    ):
        raise CustodyServiceError("custody_client_access_configuration_invalid")

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=cert_path, keyfile=tls_key_path)
    if client_access is not None:
        client_access.configure(context)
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
        records = None
        if status_source is not None:
            assert epoch_context is not None
            records, _ = observe_authenticated_epoch(epoch_context, status_source)
        elapsed = monotonic_ns() - started
        if not 0 <= elapsed <= max_request_elapsed_ms * 1_000_000:
            raise CustodyServiceError("custody_service_elapsed_exceeded")
        upper = latest + (elapsed + 999_999_999) // 1_000_000_000
        _require_current(
            payload, earliest_utc=earliest,
            latest_utc=upper,
            max_snapshot_age_seconds=max_snapshot_age_seconds,
            max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
        )
        if status_source is not None:
            assert epoch_context is not None and trusted_witness_key is not None
            assert records is not None
            verify_current_trust_epoch(
                records, anchor=epoch_context.anchor, custody_scope=scope,
                expected_history_pin=expected_head, witness_public_key=trusted_witness_key,
                clock_policy=clock_policy, earliest_utc=earliest, latest_utc=upper,
                max_epoch_age_seconds=epoch_context.max_epoch_age_seconds,
                max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
            )
            if not 0 <= monotonic_ns() - started <= max_request_elapsed_ms * 1_000_000:
                raise CustodyServiceError("custody_service_elapsed_exceeded")
        return receipt

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, _format: str, *args: object) -> None:
            pass

        def _deadline(self) -> ConnectionDeadline:
            assert isinstance(self.server, _LoopbackTLS)
            deadline = self.server.connection_deadline
            assert deadline is not None
            return deadline

        def handle_one_request(self) -> None:
            # Do not use buffered socket readline: intermittent progress
            # could otherwise renew its per-operation socket timeout.
            self.requestline = ""
            self.request_version = "HTTP/1.0"
            self.command = None
            deadline = self._deadline()
            try:
                head = read_request_head(self.connection, deadline)
                if head is None:
                    return
                self.raw_requestline, headers = head
                original = self.rfile
                try:
                    self.rfile = BytesIO(headers)
                    if not self.parse_request():
                        return
                finally:
                    self.rfile = original
                deadline.remaining()
                method = getattr(self, "do_" + self.command, None)
                if method is None:
                    self.send_error(501)
                    return
                method()
            except RequestHeadError as exc:
                try:
                    self.send_error(exc.status)
                except OSError:
                    pass
            except OSError:
                # Includes deadline expiry, EOF and TLS transport errors.
                pass
            finally:
                self.close_connection = True

        def _respond(self, status: int, body: bytes) -> None:
            self.close_connection = True
            deadline = self._deadline()
            deadline.arm(self.connection)
            self.send_response_only(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                deadline.arm(self.connection)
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
            self._deadline().remaining()
            try:
                receipt = acquire()
            except Exception:  # noqa: BLE001 -- fail closed without revealing internals
                self._respond(503, b'{"error":"head_unavailable"}')
                return
            self._respond(200, receipt)

    server = _LoopbackTLS(
        port, Handler, context, transport_timeout_ms / 1000, client_access,
        operation_timeout=max_request_elapsed_ms / 1000,
    )
    try:
        yield server
    finally:
        server.server_close()
