# veritas_os/tests/test_api_backend_improvements.py
"""Tests for backend improvements: response time headers, rate limit headers,
enhanced health endpoint, graceful shutdown, and request ID in errors."""
from __future__ import annotations

import os
import time
from unittest.mock import AsyncMock

_TEST_API_KEY = "test-backend-improvements-key"
os.environ["VERITAS_API_KEY"] = _TEST_API_KEY
_AUTH_HEADERS = {"X-API-Key": _TEST_API_KEY}

import pytest
from fastapi.testclient import TestClient

import veritas_os.api.server as server

client = TestClient(server.app)


@pytest.fixture(autouse=True)
def _reset_server_state(monkeypatch):
    """Reset rate limit buckets and shutdown flag before each test."""
    monkeypatch.setenv("VERITAS_API_KEY", _TEST_API_KEY)
    server._rate_bucket.clear()
    with server._inflight_lock:
        server._shutting_down = False
        server._inflight_count = 0
    yield
    server._rate_bucket.clear()
    with server._inflight_lock:
        server._shutting_down = False
        server._inflight_count = 0


# -------------------------------------------------
# 1. X-Response-Time header
# -------------------------------------------------


class TestResponseTimeHeader:
    def test_response_time_present_on_health(self):
        r = client.get("/health")
        assert r.status_code == 200
        assert "X-Response-Time" in r.headers
        # Should be a valid "NNNms" format
        val = r.headers["X-Response-Time"]
        assert val.endswith("ms")
        ms = float(val.replace("ms", ""))
        assert ms >= 0

    def test_response_time_present_on_authenticated_endpoint(self):
        r = client.get("/v1/status", headers=_AUTH_HEADERS)
        assert r.status_code == 200
        assert "X-Response-Time" in r.headers


# -------------------------------------------------
# 2. X-RateLimit-* headers
# -------------------------------------------------


class TestRateLimitHeaders:
    def test_rate_limit_headers_on_trust_logs(self):
        """Authenticated rate-limited endpoints should return X-RateLimit-* headers."""
        r = client.get("/v1/trust/logs", headers=_AUTH_HEADERS)
        assert r.status_code == 200
        assert "X-RateLimit-Limit" in r.headers
        assert "X-RateLimit-Remaining" in r.headers
        assert "X-RateLimit-Reset" in r.headers

        limit = int(r.headers["X-RateLimit-Limit"])
        remaining = int(r.headers["X-RateLimit-Remaining"])
        reset = int(r.headers["X-RateLimit-Reset"])

        from veritas_os.api.rate_limiting import _RATE_READ_LIMIT

        assert r.headers["X-RateLimit-Partition"] == "read"
        assert limit == _RATE_READ_LIMIT
        assert remaining == _RATE_READ_LIMIT - 1
        assert reset > 0

    def test_rate_limit_remaining_decreases(self):
        """Remaining should decrease with each request."""
        r1 = client.get("/v1/trust/logs", headers=_AUTH_HEADERS)
        r2 = client.get("/v1/trust/logs", headers=_AUTH_HEADERS)
        rem1 = int(r1.headers["X-RateLimit-Remaining"])
        rem2 = int(r2.headers["X-RateLimit-Remaining"])
        assert rem2 == rem1 - 1

    def test_no_rate_limit_headers_on_unauthenticated(self):
        """Unauthenticated endpoints like /health should NOT have rate limit headers."""
        r = client.get("/health")
        assert r.status_code == 200
        assert "X-RateLimit-Limit" not in r.headers


# -------------------------------------------------
# 3. Enhanced health endpoint
# -------------------------------------------------


