"""Bounded HTTP quota isolation tests. No real decision or external effect."""
from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from starlette.requests import Request

from veritas_os.api import auth, middleware, rate_limiting as rl, server

KEY = "rate-partition-fixture-key"


@pytest.fixture
def partition_client(monkeypatch):
    monkeypatch.setenv("VERITAS_ENV", "test")
    monkeypatch.setenv("VERITAS_POSTURE", "dev")
    monkeypatch.setenv("VERITAS_API_KEY", KEY)
    monkeypatch.setenv("VERITAS_API_KEYS", json.dumps([
        {"key": KEY, "role": "admin"},
        {"key": "partition-auditor", "role": "auditor"},
        {"key": "partition-other", "role": "admin"},
    ]))
    monkeypatch.delenv("VERITAS_GOVERNANCE_TENANT_ID", raising=False)
    monkeypatch.setenv("VERITAS_AUTH_STORE_FAILURE_MODE", "closed")
    monkeypatch.setattr(server, "_shutting_down", False)
    monkeypatch.setattr(server.app.state, "security_startup_complete", True, raising=False)
    monkeypatch.setattr(server.app.state, "security_startup_pid", os.getpid(), raising=False)
    store = auth.InMemoryAuthSecurityStore()
    monkeypatch.setattr(auth, "_AUTH_SECURITY_STORE", store)
    monkeypatch.setattr(server, "_AUTH_SECURITY_STORE", store)
    monkeypatch.setattr(auth, "_auth_fail_bucket", {})
    monkeypatch.setattr(rl, "_rate_bucket", {})
    monkeypatch.setattr(middleware, "_AUTH_STORE_MODE", "memory")
    monkeypatch.setattr(auth, "_append_rbac_denial_audit_event_best_effort", lambda **_: None)
    monkeypatch.setattr(server, "get_trust_log_page", lambda **_: {"items": []})
    # Body validation rejects this decide request before the business handler.
    # Keep a tripwire in case that premise changes.
    def unexpected_pipeline():
        pytest.fail("decision handler unexpectedly reached")
    monkeypatch.setattr(server, "get_decision_pipeline", unexpected_pipeline)
    # HTTP-only client (startup is covered by separate tests).
    client = TestClient(server.app)
    try:
        yield client
    finally:
        client.close()


def headers(key=KEY, **extra):
    return {"X-API-Key": key, **extra}


def read(client, key=KEY, **extra):
    return client.get("/v1/trust/logs", headers=headers(key, **extra))


def decide_validation(client, key=KEY, **extra):
    return client.post("/v1/decide", headers=headers(key, **extra), json={"min_evidence": -1})


def _effective_http_inventory():
    # FastAPI 0.137+ keeps router inclusions in a tree. The original
    # APIRoute has only its own dependencies, not those of the inclusion.
    return [
        (method, context.path, tuple(dep.call for dep in context.dependant.dependencies))
        for context in iter_route_contexts(server.app.routes)
        if isinstance(context.route, APIRoute)
        for method in (context.methods or set())
    ]


def _assert_partition_inventory(rows):
    expected = rl._READ_ROUTES | rl._GOVERNANCE_ROUTES
    assert not (rl._READ_ROUTES & rl._GOVERNANCE_ROUTES)
    assert len(expected) == 20
    metered = []
    for method, path, dependencies in rows:
        key = (method, path)
        assert rl.enforce_rate_limit not in dependencies, f"legacy quota dependency: {key}"
        if rl.enforce_partition_rate_limit in dependencies:
            metered.append(key)
            assert dependencies.count(rl.enforce_partition_rate_limit) == 1
            assert dependencies.count(auth.require_api_key) == 1
            assert dependencies.index(auth.require_api_key) < dependencies.index(rl.enforce_partition_rate_limit)
        if path.startswith("/v1/system/") or path in ("/health", "/readyz", "/livez"):
            assert rl.enforce_partition_rate_limit not in dependencies
    assert Counter(metered) == Counter(expected)
    # Also detect an unmetered duplicate that could shadow a metered route.
    all_keys = Counter((method, path) for method, path, _ in rows)
    assert all(all_keys[key] == 1 for key in expected)
    assert rl._RATE_READ_LIMIT + rl._RATE_GOVERNANCE_LIMIT == rl._RATE_LIMIT == 60


