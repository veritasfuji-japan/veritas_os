"""Bounded HTTP quota isolation tests. No real decision or external effect."""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute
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


def test_actual_metered_route_inventory_is_complete_and_disjoint():
    actual = {
        (method, route.path)
        for route in server.app.routes if isinstance(route, APIRoute)
        and any(dep.call is rl.enforce_partition_rate_limit for dep in route.dependant.dependencies)
        for method in route.methods
    }
    assert not (rl._READ_ROUTES & rl._GOVERNANCE_ROUTES)
    assert actual == rl._READ_ROUTES | rl._GOVERNANCE_ROUTES
    assert len(actual) == 20
    for route in server.app.routes:
        if isinstance(route, APIRoute) and any(
            dep.call is rl.enforce_partition_rate_limit for dep in route.dependant.dependencies
        ):
            dependencies = [dep.call for dep in route.dependant.dependencies]
            assert dependencies.count(rl.enforce_partition_rate_limit) == 1
            assert dependencies.index(auth.require_api_key) < dependencies.index(rl.enforce_partition_rate_limit)
    assert rl._RATE_READ_LIMIT + rl._RATE_GOVERNANCE_LIMIT == rl._RATE_LIMIT == 60
    # Never add a dependency to the emergency halt/resume or public probes.
    for route in server.app.routes:
        if isinstance(route, APIRoute) and (
            route.path.startswith("/v1/system/") or route.path in ("/health", "/readyz", "/livez")
        ):
            assert all(dep.call is not rl.enforce_partition_rate_limit for dep in route.dependant.dependencies)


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