class TestHealthProbes:
    @pytest.mark.parametrize("dependency", ["get_decision_pipeline", "get_memory_store"])
    def test_unavailable_dependency_refuses_readiness_but_keeps_liveness(
        self, monkeypatch, dependency
    ):
        monkeypatch.setattr(server, dependency, lambda: None)
        ready = client.get("/readyz")
        assert ready.status_code == 503
        assert ready.json() == {"ok": False}
        assert client.get("/livez").json() == {"ok": True}

    def test_degraded_health_can_remain_ready(self, monkeypatch):
        monkeypatch.setattr(server, "_HAS_SANITIZE", False)
        assert client.get("/health").json()["status"] == "degraded"
        ready = client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json() == {"ok": True}

    @pytest.mark.parametrize(
        "backends",
        [
            ("postgresql", "jsonl"),
            ("json", "postgresql"),
            ("postgresql", "postgresql"),
        ],
    )
    def test_postgresql_readiness_tracks_failure_and_recovery(self, monkeypatch, backends):
        from veritas_os.storage import db

        monkeypatch.setenv("VERITAS_MEMORY_BACKEND", backends[0])
        monkeypatch.setenv("VERITAS_TRUSTLOG_BACKEND", backends[1])
        probe = AsyncMock(side_effect=[None, TimeoutError(), None])
        monkeypatch.setattr(db, "probe_postgresql", probe)

        assert client.get("/readyz").status_code == 200
        failure = client.get("/readyz")
        assert failure.status_code == 503
        assert failure.json() == {"ok": False}
        assert client.get("/livez").status_code == 200
        assert client.get("/readyz").status_code == 200
        assert probe.await_count == 3

    def test_file_storage_readiness_does_not_probe_postgresql(self, monkeypatch):
        from veritas_os.storage import db

        monkeypatch.setenv("VERITAS_MEMORY_BACKEND", "json")
        monkeypatch.setenv("VERITAS_TRUSTLOG_BACKEND", "jsonl")
        probe = AsyncMock()
        monkeypatch.setattr(db, "probe_postgresql", probe)

        assert client.get("/readyz").status_code == 200
        probe.assert_not_awaited()

    def test_strict_security_startup_must_complete_before_readiness(self, monkeypatch):
        monkeypatch.setenv("VERITAS_ENV", "production")
        monkeypatch.setattr(server.app.state, "security_startup_complete", False, raising=False)
        assert client.get("/readyz").status_code == 503
        assert client.get("/livez").status_code == 200


