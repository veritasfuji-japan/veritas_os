"""Actual TLS slow-response refusal and bounded HTTPS response parsing."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import socket
import ssl
from threading import Event, Thread
import time

import pytest

from veritas_os.audit import custody_transport_deadline as transport
from veritas_os.audit import https_pinned_head_observer as https
from veritas_os.tests.test_https_pinned_head_observer import case, tls_material


def _head(receipt):
    return (
        b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
        + str(len(receipt)).encode() + b"\r\n"
    )


@contextmanager
def _raw_service(material, pieces, *, pause=0.0):
    ca, cert, key = material
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    stopped = Event()
    requests = []
    errors = []
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(3)

        def serve():
            try:
                raw, _ = listener.accept()
                with raw:
                    raw.settimeout(3)
                    with context.wrap_socket(raw, server_side=True) as conn:
                        received = bytearray()
                        while b"\r\n\r\n" not in received and len(received) < 8192:
                            part = conn.recv(4096)
                            if not part:
                                return
                            received.extend(part)
                        requests.append(bytes(received))
                        for index, piece in enumerate(pieces):
                            if index and stopped.wait(pause):
                                return
                            conn.sendall(piece)
            except (OSError, ValueError) as exc:
                # A client refusing a late or invalid response may close
                # before the fixture finishes writing it.
                errors.append(type(exc).__name__)

        worker = Thread(target=serve, daemon=True)
        worker.start()
        try:
            yield listener.getsockname()[1], ca, requests
        finally:
            stopped.set()
            worker.join(timeout=4)
            assert not worker.is_alive()


@pytest.mark.parametrize("phase", ["headers", "body"])
def test_slow_response_cannot_renew_absolute_budget(case, tls_material, phase):
    config, receipt, *_ = case
    if phase == "headers":
        pieces = [_head(receipt) + b"X-Slow: "] + [b"x"] * 40 + [b"\r\n\r\n" + receipt]
    else:
        pieces = [_head(receipt) + b"\r\n"] + [receipt[i:i+1] for i in range(40)] + [receipt[40:]]
    calls = []
    with _raw_service(tls_material, pieces, pause=0.08) as (port, ca, requests):
        observer = replace(config, port=port, ca_pem=ca, timeout_seconds=0.7,
                           observe_utc_interval=lambda: calls.append(1) or (120, 125))
        started = time.monotonic()
        with pytest.raises(https.HttpsHeadError, match="head_transport_unavailable"):
            observer()
        assert time.monotonic() - started < 2.5
        assert len(requests) == 1
        assert not calls


@pytest.mark.parametrize("scenario,reason", [
    ("oversized_head", "head_response_headers_too_large"),
    ("too_many_headers", "head_response_headers_too_large"),
    ("long_line", "head_response_header_invalid"),
    ("folded", "head_response_header_invalid"),
    ("space_before_colon", "head_response_header_invalid"),
    ("control", "head_response_header_invalid"),
    ("duplicate_type", "head_content_type"),
    ("missing_length", "head_size_invalid"),
    ("informational", "head_http_not_ok"),
    ("invalid_status", "head_response_status_invalid"),
])
def test_strict_response_head_refusal(case, tls_material, scenario, reason):
    config, receipt, *_ = case
    extra = {
        "oversized_head": b"X: " + b"x" * 8300 + b"\r\n",
        "too_many_headers": b"X: v\r\n" * 31,
        "long_line": b"X: " + b"x" * 2100 + b"\r\n",
        "folded": b" X: v\r\n",
        "space_before_colon": b"X : v\r\n",
        "control": b"X: a\x00b\r\n",
        "duplicate_type": b"Content-Type: application/json\r\n",
    }
    if scenario == "missing_length":
        raw = b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n" + receipt
    elif scenario == "informational":
        raw = b"HTTP/1.1 100 Continue\r\n\r\n" + _head(receipt) + b"\r\n" + receipt
    elif scenario == "invalid_status":
        raw = _head(receipt).replace(b"HTTP/1.0", b"HTTP/9.0") + b"\r\n" + receipt
    else:
        raw = _head(receipt) + extra[scenario] + b"\r\n" + receipt
    calls = []
    with _raw_service(tls_material, [raw]) as (port, ca, requests):
        observer = replace(config, port=port, ca_pem=ca,
                           observe_utc_interval=lambda: calls.append(1) or (120, 125))
        with pytest.raises(https.HttpsHeadError, match=reason):
            observer()
        assert len(requests) == 1
        assert not calls


def test_fragmented_valid_response_still_verifies(case, tls_material):
    config, receipt, *_ = case
    raw = _head(receipt) + b"\r\n" + receipt
    pieces = [raw[:17], raw[17:51], raw[51:121], raw[121:]]
    with _raw_service(tls_material, pieces, pause=0.01) as (port, ca, requests):
        observed = replace(config, port=port, ca_pem=ca)()
        assert observed.receipt == receipt
        assert len(requests) == 1


def test_buffered_surplus_rejected(case):
    _, receipt, *_ = case

    class Buffered:
        def settimeout(self, _value):
            pass

        def recv(self, size):
            raw = _head(receipt) + b"\r\n" + receipt + b"unexpected"
            assert len(raw) <= size
            return raw

    with pytest.raises(https.HttpsHeadError, match="head_body_surplus"):
        https._read_response(Buffered(), transport.ConnectionDeadline(time.monotonic(), 1))


def test_dns_return_after_deadline_never_connects(monkeypatch):
    now = 10.0
    monkeypatch.setattr(transport, "monotonic", lambda: now)

    def late(*_args, **_kwargs):
        nonlocal now
        now = 11.0
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]

    def forbidden(*_args, **_kwargs):
        pytest.fail("late DNS result reached TCP connect")

    monkeypatch.setattr(https.socket, "getaddrinfo", late)
    monkeypatch.setattr(https.socket, "socket", forbidden)
    with pytest.raises(TimeoutError, match="deadline_exceeded"):
        https._connect_tcp("localhost", 443, transport.ConnectionDeadline(10.0, 1.0))


def test_tcp_addresses_share_deadline(monkeypatch):
    now = 10.0
    timeouts = []
    closed = []
    monkeypatch.setattr(transport, "monotonic", lambda: now)
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))] * 3

    class FailingSocket:
        def settimeout(self, timeout):
            timeouts.append(timeout)

        def connect(self, _address):
            nonlocal now
            now += 0.5
            raise OSError("fixture unreachable")

        def close(self):
            closed.append(True)

    monkeypatch.setattr(https.socket, "getaddrinfo", lambda *_a, **_kw: addresses)
    monkeypatch.setattr(https.socket, "socket", lambda *_a: FailingSocket())
    with pytest.raises(TimeoutError, match="deadline_exceeded"):
        https._connect_tcp("localhost", 443, transport.ConnectionDeadline(10.0, 1.0))
    assert timeouts == [1.0, 0.5]
    assert len(closed) == 2
