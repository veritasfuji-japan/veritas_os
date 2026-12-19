"""Real loopback TLS deadline and bounded HTTP request counterexamples."""
from __future__ import annotations

import socket
import ssl
import time

import pytest

from veritas_os.audit import custody_head_https_service as service
from veritas_os.audit import custody_transport_deadline as transport
from veritas_os.audit.https_pinned_head_observer import HEAD_PATH
from veritas_os.tests.test_custody_head_https_service import _request, _running, settings
from veritas_os.tests.test_https_pinned_head_observer import case as https_case, tls_material
from veritas_os.tests.test_operational_snapshot_verification import profile
from veritas_os.tests.test_signed_clock_observation import sample


def _tls(port, ca):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cadata=ca)
    return context.wrap_socket(
        socket.create_connection(("127.0.0.1", port), timeout=3),
        server_hostname="localhost",
    )


def _get_head(extra=b""):
    return b"GET " + HEAD_PATH.encode() + b" HTTP/1.1\r\nHost: localhost\r\n" + extra + b"\r\n"


def _read_response(sock):
    result = bytearray()
    while True:
        try:
            block = sock.recv(4096)
        except (ConnectionResetError, ssl.SSLEOFError):
            break
        if not block:
            break
        result.extend(block)
    return bytes(result)


@pytest.mark.parametrize("raw,code", [
    (b"GET /" + b"x" * 2100 + b" HTTP/1.1\r\nHost: localhost\r\n\r\n", 414),
    (_get_head(b"X-Long: " + b"x" * 8200 + b"\r\n"), 431),
    (_get_head(b"X: v\r\n" * 32), 431),
    (_get_head(b" Host: invalid\r\n"), 400),
    (_get_head(b"Content-Length : 0\r\n"), 400),
    (_get_head(b"Host: second\r\n"), 400),
    (b"GET " + HEAD_PATH.encode() + b" HTTP/1.1\r\n\r\n", 400),
    (b"GET /" + HEAD_PATH.encode() + b" HTTP/1.1\r\nHost: localhost\r\n\r\n", 400),
    (b"GET " + HEAD_PATH.encode() + b" HTTP/1.0\r\nX: a\x00b\r\n\r\n", 400),
    (_get_head(b"Content-Length: 0\r\nContent-Length: 0\r\n"), 400),
])
def test_malformed_or_oversized_head_does_not_spend_budget(settings, raw, code):
    config, ca, calls = settings
    with _running(config | {"max_observations": 1}) as port:
        with _tls(port, ca) as conn:
            conn.sendall(raw)
            response = _read_response(conn)
        assert response.startswith(f"HTTP/1.0 {code} ".encode())
        assert b'{"error":"request_rejected"}' in response
        assert not calls
        assert _request(port, ca)[0] == 200
    assert len(calls) == 1


def test_stalled_handshake_releases_serial_service(settings):
    config, ca, calls = settings
    with _running(config | {"transport_timeout_ms": 500}) as port:
        with socket.create_connection(("127.0.0.1", port), timeout=3) as idle:
            started = time.monotonic()
            assert idle.recv(1) == b""
            assert time.monotonic() - started < 2.5
        assert not calls
        assert _request(port, ca)[0] == 200
    assert len(calls) == 1


def test_trickling_headers_cannot_extend_absolute_deadline(settings):
    config, ca, calls = settings
    with _running(config | {"transport_timeout_ms": 700}) as port:
        with _tls(port, ca) as conn:
            started = time.monotonic()
            conn.sendall(b"GET " + HEAD_PATH.encode() + b" HTTP/1.1\r\nHost: localhost\r\nX: ")
            for _ in range(12):
                time.sleep(0.075)
                try:
                    conn.sendall(b"x")
                except OSError:
                    break
            assert not _read_response(conn)
            assert time.monotonic() - started < 2.5
        assert not calls
        assert _request(port, ca)[0] == 200
    assert len(calls) == 1