class TestEnhancedHealth:
    def test_health_includes_checks(self):
        """Health endpoint should include dependency checks."""
        r = client.get("/v1/health/details", headers=_AUTH_HEADERS)
        assert r.status_code == 200
        data = r.json()
        assert "uptime" in data
        assert "status" in data
        assert data["status"] in ("ok", "degraded", "unavailable")
        assert "checks" in data
        checks = data["checks"]
        assert "pipeline" in checks
        assert "memory" in checks
        assert "auth_store" in checks
        assert "trust_log" in checks
        assert "runtime_features" in data
        assert "auth_store" in data
        assert "trust_log" in data
        assert "sanitize" in data["runtime_features"]
        assert "atomic_io" in data["runtime_features"]
        # Values should be either "ok", "degraded", or "unavailable"
        assert checks["pipeline"] in ("ok", "unavailable")
        assert checks["memory"] in ("ok", "degraded", "unavailable")
        assert checks["auth_store"] in ("ok", "degraded")
        assert checks["trust_log"] in ("ok", "degraded", "unknown")
        assert data["runtime_features"]["sanitize"] in ("ok", "degraded")
        assert data["runtime_features"]["atomic_io"] in ("ok", "degraded")
        assert "alert_policy" in data
        assert data["alert_policy"]["highest_priority"] in ("none", "P0", "P1")
        assert isinstance(data["alert_policy"]["alerts"], list)
        assert "security_posture" in data
        assert "direct_fuji_api_enabled" in data["security_posture"]
        assert "authentication" in data["security_posture"]
        assert "requested_mode" in data["security_posture"]["authentication"]
        assert "effective_mode" in data["security_posture"]["authentication"]
        assert "requested_failure_mode" in data["security_posture"]["authentication"]
        assert "failure_mode" in data["security_posture"]["authentication"]
        assert "encryption" in data["security_posture"]
        assert "algorithm" in data["security_posture"]["encryption"]

    def test_health_exposes_memory_degradation_details(self, monkeypatch):
        """Non-fatal MemoryStore load issues should surface in /health."""

        class FakeMemoryStore:
            def health_snapshot(self):
                return {
                    "status": "degraded",
                    "config": {
                        "configured_dir": "/unsafe/memory",
                        "effective_dir": "/safe/default-memory",
                        "reason": "production_allowlist_rejected",
                    },
                    "last_error": {
                        "stage": "targeted_payload_load",
                        "kind": "episodic",
                        "detail": "JSONDecodeError",
                        "issue_code": "JSONDecodeError",
                        "recorded_at": "2026-03-21T00:00:00Z",
                    },
                    "error_counts": {"targeted_payload_load:episodic": 2},
                }

        monkeypatch.setattr(server, "get_memory_store", lambda: FakeMemoryStore())

        r = client.get("/v1/health/details", headers=_AUTH_HEADERS)
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is False
        assert data["status"] == "degraded"
        assert data["checks"]["memory"] == "degraded"
        assert data["memory_health"]["last_error"]["detail"] == "JSONDecodeError"
        assert data["memory_health"]["last_error"]["issue_code"] == "JSONDecodeError"
        assert (
            data["memory_health"]["config"]["reason"]
            == "production_allowlist_rejected"
        )

    def test_health_ok_reflects_deps(self, monkeypatch):
        """ok field should reflect dependency availability."""
        # Force pipeline unavailable
        monkeypatch.setattr(
            server,
            "_pipeline_state",
            server._LazyState(obj=None, err="forced", attempted=True),
        )
        r = client.get("/v1/health/details", headers=_AUTH_HEADERS)
        data = r.json()
        assert data["checks"]["pipeline"] == "unavailable"

    def test_health_status_is_unavailable_when_pipeline_is_missing(self, monkeypatch):
        """Top-level health status should distinguish unavailable dependencies."""
        monkeypatch.setattr(server, "get_decision_pipeline", lambda: None)

        r = client.get("/v1/health/details", headers=_AUTH_HEADERS)
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is False
        assert data["status"] == "unavailable"
        assert data["checks"]["pipeline"] == "unavailable"

    def test_health_runtime_features_show_sanitize_degradation(self, monkeypatch):
        """Health endpoint should expose runtime security degradation."""
        monkeypatch.setattr(server, "_HAS_SANITIZE", False)
        monkeypatch.setattr(server, "_HAS_ATOMIC_IO", False)

        r = client.get("/v1/health/details", headers=_AUTH_HEADERS)

        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is False
        assert data["status"] == "degraded"
        assert data["runtime_features"]["sanitize"] == "degraded"
        assert data["runtime_features"]["atomic_io"] == "degraded"

    def test_health_includes_machine_readable_alert_policy(self, monkeypatch):
        """Health endpoint should embed runbook-aligned alert priority hints."""
        monkeypatch.setattr(server, "_HAS_SANITIZE", False)

        r = client.get("/v1/health/details", headers=_AUTH_HEADERS)

        assert r.status_code == 200
        data = r.json()
        assert data["alert_policy"]["highest_priority"] == "P0"
        assert data["alert_policy"]["requires_action"] is True
        assert {
            "signal": "runtime_features.sanitize",
            "status": "degraded",
            "priority": "P0",
            "severity": "sev1",
            "action": "stop_release_and_restore_sanitize",
        } in data["alert_policy"]["alerts"]

    def test_health_shows_auth_store_degradation(self, monkeypatch):
        """Health endpoint should expose auth-store security degradation."""
        monkeypatch.setattr(
            server,
            "auth_store_health_snapshot",
            lambda: {
                "status": "degraded",
                "requested_mode": "redis",
                "requested_failure_mode": "closed",
                "effective_mode": "memory",
                "failure_mode": "closed",
                "distributed_safe": False,
                "reasons": ["redis_store_unavailable"],
            },
        )

        r = client.get("/v1/health/details", headers=_AUTH_HEADERS)

        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is False
        assert data["status"] == "degraded"
        assert data["checks"]["auth_store"] == "degraded"
        assert data["auth_store"]["requested_mode"] == "redis"
        assert data["auth_store"]["effective_mode"] == "memory"

    def test_health_shows_ignored_fail_open_request(self, monkeypatch):
        """Health endpoint should expose ignored fail-open requests."""
        monkeypatch.setattr(
            server,
            "auth_store_health_snapshot",
            lambda: {
                "status": "degraded",
                "requested_mode": "memory",
                "requested_failure_mode": "open",
                "effective_mode": "memory",
                "failure_mode": "closed",
                "distributed_safe": False,
                "reasons": ["fail_open_request_ignored"],
            },
        )

        r = client.get("/v1/health/details", headers=_AUTH_HEADERS)

        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "degraded"
        assert data["checks"]["auth_store"] == "degraded"
        assert data["auth_store"]["requested_failure_mode"] == "open"
        assert data["auth_store"]["failure_mode"] == "closed"
        assert data["auth_store"]["reasons"] == ["fail_open_request_ignored"]

    def test_status_exposes_runtime_and_memory_degradation(self, monkeypatch):
        """Status endpoint should surface degraded posture for lightweight polling."""

        class FakeMemoryStore:
            def health_snapshot(self):
                return {
                    "status": "degraded",
                    "last_error": {
                        "stage": "boot_rebuild",
                        "kind": "semantic",
                        "detail": "JSONDecodeError",
                        "issue_code": "JSONDecodeError",
                        "recorded_at": "2026-03-23T00:00:00Z",
                    },
                    "error_counts": {"boot_rebuild:semantic": 1},
                }

        monkeypatch.setattr(server, "get_memory_store", lambda: FakeMemoryStore())
        monkeypatch.setattr(server, "_HAS_SANITIZE", False)

        r = client.get("/v1/status/details", headers=_AUTH_HEADERS)

        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is True
        assert data["status"] == "degraded"
        assert data["checks"]["memory"] == "degraded"
        assert data["runtime_features"]["sanitize"] == "degraded"
        assert data["memory_health"]["last_error"]["issue_code"] == "JSONDecodeError"
        assert data["alert_policy"]["highest_priority"] == "P0"
        assert any(
            alert["signal"] == "checks.memory"
            for alert in data["alert_policy"]["alerts"]
        )

    def test_health_shows_trust_log_degradation(self, monkeypatch):
        """Health endpoint should expose degraded trust-log aggregate state."""

        class FakeTrustLogRuntime:
            def __init__(self):
                self.effective_log_paths = None

            @staticmethod
            def load_logs_json_result(_path):
                class Result:
                    status = "invalid"
                    error = "aggregate log payload is not a list"

                return Result()

        monkeypatch.setattr(server, "_trust_log_runtime", FakeTrustLogRuntime())

        r = client.get("/v1/health/details", headers=_AUTH_HEADERS)

        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is False
        assert data["status"] == "degraded"
        assert data["checks"]["trust_log"] == "degraded"
        assert data["trust_log"]["status"] == "invalid"
        assert "error" in data["trust_log"]


