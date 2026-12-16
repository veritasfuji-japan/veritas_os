"""HTTP evidence for the public health / authenticated diagnostic boundary."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from veritas_os.api import auth, routes_system, server


PUBLIC = ("/health", "/v1/health", "/status", "/v1/status", "/api/status")
DETAILS = ("/v1/health/details", "/v1/status/details")
MARKER = "synthetic-private-diagnostic-marker"


@pytest.fixture
def disclosure_client(monkeypatch):
    """Exercise mounted HTTP routes with real key/RBAC/tenant dependencies."""
    monkeypatch.setenv("VERITAS_ENV", "test")
    monkeypatch.setenv("VERITAS_POSTURE", "dev")
    monkeypatch.setenv("VERITAS_API_KEY", "legacy-health-fixture-key")
    monkeypatch.setenv("VERITAS_GOVERNANCE_TENANT_ID", "tenant-b")
    monkeypatch.setenv("VERITAS_API_KEYS", json.dumps([
        {"key": "health-admin", "role": "admin", "tenant_id": "tenant-b"},
        {"key": "health-auditor", "role": "auditor", "tenant_id": "tenant-b"},
        {"key": "health-operator", "role": "operator", "tenant_id": "tenant-b"},
        {"key": "health-other-tenant", "role": "admin", "tenant_id": "tenant-a"},
        {"key": "health-unbound", "role": "admin"},
    ]))
    monkeypatch.setenv("VERITAS_DEBUG_MODE", "1")
    monkeypatch.setattr(server, "_shutting_down", False)
    monkeypatch.setattr(server.app.state, "security_startup_complete", True, raising=False)
    monkeypatch.setattr(server.app.state, "security_startup_pid", os.getpid(), raising=False)
    store = auth.InMemoryAuthSecurityStore()
    monkeypatch.setattr(auth, "_AUTH_SECURITY_STORE", store)
    monkeypatch.setattr(server, "_AUTH_SECURITY_STORE", store)
    monkeypatch.setattr(auth, "_auth_fail_bucket", {})
    # Only isolate denial audit I/O, not any authorization check.
    monkeypatch.setattr(auth, "_append_rbac_denial_audit_event_best_effort", lambda **_: None)
    monkeypatch.setattr(server, "get_decision_pipeline", lambda: object())
    monkeypatch.setattr(server, "get_memory_store", lambda: SimpleNamespace(
        health_snapshot=lambda: {"status": "ok", "config": {"path": MARKER}},
    ))
    monkeypatch.setattr(server, "_HAS_SANITIZE", True)
    monkeypatch.setattr(server, "_HAS_ATOMIC_IO", True)
    monkeypatch.setattr(routes_system, "_auth_store_health", lambda _: {
        "status": "ok", "details": {"reasons": [MARKER]},
    })
    monkeypatch.setattr(routes_system, "_trust_log_health", lambda _: {
        "status": "ok", "details": {"error": MARKER},
    })
    monkeypatch.setattr(routes_system, "get_backend_info", lambda: {
        "memory": "json", "trustlog": "jsonl",
    })
    snapshot = Mock(return_value={"private": MARKER})
    monkeypatch.setattr(routes_system, "_security_posture_snapshot", snapshot)
    client = TestClient(server.app, raise_server_exceptions=False)
    try:
        yield client, snapshot
    finally:
        client.close()


def test_public_aliases_never_return_diagnostic_fields(disclosure_client):
    client, snapshot = disclosure_client
    for path in PUBLIC:
        for headers in ({}, {"X-API-Key": "health-admin"}, {"X-Role": "admin"}):
            response = client.get(path, headers=headers, params={"details": "true"})
            assert response.status_code == 200
            assert response.json() == {"ok": True, "status": "ok"}
            assert response.headers["cache-control"] == "no-store"
            assert MARKER not in response.text
    snapshot.assert_not_called()


def test_public_degraded_and_unavailable_are_aggregate_only(disclosure_client, monkeypatch):
    client, snapshot = disclosure_client
    monkeypatch.setattr(server, "_HAS_SANITIZE", False)
    for path in PUBLIC:
        response = client.get(path)
        assert response.status_code == 200
        assert response.json() == {"ok": False, "status": "degraded"}
    monkeypatch.setattr(server, "get_decision_pipeline", lambda: None)
    for path in PUBLIC:
        response = client.get(path)
        assert response.status_code == 200
        assert response.json() == {"ok": False, "status": "unavailable"}
    snapshot.assert_not_called()


def test_public_exception_is_generic(disclosure_client, monkeypatch, caplog):
    client, snapshot = disclosure_client

    def fail():
        raise RuntimeError(MARKER)

    monkeypatch.setattr(server, "get_decision_pipeline", fail)
    for path in PUBLIC:
        response = client.get(path)
        assert response.status_code == 500
        assert response.json() == {"ok": False, "error": "health check failed"}
        assert MARKER not in response.text
    assert MARKER not in caplog.text
    snapshot.assert_not_called()


def test_diagnostics_reject_missing_invalid_query_only_and_forged_authority(disclosure_client):
    client, snapshot = disclosure_client
    for path in DETAILS:
        for headers, params, expected in (
            ({}, {}, 401),
            ({"X-API-Key": "invalid-health-key"}, {}, 401),
            ({}, {"api_key": "health-admin"}, 401),
            ({"X-API-Key": "health-operator", "X-Role": "admin"}, {}, 403),
            ({"X-API-Key": "health-other-tenant", "X-Tenant-Id": "tenant-b"}, {}, 403),
            ({"X-API-Key": "health-unbound", "X-Tenant-Id": "tenant-b"}, {}, 403),
            ({"X-API-Key": "legacy-health-fixture-key", "X-Tenant-Id": "tenant-b"}, {}, 403),
        ):
            response = client.get(path, headers=headers, params=params)
            assert response.status_code == expected, response.text
            assert MARKER not in response.text
    snapshot.assert_not_called()


def test_authorized_diagnostics_preserve_existing_details(disclosure_client):
    client, snapshot = disclosure_client
    for key in ("health-admin", "health-auditor"):
        for path in DETAILS:
            response = client.get(path, headers={"X-API-Key": key})
            assert response.status_code == 200, response.text
            data = response.json()
            assert data["checks"]["pipeline"] == "ok"
            assert data["storage_backends"] == {"memory": "json", "trustlog": "jsonl"}
            assert data["security_posture"] == {"private": MARKER}
            assert data["memory_health"]["config"]["path"] == MARKER
            assert response.headers["cache-control"] == "no-store"
    assert snapshot.call_count == 4


def test_strict_startup_refuses_diagnostics_before_handler(disclosure_client, monkeypatch):
    client, snapshot = disclosure_client
    monkeypatch.setenv("VERITAS_ENV", "production")
    monkeypatch.setenv("VERITAS_POSTURE", "prod")
    monkeypatch.setattr(server.app.state, "security_startup_complete", False)
    for path in DETAILS:
        response = client.get(path, headers={"X-API-Key": "health-admin"})
        assert response.status_code == 503
        assert MARKER not in response.text
    assert client.get("/readyz").status_code == 503
    assert client.get("/livez").json() == {"ok": True}
    snapshot.assert_not_called()


def test_readiness_keeps_postgresql_failure_and_recovery_contract(disclosure_client, monkeypatch):
    client, _ = disclosure_client
    monkeypatch.setattr(routes_system, "get_backend_info", lambda: {
        "memory": "postgresql", "trustlog": "jsonl",
    })
    probe = AsyncMock(side_effect=[None, TimeoutError(MARKER), None])
    monkeypatch.setattr(routes_system.db, "probe_postgresql", probe)
    for expected in (200, 503, 200):
        response = client.get("/readyz")
        assert response.status_code == expected
        assert response.json() == {"ok": expected == 200}
        assert MARKER not in response.text
        assert client.get("/livez").json() == {"ok": True}
    assert probe.await_count == 3