def test_incomplete_head_eof_does_not_spend_budget(settings):
    config, ca, calls = settings
    with _running(config) as port:
        with _tls(port, ca) as conn:
            conn.sendall(b"GET " + HEAD_PATH.encode() + b" HTTP/1.1\r\n")
        assert _request(port, ca)[0] == 200
    assert len(calls) == 1


@pytest.mark.parametrize("timeout", [True, 99, 30001])
def test_invalid_transport_deadline_refused_before_bind(settings, timeout):
    config, _, calls = settings
    with pytest.raises(service.CustodyServiceError, match="configuration_invalid"):
        with service.open_loopback_custody_service(**(config | {"transport_timeout_ms": timeout})):
            pytest.fail("unexpected listener")
    assert not calls


def test_deadline_progress_does_not_reset_budget(monkeypatch):
    now = 10.0
    monkeypatch.setattr(transport, "monotonic", lambda: now)
    deadline = transport.ConnectionDeadline(now, 1.0)

    class FakeSocket:
        def __init__(self):
            self.timeouts = []

        def settimeout(self, timeout):
            self.timeouts.append(timeout)

        def recv(self, _size):
            nonlocal now
            now += 0.25
            return b"x"

    sock = FakeSocket()
    with pytest.raises(TimeoutError, match="deadline_exceeded"):
        transport.read_request_head(sock, deadline)
    assert sock.timeouts == [1.0, 0.75, 0.5, 0.25]


def test_deadline_monotonic_regression_refused(monkeypatch):
    monkeypatch.setattr(transport, "monotonic", lambda: 9.0)
    with pytest.raises(TimeoutError, match="deadline_exceeded"):
        transport.ConnectionDeadline(10.0, 1.0).remaining()


def test_late_callback_does_not_return_success_receipt(profile, settings):
    _, _, _, _, _, signed = profile
    config, ca, _ = settings
    calls = []

    def request(c, n):
        calls.append(c)
        time.sleep(0.8)
        return signed(c, n)

    with _running(config | {"transport_timeout_ms": 500, "request_clock_sample": request}) as port:
        with _tls(port, ca) as conn:
            conn.sendall(_get_head())
            assert not _read_response(conn)
    assert len(calls) == 1


def test_operation_cap_and_remaining_deadline_both_apply(monkeypatch):
    now = 10.0
    monkeypatch.setattr(transport, "monotonic", lambda: now)
    deadline = transport.ConnectionDeadline(now, 10.0, 5.0)

    class RecordingSocket:
        def __init__(self):
            self.timeouts = []

        def settimeout(self, timeout):
            self.timeouts.append(timeout)

    sock = RecordingSocket()
    deadline.arm(sock)
    now = 14.0
    deadline.arm(sock)
    now = 18.0
    deadline.arm(sock)
    now = 20.0
    with pytest.raises(TimeoutError, match="deadline_exceeded"):
        deadline.arm(sock)
    assert sock.timeouts == [5.0, 5.0, 2.0]


@pytest.mark.parametrize("phase", ["handshake", "request_head"])
def test_original_socket_operation_cap_preserved(settings, phase):
    config, ca, calls = settings
    # A longer connection lifetime must not relax the pre-existing
    # maximum time for an individual socket operation.
    with _running(config | {
        "max_request_elapsed_ms": 500,
        "transport_timeout_ms": 4000,
        "max_observations": 1,
    }) as port:
        connection = (
            socket.create_connection(("127.0.0.1", port), timeout=3)
            if phase == "handshake" else _tls(port, ca)
        )
        with connection as idle:
            started = time.monotonic()
            if phase == "request_head":
                idle.sendall(b"GET " + HEAD_PATH.encode() + b" HTTP/1.1\r\n")
            assert idle.recv(1) == b""
            assert time.monotonic() - started < 2.5
        assert not calls
        assert _request(port, ca)[0] == 200
    assert len(calls) == 1