# -------------------------------------------------
# 4. Graceful shutdown
# -------------------------------------------------


    def test_metrics_exposes_auth_store_degradation(self, monkeypatch):
        """Metrics endpoint should expose auth-store posture for audit visibility."""
        monkeypatch.setattr(
            server,
            "auth_store_health_snapshot",
            lambda: {
                "status": "degraded",
                "requested_mode": "redis",
                "requested_failure_mode": "closed",
                "effective_mode": "memory",
                "failure_mode": "closed",
                "distributed_safe": False,
                "reasons": ["redis_store_unavailable"],
            },
        )

        r = client.get("/v1/metrics", headers=_AUTH_HEADERS)

        assert r.status_code == 200
        data = r.json()
        assert data["auth_store_mode"] == "redis"
        assert data["auth_store_effective_mode"] == "memory"
        assert data["auth_store_requested_failure_mode"] == "closed"
        assert data["auth_store_status"] == "degraded"
        assert data["auth_store_failure_mode"] == "closed"
        assert data["auth_store_reasons"] == ["redis_store_unavailable"]

    def test_metrics_exposes_ignored_fail_open_request(self, monkeypatch):
        """Metrics endpoint should expose ignored fail-open requests."""
        monkeypatch.setattr(
            server,
            "auth_store_health_snapshot",
            lambda: {
                "status": "degraded",
                "requested_mode": "memory",
                "requested_failure_mode": "open",
                "effective_mode": "memory",
                "failure_mode": "closed",
                "distributed_safe": False,
                "reasons": ["fail_open_request_ignored"],
            },
        )

        r = client.get("/v1/metrics", headers=_AUTH_HEADERS)

        assert r.status_code == 200
        data = r.json()
        assert data["auth_store_status"] == "degraded"
        assert data["auth_store_requested_failure_mode"] == "open"
        assert data["auth_store_failure_mode"] == "closed"
        assert data["auth_store_reasons"] == ["fail_open_request_ignored"]

    def test_metrics_exposes_memory_and_runtime_degradation(self, monkeypatch):
        """Metrics endpoint should expose degraded memory/runtime security posture."""

        class FakeMemoryStore:
            def health_snapshot(self):
                return {
                    "status": "degraded",
                    "last_error": {
                        "stage": "boot_rebuild",
                        "kind": "semantic",
                        "detail": "JSONDecodeError",
                        "recorded_at": "2026-03-22T00:00:00Z",
                    },
                    "error_counts": {"boot_rebuild:semantic": 1},
                }

        monkeypatch.setattr(server, "get_memory_store", lambda: FakeMemoryStore())
        monkeypatch.setattr(server, "_HAS_SANITIZE", False)
        monkeypatch.setattr(server, "_HAS_ATOMIC_IO", False)

        r = client.get("/v1/metrics", headers=_AUTH_HEADERS)

        assert r.status_code == 200
        data = r.json()
        assert data["memory_status"] == "degraded"
        assert data["memory_health"]["last_error"]["detail"] == "JSONDecodeError"
        assert data["runtime_features"]["sanitize"] == "degraded"
        assert data["runtime_features"]["atomic_io"] == "degraded"


class TestGracefulShutdown:
    def test_shutdown_returns_503(self):
        """When shutting down, requests should get 503 with Retry-After."""
        with server._inflight_lock:
            server._shutting_down = True

        r = client.get("/health")
        assert r.status_code == 503
        data = r.json()
        assert data["ok"] is False
        assert "shutting down" in data["error"].lower()
        assert r.headers.get("Retry-After") == "5"

    def test_inflight_snapshot(self):
        """_inflight_snapshot should return current state."""
        snap = server._inflight_snapshot()
        assert "inflight" in snap
        assert "shutting_down" in snap
        assert snap["shutting_down"] is False
        assert snap["inflight"] == 0


# -------------------------------------------------
# 5. Request ID in error responses
# -------------------------------------------------


class TestRequestIdInErrors:
    def test_validation_error_includes_request_id(self):
        """422 validation errors should include request_id for traceability."""
        r = client.post(
            "/v1/decide",
            headers=_AUTH_HEADERS,
            json={"query": "test", "min_evidence": -999},  # Invalid range
        )
        assert r.status_code == 422
        data = r.json()
        assert "request_id" in data
        # request_id should be a non-empty string
        assert isinstance(data["request_id"], str)
        assert len(data["request_id"]) > 0
