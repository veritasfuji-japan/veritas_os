"""Tests for API lifespan orchestration helper."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import contextmanager

import pytest

from veritas_os.api.lifespan import run_lifespan


@contextmanager
def _isolated_lifespan_state(monkeypatch):
    """Keep real shutdown semantics inside tests, never in subsequent tests."""
    from starlette.datastructures import State

    from veritas_os.api import governance, middleware, server
    from veritas_os.core import posture

    with monkeypatch.context() as scoped:
        # Preserve the original State object as well as its stored resources.
        # Startup and shutdown may add keys, so restoring individual keys alone
        # is insufficient. The real app still runs its actual lifespan.
        scoped.setattr(server.app, "state", State(dict(server.app.state._state)))
        for module in (server, middleware):
            for name in ("_shutting_down", "_inflight_count"):
                scoped.setattr(module, name, getattr(module, name))
        scoped.setattr(posture, "_active_posture", posture._active_posture)
        scoped.setattr(
            governance, "_governance_repository_factory",
            governance._governance_repository_factory,
        )
        yield


@pytest.fixture(autouse=True)
def _isolate_lifespan_tests(monkeypatch):
    """Scope all process-global lifespan mutations to this test module."""
    with _isolated_lifespan_state(monkeypatch):
        yield


def test_run_lifespan_calls_start_and_stop_in_order(monkeypatch):
    """Lifespan helper should run startup and shutdown callbacks in order."""
    import veritas_os.api.middleware as middleware
    import veritas_os.api.server as server

    monkeypatch.setattr(middleware, "_inflight_count", 0)
    monkeypatch.setattr(server, "_inflight_count", 0)
    monkeypatch.setattr(server.app.state, "security_startup_complete", None, raising=False)

    calls: list[str] = []

    def _push(name: str):
        def _inner() -> None:
            assert server.app.state.security_startup_complete is False
            calls.append(name)

        return _inner

    async def _exercise() -> None:
        async with run_lifespan(
            app=server.app,
            startup_validation=_push("validate"),
            runtime_health_check=_push("health"),
            check_multiworker_auth_store=_push("auth_store"),
            start_nonce_cleanup_scheduler=_push("start_nonce"),
            start_rate_cleanup_scheduler=_push("start_rate"),
            stop_nonce_cleanup_scheduler=_push("stop_nonce"),
            stop_rate_cleanup_scheduler=_push("stop_rate"),
            close_llm_pool=_push("close_pool"),
            logger=logging.getLogger(__name__),
        ):
            assert server.app.state.security_startup_complete is True
            assert server.app.state.security_startup_pid == os.getpid()
            calls.append("inside")
        assert server.app.state.security_startup_complete is False
        assert server.app.state.security_startup_pid is None

    asyncio.run(_exercise())

    assert calls == [
        "validate",
        "health",
        "auth_store",
        "start_nonce",
        "start_rate",
        "inside",
        "stop_nonce",
        "stop_rate",
        "close_pool",
    ]


def test_run_lifespan_fails_fast_before_scheduler_start(monkeypatch):
    """Startup failures must abort lifespan before scheduler startup."""
    import veritas_os.api.server as server
    monkeypatch.setattr(server.app.state, "security_startup_complete", True, raising=False)

    calls: list[str] = []

    def _raise_validate() -> None:
        calls.append("validate")
        raise RuntimeError("startup invalid")

    def _start_scheduler() -> None:
        calls.append("start")

    async def _exercise() -> None:
        async with run_lifespan(
            app=server.app,
            startup_validation=_raise_validate,
            runtime_health_check=lambda: None,
            check_multiworker_auth_store=lambda: None,
            start_nonce_cleanup_scheduler=_start_scheduler,
            start_rate_cleanup_scheduler=lambda: None,
            stop_nonce_cleanup_scheduler=lambda: None,
            stop_rate_cleanup_scheduler=lambda: None,
            close_llm_pool=None,
            logger=logging.getLogger(__name__),
        ):
            raise AssertionError("unreachable")

    with pytest.raises(RuntimeError, match="startup invalid"):
        asyncio.run(_exercise())

    assert calls == ["validate"]
    assert server.app.state.security_startup_complete is False


@pytest.mark.parametrize("posture", ["dev", "staging"])
@pytest.mark.parametrize("fault", ["missing", "empty", "invalid_base64", "wrong_length", "provider_unavailable"])
def test_encryption_key_failure_aborts_api_startup_before_resources(monkeypatch, posture, fault, caplog):
    """Exercise the actual API lifespan and its real encryption posture gate."""
    from fastapi.testclient import TestClient
    from veritas_os.api import lifespan, server
    from veritas_os.logging import encryption

    monkeypatch.setenv("VERITAS_ENV", "test")
    monkeypatch.setenv("VERITAS_POSTURE", posture)
    monkeypatch.setenv("VERITAS_MEMORY_BACKEND", "json")
    monkeypatch.setenv("VERITAS_TRUSTLOG_BACKEND", "jsonl")
    monkeypatch.setenv("VERITAS_HALT_BACKEND", "memory")
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY_PROVIDER", "env")
    monkeypatch.delenv("VERITAS_REQUIRE_PRODUCTION_TRUSTLOG_POSTURE", raising=False)
    monkeypatch.delenv("VERITAS_ENCRYPTION_ALLOW_ENV_FALLBACK", raising=False)
    monkeypatch.delenv("VERITAS_ENCRYPTION_KEY", raising=False)
    secret_marker = "synthetic-private-provider-detail"
    if fault in {"empty", "invalid_base64", "wrong_length"}:
        monkeypatch.setenv("VERITAS_ENCRYPTION_KEY", {
            "empty": "", "invalid_base64": secret_marker + "!",
            "wrong_length": "YWJjZA==",
        }[fault])
    if fault == "provider_unavailable":
        monkeypatch.setenv("VERITAS_ENCRYPTION_KEY_PROVIDER", "aws_kms")
        monkeypatch.setenv("VERITAS_ENCRYPTION_KEY", encryption.generate_key())
        monkeypatch.setenv("VERITAS_ENCRYPTION_ALLOW_ENV_FALLBACK", "1")

        def fail_provider(self):
            raise OSError(secret_marker)

        monkeypatch.setattr(encryption.AwsKmsEncryptionKeyProvider, "load_key", fail_provider)

    def forbidden():
        pytest.fail("storage allocated before encryption key validation")

    monkeypatch.setattr(lifespan, "create_trust_log_store", forbidden)
    monkeypatch.setattr(lifespan, "create_memory_store", forbidden)
    from veritas_os.security.trustlog_posture import TrustLogEncryptionStartupError

    with pytest.raises(
        TrustLogEncryptionStartupError, match="TrustLog encryption key required for API startup",
    ) as exc:
        with TestClient(server.app):
            pytest.fail("API lifespan admitted without a usable encryption key")

    assert server.app.state.security_startup_complete is False
    assert server.app.state.security_startup_pid is None
    assert secret_marker not in str(exc.value)
    assert secret_marker not in caplog.text


def test_usable_managed_key_admits_development_api_lifespan(monkeypatch):
    """A managed provider's actual key lookup remains supported outside local Compose."""
    from fastapi.testclient import TestClient
    from veritas_os.api import server
    from veritas_os.logging import encryption
    from unittest.mock import Mock

    monkeypatch.setenv("VERITAS_ENV", "test")
    monkeypatch.setenv("VERITAS_POSTURE", "dev")
    monkeypatch.setenv("VERITAS_MEMORY_BACKEND", "json")
    monkeypatch.setenv("VERITAS_TRUSTLOG_BACKEND", "jsonl")
    monkeypatch.setenv("VERITAS_HALT_BACKEND", "memory")
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY_PROVIDER", "aws_kms")
    monkeypatch.delenv("VERITAS_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("VERITAS_ENCRYPTION_ALLOW_ENV_FALLBACK", raising=False)
    monkeypatch.delenv("VERITAS_REQUIRE_PRODUCTION_TRUSTLOG_POSTURE", raising=False)
    key = os.urandom(32)
    load_key = Mock(return_value=key)
    monkeypatch.setattr(encryption.AwsKmsEncryptionKeyProvider, "load_key", load_key)

    with TestClient(server.app):
        assert server.app.state.security_startup_complete is True
        assert server.app.state.security_startup_pid == os.getpid()
        assert load_key.called
    assert server.app.state.security_startup_complete is False


def test_lifespan_shutdown_refuses_requests_without_leaking_state(monkeypatch):
    """Prove actual shutdown stays fail-closed and the test context restores it."""
    from fastapi.testclient import TestClient
    from veritas_os.api import governance, middleware, server
    from veritas_os.core import posture
    from veritas_os.logging.encryption import generate_key

    monkeypatch.setenv("VERITAS_ENV", "test")
    monkeypatch.setenv("VERITAS_POSTURE", "dev")
    monkeypatch.setenv("VERITAS_MEMORY_BACKEND", "json")
    monkeypatch.setenv("VERITAS_TRUSTLOG_BACKEND", "jsonl")
    monkeypatch.setenv("VERITAS_HALT_BACKEND", "memory")
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY_PROVIDER", "env")
    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY", generate_key())
    monkeypatch.delenv("VERITAS_REQUIRE_PRODUCTION_TRUSTLOG_POSTURE", raising=False)
    monkeypatch.setattr(server, "_shutting_down", False)
    monkeypatch.setattr(middleware, "_shutting_down", False)
    monkeypatch.setattr(server, "_inflight_count", 0)
    monkeypatch.setattr(middleware, "_inflight_count", 0)

    original_state = server.app.state
    original_values = dict(original_state._state)
    original_posture = posture._active_posture
    original_repository = governance._governance_repository_factory

    with _isolated_lifespan_state(monkeypatch):
        with TestClient(server.app) as client:
            assert client.get("/openapi.json").status_code == 200
            assert server.app.state.security_startup_complete is True
        assert server._shutting_down is True
        assert middleware._shutting_down is True
        assert server.app.state.security_startup_complete is False
        assert server.app.state.security_startup_pid is None
        client = TestClient(server.app)
        try:
            response = client.get("/openapi.json")
            assert response.status_code == 503
            assert response.json()["error"] == "Server is shutting down"
            assert response.headers["Retry-After"] == "5"
        finally:
            client.close()

    assert server.app.state is original_state
    assert server.app.state._state == original_values
    assert posture._active_posture is original_posture
    assert governance._governance_repository_factory is original_repository
    assert server._shutting_down is False
    assert middleware._shutting_down is False
    assert server._inflight_count == middleware._inflight_count == 0

    client = TestClient(server.app)
    try:
        assert client.get("/openapi.json").status_code == 200
    finally:
        client.close()
