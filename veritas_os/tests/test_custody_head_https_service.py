"""Real custody store, HTTPS service and relying-party composition."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import http.client
import ssl
from threading import Thread

import pytest

from veritas_os.audit import custody_head_https_service as service
from veritas_os.audit import durable_head_history as history
from veritas_os.audit import operational_snapshot_verification as op
from veritas_os.audit.https_pinned_head_observer import HEAD_PATH
from veritas_os.tests.test_https_pinned_head_observer import case as https_case, tls_material
from veritas_os.tests.test_operational_snapshot_verification import profile
from veritas_os.tests.test_signed_clock_observation import sample


@pytest.fixture
def settings(profile, tls_material):
    args, receipt, old, backup, calls, signed = profile
    ca, cert, key = tls_material
    server_calls = []

    def request(c, n):
        server_calls.append((c, n))
        return signed(c, n)

    config = {
        "history_path": args["history_path"], "scope": args["custody_scope"],
        "expected_head": args["expected_pin"], "clock_policy": args["clock_policy"],
        "request_clock_sample": request, "cert_path": cert, "tls_key_path": key,
        "max_snapshot_age_seconds": 60, "max_clock_uncertainty_seconds": 5,
    }
    return config, ca, server_calls


@contextmanager
def _running(config):
    with service.open_loopback_custody_service(**config) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            assert server.server_address[0] == "127.0.0.1"
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()


def _request(port, ca, method="GET", path=HEAD_PATH, headers=None):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=ca)
    conn = http.client.HTTPSConnection("localhost", port, context=context, timeout=5)
    try:
        conn.request(method, path, headers=headers or {})
        with conn.getresponse() as response:
            return response.status, response.read(), response.getheader("Cache-Control")
    finally:
        conn.close()


def test_actual_service_composes_with_operational_profile(profile, settings):
    args, receipt, _, _, calls, _ = profile
    config, ca, server_calls = settings
    files = [args[k] for k in ("history_path", "snapshot_path", "witness_json_path")]
    before = [p.read_bytes() for p in files]
    with _running(config) as port:
        report = op.verify_operational_snapshot(**(args | {"port": port, "ca_pem": ca}))
    assert report["bounded_snapshot_checks_ok"]
    assert report["signed_history_and_https_matched_twice"]
    assert not report["execution_authority"]
    assert len(server_calls) == len(calls) == 2
    assert len(set(server_calls)) == 2
    assert [p.read_bytes() for p in files] == before


def test_exact_bytes_no_cache_and_budget(profile, settings):
    _, receipt, _, _, _, _ = profile
    config, ca, calls = settings
    with _running(config) as port:
        for _ in range(2):
            assert _request(port, ca) == (200, receipt, "no-store")
        assert _request(port, ca) == (503, b'{"error":"head_unavailable"}', "no-store")
    assert len(calls) == 2


@pytest.mark.parametrize("method,path,headers,status", [
    ("GET", "/health", {}, 404),
    ("GET", HEAD_PATH + "?sequence=1", {}, 404),
    ("POST", HEAD_PATH, {}, 501),
    ("DELETE", HEAD_PATH, {}, 501),
    ("GET", HEAD_PATH, {"Content-Length": "1"}, 400),
    ("GET", HEAD_PATH, {"Transfer-Encoding": "chunked"}, 400),
    ("GET", HEAD_PATH, {"Expect": "100-continue"}, 400),
])
def test_unapproved_requests_do_not_consume_observation(settings, method, path, headers, status):
    config, ca, calls = settings
    with _running(config) as port:
        actual, body, cache = _request(port, ca, method, path, headers)
        assert actual == status and body == b'{"error":"request_rejected"}'
        assert cache == "no-store"
        assert _request(port, ca)[0] == 200
    assert len(calls) == 1


@pytest.mark.parametrize("scenario", ["restore", "missing", "transition", "expiry", "clock_unavailable"])
def test_store_or_clock_failure_refuses_without_cached_head(profile, settings, scenario):
    args, receipt, _, backup, _, signed = profile
    config, ca, calls = settings
    with _running(config) as port:
        assert _request(port, ca)[0] == 200
        if scenario == "restore":
            args["history_path"].write_bytes(backup)
        elif scenario == "missing":
            args["history_path"].unlink()
        elif scenario == "transition":
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(args["history_path"])) as db:
                db.execute("DROP TRIGGER history_no_update")
                db.execute("UPDATE history SET transition=? WHERE sequence=2", (b"{}",))
                db.commit()
        else:
            # The callback was captured at service creation; these scenarios
            # are exercised by a fresh service with a failing clock.
            pass
        if scenario not in ("expiry", "clock_unavailable"):
            assert _request(port, ca) == (503, b'{"error":"head_unavailable"}', "no-store")
            assert len(calls) == 2
    if scenario in ("expiry", "clock_unavailable"):
        def refused(c, n):
            if scenario == "clock_unavailable":
                raise OSError("fixture unavailable")
            return signed(c, n, updates={"utc_time": "1970-01-01T00:03:20.100Z"})

        with _running(config | {"request_clock_sample": refused}) as port:
            assert _request(port, ca) == (503, b'{"error":"head_unavailable"}', "no-store")


@pytest.mark.parametrize("scenario", ["genesis", "same_key", "budget", "port", "relative"])
def test_invalid_configuration_before_bind(settings, scenario):
    config, _, calls = settings
    if scenario == "genesis":
        config["expected_head"] = history.GENESIS
    elif scenario == "same_key":
        config["clock_policy"] = replace(config["clock_policy"], public_key=config["scope"].public_key)
    elif scenario == "budget":
        config["max_observations"] = 17
    elif scenario == "port":
        config["port"] = True
    else:
        config["history_path"] = config["history_path"].name
    with pytest.raises(service.CustodyServiceError, match="custody_service_configuration_invalid"):
        with service.open_loopback_custody_service(**config):
            pytest.fail("unexpected listener")
    assert calls == []


def test_failed_attempt_exhausts_budget(profile, settings):
    _, _, _, _, _, signed = profile
    config, ca, _ = settings
    calls = []

    def request(c, n):
        calls.append(c)
        if len(calls) == 1:
            raise OSError("unavailable")
        return signed(c, n)

    with _running(config | {"max_observations": 1, "request_clock_sample": request}) as port:
        for _ in range(2):
            assert _request(port, ca)[0] == 503
    assert len(calls) == 1


def test_service_elapsed_refusal(settings, monkeypatch):
    config, ca, calls = settings
    ticks = iter((0, 6_000_000_000))
    monkeypatch.setattr(service, "monotonic_ns", lambda: next(ticks))
    with _running(config) as port:
        assert _request(port, ca) == (503, b'{"error":"head_unavailable"}', "no-store")
    assert len(calls) == 1