def test_actual_metered_route_inventory_is_complete_and_disjoint():
    _assert_partition_inventory(_effective_http_inventory())


def test_inventory_detector_refuses_route_and_dependency_drift():
    rows = _effective_http_inventory()
    _assert_partition_inventory(rows)
    index = next(i for i, row in enumerate(rows) if row[:2] == ("POST", "/v1/decide"))
    method, path, deps = rows[index]
    limiter = rl.enforce_partition_rate_limit
    authn = auth.require_api_key
    variants = [
        rows[:index] + rows[index + 1:],
        rows + [rows[index]],
        rows + [(method, path, (authn,))],
        rows[:index] + [(method, path, tuple(d for d in deps if d is not limiter))] + rows[index + 1:],
        rows[:index] + [(method, path, (limiter, authn))] + rows[index + 1:],
        rows[:index] + [(method, path, (authn, limiter, limiter))] + rows[index + 1:],
        rows + [("POST", "/v1/unknown", (authn, limiter))],
        rows + [("POST", "/v1/system/halt", (authn, limiter))],
        rows + [("POST", "/v1/unknown", (authn, rl.enforce_rate_limit))],
    ]
    for variant in variants:
        with pytest.raises(AssertionError):
            _assert_partition_inventory(variant)


def test_partition_key_derivation_is_expensive_stable_and_domain_separated():
    # Independent expected computation, not derived from production constants.
    key = "synthetic-kdf-test-key"
    digest = hashlib.pbkdf2_hmac(
        "sha256", key.encode(), b"veritas:http-rate-partition:v2", 600_000, dklen=32,
    ).hex()
    assert rl.partition_rate_key(key, "read") == "http-partition-v2:read:" + digest
    assert rl.partition_rate_key(" " + key + " ", "governance") == "http-partition-v2:governance:" + digest
    assert rl.partition_rate_key("different-key", "read") != rl.partition_rate_key(key, "read")
    assert digest != hashlib.sha256(key.encode()).hexdigest()
    assert key not in rl.partition_rate_key(key, "read")
    with pytest.raises(ValueError):
        rl.partition_rate_key(key, "unknown")


def test_partition_kdf_cache_is_bounded_and_reuses_normalized_key(monkeypatch):
    calls = []
    def fake_kdf(algorithm, password, salt, iterations, *, dklen):
        calls.append(password)
        assert algorithm == "sha256" and iterations == 600_000 and dklen == 32
        return b"x" * dklen
    rl._partition_key_digest.cache_clear()
    try:
        monkeypatch.setattr(rl.hashlib, "pbkdf2_hmac", fake_kdf)
        rl.partition_rate_key("cached-key", "read")
        rl.partition_rate_key(" cached-key ", "governance")
        assert calls == [b"cached-key"]
        for i in range(129):
            rl.partition_rate_key(f"synthetic-{i}", "read")
        info = rl._partition_key_digest.cache_info()
        assert info.maxsize == 128 and info.currsize == 128
        assert len(calls) == 130
        rl.partition_rate_key("cached-key", "read")
        assert len(calls) == 131
    finally:
        rl._partition_key_digest.cache_clear()


def test_http_read_exhaustion_does_not_consume_governance(partition_client):
    client = partition_client
    for _ in range(rl._RATE_READ_LIMIT):
        response = read(client)
        assert response.status_code == 200
    assert response.headers["X-RateLimit-Remaining"] == "0"
    denied = read(client, **{"X-RateLimit-Partition": "governance"})
    assert denied.status_code == 429
    assert denied.headers["X-RateLimit-Partition"] == "read"
    response = decide_validation(client, **{"X-RateLimit-Partition": "read"})
    assert response.status_code == 422
    assert response.headers["X-RateLimit-Partition"] == "governance"
    assert response.headers["X-RateLimit-Remaining"] == str(rl._RATE_GOVERNANCE_LIMIT - 1)
    assert read(client, "partition-other").status_code == 200


def test_http_governance_exhaustion_does_not_consume_read(partition_client):
    client = partition_client
    for _ in range(rl._RATE_GOVERNANCE_LIMIT):
        assert decide_validation(client).status_code == 422
    assert decide_validation(client).status_code == 429
    response = read(client)
    assert response.status_code == 200
    assert response.headers["X-RateLimit-Remaining"] == str(rl._RATE_READ_LIMIT - 1)


def test_authentication_and_role_checks_are_not_bypassed(partition_client):
    client = partition_client
    assert client.get("/v1/trust/logs").status_code == 401
    assert read(client, "wrong-key").status_code == 401
    assert not rl._rate_bucket
    response = decide_validation(client, "partition-auditor", **{"X-Role": "admin"})
    assert response.status_code == 403
    assert rl.partition_rate_key(KEY, "governance") not in rl._rate_bucket
    assert "X-RateLimit-Limit" not in client.get("/livez", headers=headers()).headers


def test_unknown_route_fails_closed_without_consuming_any_partition(partition_client):
    request = Request({
        "type": "http", "method": "POST", "path": "/v1/unknown",
        "headers": [(b"x-api-key", KEY.encode())],
        "route": SimpleNamespace(path="/v1/unknown"),
    })
    with pytest.raises(HTTPException) as exc:
        rl.enforce_partition_rate_limit(request)
    assert exc.value.status_code == 503
    assert not rl._rate_bucket


def test_memory_capacity_pressure_preserves_live_buckets_and_reserve(partition_client, monkeypatch):
    monkeypatch.setattr(rl, "_RATE_BUCKET_MAX", 4)
    store = auth.InMemoryAuthSecurityStore()
    def charge(key, part):
        return store.increment_rate_limit(rl.partition_rate_key(key, part), rl.partition_rate_limit(part), rl._RATE_WINDOW)
    for key in ("reader-1", "reader-2"):
        assert not charge(key, "read")
    original = dict(rl._rate_bucket)
    for i in range(10):
        assert charge(f"overflow-{i}", "read")
    assert rl._rate_bucket == original
    assert not charge("reader-1", "governance")
    assert not charge("reader-2", "governance")
    assert charge("overflow", "governance")
    assert len(rl._rate_bucket) == 4
    assert not charge("reader-1", "read")


def test_memory_partition_limits_are_atomic_and_window_reset_is_independent(partition_client, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(rl.time, "time", lambda: clock[0])
    store = auth.InMemoryAuthSecurityStore()
    def charge(part):
        return store.increment_rate_limit(rl.partition_rate_key(KEY, part), rl.partition_rate_limit(part), rl._RATE_WINDOW)
    with ThreadPoolExecutor(max_workers=8) as executor:
        assert sum(not denied for denied in executor.map(lambda _: charge("read"), range(32))) == rl._RATE_READ_LIMIT
    clock[0] += 10
    assert not charge("governance")
    clock[0] += 51
    assert not charge("read")
    assert rl._rate_bucket[rl.partition_rate_key(KEY, "governance")] == (1, 1010.0)
    assert rl._rate_bucket[rl.partition_rate_key(KEY, "read")] == (1, 1061.0)


def test_partition_store_outage_fails_closed_for_both_classes(partition_client, monkeypatch):
    class BrokenStore(auth.InMemoryAuthSecurityStore):
        def increment_rate_limit(self, **kwargs):
            raise ConnectionError("synthetic quota store outage")
    broken = BrokenStore()
    monkeypatch.setattr(server, "_AUTH_SECURITY_STORE", broken)
    monkeypatch.setattr(auth, "_AUTH_SECURITY_STORE", broken)
    assert read(partition_client).status_code == 429
    assert decide_validation(partition_client).status_code == 429
    assert not rl._rate_bucket
