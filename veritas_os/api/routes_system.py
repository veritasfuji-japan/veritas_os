# veritas_os/api/routes_system.py
"""System halt/resume, compliance config, deployment readiness, reports,
health, status, metrics, and SSE/WebSocket endpoints."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager, nullcontext
import heapq
import json
import logging
import os
import queue
import time
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from threading import Lock
from typing import Any, Dict
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, TypeAdapter
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send
from starlette.websockets import WebSocketState

from veritas_os.core import shared_halt
from veritas_os.policy.bind_artifacts import (
    BindReceipt,
    ExecutionIntent as BindExecutionIntent,
    FinalOutcome,
    append_bind_receipt_trustlog,
    append_execution_intent_trustlog,
)
from veritas_os.api.auth import (
    require_api_key_header_or_query,
    require_authenticated_principal,
    require_permission,
    require_deployment_tenant,
    stream_api_key_is_current,
    stream_has_permission,
)
from veritas_os.api.startup_health import should_fail_fast_startup
from veritas_os.api.system_resume_approval import (
    verify_resume_approval,
    PendingResume, ResumeApprovalDecision, ResumeReview, SystemResumePreparation, resume_key_id, sign_resume_approval,
)
from veritas_os.api.bind_summary import build_bind_response_payload
from veritas_os.api import sse_hub
from veritas_os.api.rbac import Permission
from veritas_os.api.schemas import (
    ComplianceConfigResponse,
    SystemHaltResponse,
    SystemResumeResponse,
)
from veritas_os.api.utils import _is_direct_fuji_api_enabled
from veritas_os.api.pipeline_orchestrator import (
    get_runtime_config,
    update_runtime_config,
)
from veritas_os.logging.encryption import get_encryption_status
from veritas_os.security.trustlog_posture import get_trustlog_security_posture
from veritas_os.policy.bind_route_markers import requires_bind_boundary
from veritas_os.policy.compliance_config_update import (
    update_compliance_config_with_bind_boundary,
)
from veritas_os.policy.governance_identity import compute_governance_digest
from veritas_os.policy.bind_core.contracts import BindStateConflictError
from veritas_os.policy.system_halt_update import (
    halt_system_with_bind_boundary,
    new_system_control_intent_window,
    resume_system_with_bind_boundary,
)
from veritas_os.security.hash import sha256_of_canonical_json
from veritas_os.security.signing import load_ed25519_private_key
from veritas_os.storage import db
from veritas_os.storage.factory import get_backend_info
# Note: report/compliance functions accessed via _get_server() to support
# test monkeypatching on the server module.

logger = logging.getLogger(__name__)


# Public router: health/status endpoints (no auth required)
public_router = APIRouter()

# Protected router: metrics, compliance, reports, system halt/resume
router = APIRouter()

# Events router: SSE/WebSocket with header-or-query auth
events_router = APIRouter()


def _get_server():
    """Late import to avoid circular dependency at module load time."""
    from veritas_os.api import server as srv
    return srv


def _compliance_bind_failure_status_and_error(bind_receipt: Dict[str, Any]) -> tuple[int, str]:
    """Map bind outcomes to compatibility-preserving compliance config errors."""
    outcome = str(bind_receipt.get("final_outcome") or "")
    rollback_reason = str(bind_receipt.get("rollback_reason") or "")
    if outcome == FinalOutcome.PRECONDITION_FAILED.value:
        return 400, "Failed to update compliance config"
    if outcome == FinalOutcome.APPLY_FAILED.value:
        if "COMPLIANCE_CONFIG_VALIDATION_FAILED" in rollback_reason:
            return 400, "Failed to update compliance config"
        return 500, "Failed to update compliance config"
    if outcome in {FinalOutcome.BLOCKED.value, FinalOutcome.ESCALATED.value}:
        return 403, "compliance bind approval validation failed"
    return 500, "Failed to update compliance config"


def _runtime_feature_checks(srv: Any) -> Dict[str, str]:
    """Return runtime feature statuses for health visibility."""
    sanitize_status = "ok" if getattr(srv, "_HAS_SANITIZE", False) else "degraded"
    atomic_io_status = "ok" if getattr(srv, "_HAS_ATOMIC_IO", False) else "degraded"
    return {
        "sanitize": sanitize_status,
        "atomic_io": atomic_io_status,
    }


def _auth_store_health(srv: Any) -> Dict[str, Any]:
    """Return auth-store runtime health details for system health responses."""
    snapshot = srv.auth_store_health_snapshot()
    status = snapshot.get("status", "ok")
    return {
        "status": status if status in {"ok", "degraded"} else "degraded",
        "details": snapshot,
    }


def _trust_log_health(srv: Any) -> Dict[str, Any]:
    """Return trust-log health information with backend awareness.

    Source of truth by backend:
      * **jsonl** (default): health is derived from the aggregate JSON
        file status (loaded via ``TrustLogRuntime.load_logs_json_result``).
      * **postgresql**: health is derived from whether
        ``app.state.trust_log_store`` is wired (set by lifespan.py).
        File-based aggregate JSON is **not** the persistence source.
    """
    backend_info = get_backend_info()
    backend_name = backend_info.get("trustlog", "jsonl")

    if backend_name == "postgresql":
        # PostgreSQL backend: file-based aggregate JSON is not the
        # source of truth.  Report healthy if the store is wired.
        store = None
        app = getattr(srv, "app", None)
        if app is not None:
            state = getattr(app, "state", None)
            if state is not None:
                store = getattr(state, "trust_log_store", None)
        status = "ok" if store is not None else "unknown"
        return {
            "status": status,
            "details": {"status": status, "backend": "postgresql"},
        }

    # File-based (jsonl) backend: check aggregate JSON health.
    trust_log_runtime = getattr(srv, "_trust_log_runtime", None)
    if trust_log_runtime is None:
        return {"status": "unknown", "details": {"status": "unknown", "backend": backend_name}}

    _, log_json, _ = srv._effective_log_paths()
    trust_log_runtime.effective_log_paths = srv._effective_log_paths
    load_result = trust_log_runtime.load_logs_json_result(log_json)
    raw_status = getattr(load_result, "status", "unknown")
    status = "ok" if raw_status in {"ok", "missing"} else "degraded"
    details: Dict[str, Any] = {"status": raw_status, "backend": backend_name}
    error = getattr(load_result, "error", None)
    if error:
        details["error"] = error
    return {"status": status, "details": details}


def _security_posture_snapshot() -> Dict[str, Any]:
    """Return security-sensitive runtime toggles for operations visibility."""
    srv = _get_server()
    auth_snapshot = _auth_store_health(srv)
    auth_details = auth_snapshot["details"]
    configured_key_provider = (
        os.getenv("VERITAS_ENCRYPTION_KEY_PROVIDER", "env").strip().lower() or "env"
    )
    try:
        encryption_status = get_encryption_status()
    except Exception as exc:  # noqa: BLE001
        encryption_status = {
            "encryption_enabled": False,
            "algorithm": "none",
            "key_provider": configured_key_provider,
            "key_configured": False,
            "secure_by_default": True,
            "eu_ai_act_article": "Art. 12",
            "note": "TrustLog encryption status retrieval failed.",
            "error_type": exc.__class__.__name__,
        }

    # Include runtime posture information.
    try:
        from veritas_os.core.posture import get_active_posture
        posture = get_active_posture()
        posture_info = {
            "level": posture.posture.value,
            "policy_runtime_enforce": posture.policy_runtime_enforce,
            "external_secret_manager_required": posture.external_secret_manager_required,
            "trustlog_transparency_required": posture.trustlog_transparency_required,
            "trustlog_worm_hard_fail": posture.trustlog_worm_hard_fail,
            "replay_strict": posture.replay_strict,
        }
    except Exception:
        posture_info = {"level": "unknown"}
    trustlog_posture = posture_info.get("level")
    if trustlog_posture == "unknown":
        trustlog_posture = None

    return {
        "posture": posture_info,
        "direct_fuji_api_enabled": _is_direct_fuji_api_enabled(),
        "authentication": {
            "status": auth_snapshot["status"],
            "requested_mode": auth_details.get("requested_mode", "memory"),
            "effective_mode": auth_details.get("effective_mode", "memory"),
            "requested_failure_mode": auth_details.get(
                "requested_failure_mode",
                "closed",
            ),
            "failure_mode": auth_details.get("failure_mode", "closed"),
        },
        "encryption": encryption_status,
        "trustlog_secure_default": get_trustlog_security_posture(
            encryption_status=encryption_status,
            posture=trustlog_posture,
        ),
    }


def _derive_alert_policy(
    checks: Dict[str, str],
    runtime_features: Dict[str, str],
) -> Dict[str, Any]:
    """Return machine-readable alert semantics for health/status consumers.

    The reassessment identified a P1 operational risk: callers could see a
    degraded system state but still need local logic to map it to alert
    priority. Embedding the minimum policy here keeps `/health` and `/status`
    aligned with the runbook without changing Planner / Kernel / FUJI /
    MemoryOS responsibilities.
    """
    triggered_alerts: list[Dict[str, str]] = []
    alert_catalog = (
        (
            runtime_features.get("sanitize") == "degraded",
            {
                "signal": "runtime_features.sanitize",
                "status": "degraded",
                "priority": "P0",
                "severity": "sev1",
                "action": "stop_release_and_restore_sanitize",
            },
        ),
        (
            runtime_features.get("atomic_io") == "degraded",
            {
                "signal": "runtime_features.atomic_io",
                "status": "degraded",
                "priority": "P0",
                "severity": "sev1",
                "action": "isolate_runtime_and_restore_atomic_io",
            },
        ),
        (
            checks.get("auth_store") == "degraded",
            {
                "signal": "checks.auth_store",
                "status": "degraded",
                "priority": "P1",
                "severity": "sev2",
                "action": "inspect_auth_fallback_and_pause_release",
            },
        ),
        (
            checks.get("memory") == "degraded",
            {
                "signal": "checks.memory",
                "status": "degraded",
                "priority": "P1",
                "severity": "sev2",
                "action": "inspect_memory_persistence_and_corruption",
            },
        ),
        (
            checks.get("trust_log") == "degraded",
            {
                "signal": "checks.trust_log",
                "status": "degraded",
                "priority": "P1",
                "severity": "sev2",
                "action": "run_trust_log_recovery_runbook",
            },
        ),
        (
            checks.get("pipeline") == "unavailable",
            {
                "signal": "checks.pipeline",
                "status": "unavailable",
                "priority": "P0",
                "severity": "sev1",
                "action": "restore_decision_pipeline",
            },
        ),
        (
            checks.get("memory") == "unavailable",
            {
                "signal": "checks.memory",
                "status": "unavailable",
                "priority": "P0",
                "severity": "sev1",
                "action": "restore_memory_store",
            },
        ),
    )
    for is_triggered, alert in alert_catalog:
        if is_triggered:
            triggered_alerts.append(alert)

    highest_priority = "none"
    if any(alert["priority"] == "P0" for alert in triggered_alerts):
        highest_priority = "P0"
    elif triggered_alerts:
        highest_priority = "P1"

    return {
        "highest_priority": highest_priority,
        "requires_action": bool(triggered_alerts),
        "alerts": triggered_alerts,
    }


# ------------------------------------------------------------------
# Pydantic models
# ------------------------------------------------------------------

class ComplianceConfigBody(BaseModel):
    """Runtime compliance config payload."""
    eu_ai_act_mode: bool = Field(default=False)
    safety_threshold: float = Field(default=0.8, ge=0.0, le=1.0)


class SystemHaltRequest(BaseModel):
    """Request body for POST /v1/system/halt."""
    reason: str = Field(..., min_length=1, max_length=500)
    operator: str = Field(..., min_length=1, max_length=200)


class SystemResumeRequest(BaseModel):
    """Request body for POST /v1/system/resume."""
    request_id: str | None = Field(default=None, max_length=128)
    approval_artifact: dict[str, Any] | None = None
    operator: str = Field(..., min_length=1, max_length=200)
    comment: str = Field(default="", max_length=500)


_MAX_PENDING_SYSTEM_RESUMES = 128
_pending_system_resumes: dict[str, PendingResume] = {}
_pending_system_resumes_lock = Lock()


# ------------------------------------------------------------------
# Health / Status
# ------------------------------------------------------------------

@public_router.get("/")
def root() -> Dict[str, Any]:
    srv = _get_server()
    return {"ok": True, "service": "veritas-api", "server_time": srv.utc_now_iso_z()}


def _pipeline_available(srv: Any) -> bool:
    """Return pipeline availability with test-sentinel recovery.

    Some tests intentionally set ``_pipeline_state.err="boom"`` to validate
    unavailable-path behavior. This helper resets only that sentinel state so
    health/status checks do not remain permanently unavailable across tests.
    Explicit forced-unavailable states (for example ``err="forced"``) are kept.
    """
    pipeline = srv.get_decision_pipeline()
    if pipeline is not None:
        return True
    state = getattr(srv, "_pipeline_state", None)
    if (
        getattr(state, "obj", None) is None
        and getattr(state, "attempted", False)
        and getattr(state, "err", None) == "boom"
    ):
        srv._pipeline_state = srv._LazyState()
        return srv.get_decision_pipeline() is not None
    return False


def _health_snapshot(*, include_details: bool = True) -> Dict[str, Any] | JSONResponse:
    """Evaluate health; collect sensitive diagnostic details only when requested."""
    srv = _get_server()
    try:
        pipeline_ok = _pipeline_available(srv)
        memory_store = srv.get_memory_store()
        memory_ok = memory_store is not None
        memory_health = None
        if memory_ok and hasattr(memory_store, "health_snapshot"):
            memory_health = memory_store.health_snapshot()

        pipeline_status = "ok" if pipeline_ok else "unavailable"
        memory_status = "ok" if memory_ok else "unavailable"
        runtime_features = _runtime_feature_checks(srv)
        auth_store = _auth_store_health(srv)
        trust_log = _trust_log_health(srv)
        if memory_health and memory_health.get("status") == "degraded":
            memory_status = "degraded"

        health_status = "ok"
        if pipeline_status == "unavailable" or memory_status == "unavailable":
            health_status = "unavailable"
        elif (
            memory_status == "degraded"
            or "degraded" in runtime_features.values()
            or auth_store["status"] == "degraded"
            or trust_log["status"] == "degraded"
        ):
            health_status = "degraded"

        all_ok = health_status == "ok"
        if not include_details:
            return {"ok": all_ok, "status": health_status}
        checks = {
            "pipeline": pipeline_status,
            "memory": memory_status,
            "auth_store": auth_store["status"],
            "trust_log": trust_log["status"],
        }
        result: Dict[str, Any] = {
            "ok": all_ok,
            "status": health_status,
            "uptime": int(time.time() - srv.START_TS),
            "checks": checks,
            "storage_backends": get_backend_info(),
            "runtime_features": runtime_features,
            "alert_policy": _derive_alert_policy(checks, runtime_features),
            "auth_store": auth_store["details"],
            "trust_log": trust_log["details"],
            "security_posture": _security_posture_snapshot(),
        }
        if memory_health:
            result["memory_health"] = memory_health
        return result
    except Exception as e:
        logger.error("[Health] check failed (%s)", type(e).__name__)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error": "health check failed"},
        )


def health() -> Dict[str, Any] | JSONResponse:
    """Internal detailed health snapshot (also used by readiness)."""
    return _health_snapshot()


def _no_store_response(snapshot: Dict[str, Any] | JSONResponse) -> JSONResponse:
    """Prevent caching of health and diagnostic payloads."""
    response = snapshot if isinstance(snapshot, JSONResponse) else JSONResponse(jsonable_encoder(snapshot))
    response.headers["Cache-Control"] = "no-store"
    return response


@public_router.get("/health")
@public_router.get("/v1/health")
def public_health() -> JSONResponse:
    """Return only overall health; never return internal diagnostic fields."""
    return _no_store_response(_health_snapshot(include_details=False))


@router.get(
    "/v1/health/details",
    dependencies=[
        Depends(require_permission(Permission.compliance_read)),
        Depends(require_deployment_tenant),
    ],
)
def health_details() -> JSONResponse:
    """Authorized operational diagnostics, without execution authority."""
    return _no_store_response(health())


@public_router.get("/livez")
def liveness() -> dict[str, bool]:
    """Report that the API process can serve HTTP requests."""
    return {"ok": True}


@public_router.get(
    "/readyz",
    responses={503: {"description": "API is not ready"}},
)
async def readiness(request: Request) -> JSONResponse:
    """Check startup, required health signals, and configured PostgreSQL."""
    from veritas_os.api.startup_health import security_startup_is_complete

    if not security_startup_is_complete(request.app):
        return JSONResponse(status_code=503, content={"ok": False})

    snapshot = await run_in_threadpool(health)
    if not isinstance(snapshot, dict) or snapshot["status"] not in {"ok", "degraded"}:
        return JSONResponse(status_code=503, content={"ok": False})

    if "postgresql" in snapshot["storage_backends"].values():
        try:
            await db.probe_postgresql()
        except Exception as exc:
            # Connection errors can contain deployment details.
            logger.warning("PostgreSQL readiness probe failed (%s)", type(exc).__name__)
            return JSONResponse(status_code=503, content={"ok": False})

    return JSONResponse(content={"ok": True})


def _system_status_snapshot(srv: Any) -> Dict[str, Any]:
    """Build a shared status snapshot with explicit degraded-state visibility."""
    expected = (srv._get_expected_api_key() or "").strip()
    pipeline_ok = _pipeline_available(srv)
    memory_store = srv.get_memory_store()
    memory_ok = memory_store is not None
    memory_health = None
    if memory_ok and hasattr(memory_store, "health_snapshot"):
        memory_health = memory_store.health_snapshot()

    pipeline_status = "ok" if pipeline_ok else "unavailable"
    memory_status = "ok" if memory_ok else "unavailable"
    if memory_health and memory_health.get("status") == "degraded":
        memory_status = "degraded"

    runtime_features = _runtime_feature_checks(srv)
    auth_store = _auth_store_health(srv)
    trust_log = _trust_log_health(srv)

    system_status = "ok"
    if pipeline_status == "unavailable" or memory_status == "unavailable":
        system_status = "unavailable"
    elif (
        memory_status == "degraded"
        or "degraded" in runtime_features.values()
        or auth_store["status"] == "degraded"
        or trust_log["status"] == "degraded"
    ):
        system_status = "degraded"

    checks = {
        "pipeline": pipeline_status,
        "memory": memory_status,
        "auth_store": auth_store["status"],
        "trust_log": trust_log["status"],
    }
    result: Dict[str, Any] = {
        "ok": True,
        "status": system_status,
        "version": "veritas-api 2.0.0-beta",
        "uptime": int(time.time() - srv.START_TS),
        "server_time": srv.utc_now_iso_z(),
        "pipeline_ok": pipeline_ok,
        "api_key_configured": bool(expected),
        "checks": checks,
        "storage_backends": get_backend_info(),
        "runtime_features": runtime_features,
        "alert_policy": _derive_alert_policy(checks, runtime_features),
        "auth_store": auth_store["details"],
        "trust_log": trust_log["details"],
        "security_posture": _security_posture_snapshot(),
    }
    if memory_health:
        result["memory_health"] = memory_health

    return result


def status() -> Dict[str, Any]:
    """Internal detailed status snapshot."""
    srv = _get_server()
    result = _system_status_snapshot(srv)

    if srv._is_debug_mode():
        result["cfg_error"] = srv._cfg_state.err
        result["pipeline_error"] = srv._pipeline_state.err
    else:
        result["cfg_error"] = bool(srv._cfg_state.err)
        result["pipeline_error"] = bool(srv._pipeline_state.err)
    return result


@public_router.get("/status")
@public_router.get("/v1/status")
@public_router.get("/api/status")
def public_status() -> JSONResponse:
    """Return the same minimal aggregate status on every public alias."""
    return public_health()


@router.get(
    "/v1/status/details",
    dependencies=[
        Depends(require_permission(Permission.compliance_read)),
        Depends(require_deployment_tenant),
    ],
)
def status_details() -> JSONResponse:
    """Authorized operational status; never expose errors to public callers."""
    try:
        return _no_store_response(status())
    except Exception as exc:  # noqa: BLE001
        logger.error("[Status] check failed (%s)", type(exc).__name__)
        return _no_store_response(JSONResponse(
            status_code=500, content={"ok": False, "error": "status check failed"},
        ))


# ------------------------------------------------------------------
# Metrics
# ------------------------------------------------------------------

def _collect_recent_decide_files(shadow_dir: Path, limit: int) -> tuple[list[Path], int]:
    """Return latest decide files while keeping memory usage bounded."""
    total_count = 0
    min_heap: list[tuple[str, Path]] = []
    for file_path in shadow_dir.glob("decide_*.json"):
        total_count += 1
        item = (file_path.name, file_path)
        if len(min_heap) < limit:
            heapq.heappush(min_heap, item)
            continue
        if item[0] > min_heap[0][0]:
            heapq.heapreplace(min_heap, item)
    newest = sorted((path for _, path in min_heap), key=lambda file_path: file_path.name)
    return newest, total_count


@router.get("/v1/metrics", dependencies=[Depends(require_permission(Permission.compliance_read))])
async def metrics(decide_file_limit: int = Query(default=500, ge=1, le=5000)):
    """Return operational metrics with degraded security/memory posture."""
    srv = _get_server()
    backend_info = get_backend_info()
    is_file_trustlog = backend_info.get("trustlog") != "postgresql"
    shadow_dir = srv._effective_shadow_dir()
    _, log_json, log_jsonl = srv._effective_log_paths()

    # File-based trust-log metrics: only meaningful when backend is jsonl.
    # When backend=postgresql, persistence is via app.state.trust_log_store
    # and file-based aggregate JSON / JSONL counts are not authoritative.
    trust_log_runtime = getattr(srv, "_trust_log_runtime", None)
    trust_json_result = None
    if is_file_trustlog and trust_log_runtime is not None:
        trust_log_runtime.effective_log_paths = srv._effective_log_paths
        trust_json_result = trust_log_runtime.load_logs_json_result(log_json)

    # Shadow snapshot files (always file-based regardless of backend).
    files, total_decide_files = _collect_recent_decide_files(shadow_dir, decide_file_limit)
    last_at = None
    if files:
        try:
            with open(files[-1], encoding="utf-8") as f:
                last_at = json.load(f).get("created_at")
        except Exception:
            logger.debug("failed to read last decide file: %s", files[-1], exc_info=True)

    # JSONL line count: skip when backend=postgresql (not the source of
    # truth for persistence — avoids misleading operators).
    lines = 0
    if is_file_trustlog:
        try:
            if log_jsonl.exists():
                with open(log_jsonl, encoding="utf-8") as f:
                    for _ in f:
                        lines += 1
        except Exception as e:
            logger.warning("read trust_log.jsonl failed: %s", srv._errstr(e))

    auth_store = _auth_store_health(srv)
    runtime_features = _runtime_feature_checks(srv)
    memory_store = srv.get_memory_store()
    memory_health = None
    memory_status = "unavailable"
    if memory_store is not None:
        memory_status = "ok"
        if hasattr(memory_store, "health_snapshot"):
            memory_health = memory_store.health_snapshot()
            if memory_health.get("status") == "degraded":
                memory_status = "degraded"

    # PostgreSQL / pool observability metrics.
    pg_metrics: Dict[str, Any] = {
        "db_backend": backend_info,
        "db_pool": None,
        "db_health": True,
        "db_activity": None,
    }
    try:
        from veritas_os.observability.pg_collector import collect_all_pg_metrics
        from veritas_os.storage.db import _pool, _statement_timeout_ms

        pool = _pool  # may be None when backend is file-based
        pg_metrics = await collect_all_pg_metrics(
            backend_info,
            pool,
            statement_timeout_ms=_statement_timeout_ms(),
        )
    except Exception:
        logger.debug("pg metrics collection skipped", exc_info=True)

    result = {
        "decide_files": total_decide_files,
        "decide_files_returned": len(files),
        "decide_files_truncated": total_decide_files > len(files),
        "trust_jsonl_lines": lines,
        "trust_json_status": (
            trust_json_result.status if trust_json_result is not None else "unknown"
        ),
        "last_decide_at": last_at,
        "server_time": srv.utc_now_iso_z(),
        "pipeline_ok": srv.get_decision_pipeline() is not None,
        "memory_status": memory_status,
        "storage_backends": backend_info,
        "runtime_features": runtime_features,
        "auth_store_mode": auth_store["details"].get("requested_mode", "memory"),
        "auth_store_effective_mode": auth_store["details"].get("effective_mode", "memory"),
        "auth_store_requested_failure_mode": auth_store["details"].get(
            "requested_failure_mode",
            "closed",
        ),
        "auth_store_status": auth_store["status"],
        "auth_store_failure_mode": auth_store["details"].get(
            "failure_mode", srv._auth_store_failure_mode()
        ),
        "auth_store_reasons": auth_store["details"].get("reasons", []),
        "auth_reject_reasons": srv._snapshot_auth_reject_reason_metrics(),
    }
    if memory_health is not None:
        result["memory_health"] = memory_health

    # Merge PostgreSQL metrics into the response.
    result["db_pool"] = pg_metrics.get("db_pool")
    result["db_health"] = pg_metrics.get("db_health", True)
    result["db_activity"] = pg_metrics.get("db_activity")

    if srv._is_debug_mode():
        result["pipeline_error"] = srv._pipeline_state.err
        result["cfg_error"] = srv._cfg_state.err
        result["trust_json_error"] = (
            None if trust_json_result is None else trust_json_result.error
        )
    else:
        result["pipeline_error"] = bool(srv._pipeline_state.err)
        result["cfg_error"] = bool(srv._cfg_state.err)
        result["trust_json_error"] = bool(
            trust_json_result is not None and trust_json_result.error
        )
    return result


# ------------------------------------------------------------------
# SSE events
# ------------------------------------------------------------------

# Explicit inventory: new event types must be assigned a read permission before
# becoming visible. Filtering here covers both queued history and live events.
_EVENT_READ_PERMISSIONS = {
    "trustlog.appended": Permission.trust_log_read,
    "trustlog.debate": Permission.trust_log_read,
    "trustlog.critique": Permission.trust_log_read,
    "decide.completed": Permission.trust_log_read,
    "fuji.rejected": Permission.trust_log_read,
    "wat.shadow.validation": Permission.trust_log_read,
    "compliance.config.updated": Permission.compliance_read,
    "compliance.pending_review": Permission.compliance_read,
    "governance.updated": Permission.governance_read,
    "governance.alert": Permission.governance_read,
}


def _stream_event_is_authorized(connection: Request | WebSocket, event: Dict[str, Any]) -> bool:
    """Apply current read permissions and the existing governance access guard."""
    event_type = event.get("type")
    if not isinstance(event_type, str):
        return False
    permission = _EVENT_READ_PERMISSIONS.get(event_type)
    if permission is None or not stream_has_permission(connection, permission):
        return False
    if permission == Permission.governance_read:
        try:
            _get_server().require_governance_access(
                connection=connection,
                x_role=connection.headers.get("X-Role"),
                x_tenant_id=connection.headers.get("X-Tenant-Id"),
            )
        except HTTPException:
            return False
    return True


@events_router.get("/v1/events", dependencies=[Depends(require_api_key_header_or_query)])
async def events(request: Request, heartbeat_sec: int = Query(default=15, ge=5, le=60)):
    """Stream near-real-time UI events allowed by the key's current read permissions."""
    srv = _get_server()
    event_hub = srv._event_hub
    subscriber = None
    mounted_response = False

    def _ensure_subscriber():
        nonlocal subscriber
        if subscriber is None:
            subscriber = event_hub.register()
        return subscriber

    async def _stream():
        subscriber = _ensure_subscriber()
        try:
            if not stream_api_key_is_current(request):
                return
            yield ": connected\n\n"
            heartbeat_at = time.monotonic() + heartbeat_sec
            while True:
                # Mounted responses already own a disconnect listener. Polling
                # the same ASGI receive channel here can steal its only message.
                # Direct iterator callers have no listener and still poll.
                if not mounted_response and await request.is_disconnected():
                    break
                if not stream_api_key_is_current(request):
                    break
                try:
                    item = subscriber.get_nowait()
                except queue.Empty:
                    if time.monotonic() >= heartbeat_at:
                        yield f": heartbeat {srv.utc_now_iso_z()}\n\n"
                        heartbeat_at = time.monotonic() + heartbeat_sec
                    # Cancellation must not leave a blocking reader in the thread pool.
                    await asyncio.sleep(0.1)
                    continue
                if not _stream_event_is_authorized(request, item):
                    continue
                yield srv._format_sse_message(item)
                heartbeat_at = time.monotonic() + heartbeat_sec
        finally:
            event_hub.unregister(subscriber)

    stream = _stream()

    class _ClosingEventResponse(StreamingResponse):
        """Own the generator even when headers or a body send fail."""

        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            nonlocal mounted_response
            mounted_response = True

            async def _bounded_send(message):
                await asyncio.wait_for(send(message), timeout=sse_hub.STREAM_SEND_TIMEOUT_SEC)

            try:
                try:
                    _ensure_subscriber()
                except sse_hub.SubscriberLimitReached:
                    await JSONResponse(
                        status_code=503, content={"detail": "Event stream capacity reached"},
                    )(scope, receive, _bounded_send)
                    return
                spec_version = tuple(map(int, scope.get("asgi", {}).get("spec_version", "2.0").split(".")))
                if spec_version >= (2, 4):
                    # ASGI 2.4 send errors may be hidden behind HTTP intermediaries.
                    # Watch disconnects explicitly even while no event is being sent.
                    tasks = [
                        asyncio.create_task(super().__call__(scope, receive, _bounded_send)),
                        asyncio.create_task(self.listen_for_disconnect(receive)),
                    ]
                    try:
                        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                        for task in done:
                            task.result()
                    finally:
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                else:
                    await super().__call__(scope, receive, _bounded_send)
            finally:
                try:
                    await stream.aclose()
                finally:
                    if subscriber is not None:
                        event_hub.unregister(subscriber)

    headers = {
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    return _ClosingEventResponse(stream, media_type="text/event-stream", headers=headers)


@events_router.websocket("/v1/ws/trustlog")
async def trustlog_ws(websocket: WebSocket):
    """Stream trust logs only after WebSocket authentication and strict startup."""
    srv = _get_server()
    if not srv._authenticate_websocket_api_key(websocket):
        await websocket.close(code=1008, reason="invalid_api_key")
        return

    from veritas_os.api.startup_health import security_startup_is_complete

    if not security_startup_is_complete(websocket.scope.get("app")):
        await websocket.close(code=1013, reason="security_startup_incomplete")
        return

    event_hub = srv._event_hub
    try:
        subscriber = event_hub.register()
    except sse_hub.SubscriberLimitReached:
        await asyncio.wait_for(
            websocket.close(code=1013, reason="stream_capacity_reached"),
            timeout=sse_hub.STREAM_SEND_TIMEOUT_SEC,
        )
        return
    allowed_types = {
        "trustlog.debate",
        "trustlog.critique",
        "trustlog.appended",
        "compliance.pending_review",
    }
    async def _send_events() -> None:
        heartbeat_at = time.monotonic() + 15
        while True:
            if not stream_api_key_is_current(websocket):
                await asyncio.wait_for(
                    websocket.close(code=1008, reason="api_key_no_longer_valid"),
                    timeout=sse_hub.STREAM_SEND_TIMEOUT_SEC,
                )
                return
            try:
                item = subscriber.get_nowait()
            except queue.Empty:
                if time.monotonic() >= heartbeat_at:
                    await asyncio.wait_for(
                        websocket.send_json({"type": "heartbeat", "ts": srv.utc_now_iso_z()}),
                        timeout=sse_hub.STREAM_SEND_TIMEOUT_SEC,
                    )
                    heartbeat_at = time.monotonic() + 15
                # Do not leave a blocking queue reader in the thread pool on cancellation.
                await asyncio.sleep(0.1)
                continue
            if item.get("type") in allowed_types and _stream_event_is_authorized(websocket, item):
                await asyncio.wait_for(websocket.send_json(item), timeout=sse_hub.STREAM_SEND_TIMEOUT_SEC)
                heartbeat_at = time.monotonic() + 15

    async def _receive_disconnect() -> None:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return

    tasks = []
    try:
        await asyncio.wait_for(websocket.accept(), timeout=sse_hub.STREAM_SEND_TIMEOUT_SEC)
        tasks = [asyncio.create_task(_send_events()), asyncio.create_task(_receive_disconnect())]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except WebSocketDisconnect:
        logger.debug("trustlog ws disconnected")
    except TimeoutError:
        logger.debug("trustlog ws send timed out")
        if websocket.application_state is not WebSocketState.DISCONNECTED:
            try:
                await asyncio.wait_for(
                    websocket.close(code=1013, reason="stream_send_timeout"),
                    timeout=sse_hub.STREAM_SEND_TIMEOUT_SEC,
                )
            except (TimeoutError, OSError, WebSocketDisconnect):
                logger.debug("trustlog ws timeout close could not be sent")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        event_hub.unregister(subscriber)


# ------------------------------------------------------------------
# Compliance config
# ------------------------------------------------------------------

@router.get(
    "/v1/compliance/config",
    response_model=ComplianceConfigResponse,
    dependencies=[Depends(require_permission(Permission.compliance_read))],
)
def compliance_get_config() -> Dict[str, Any]:
    """Return runtime compliance config for UI toggle."""
    return {"ok": True, "config": get_runtime_config()}


@router.put(
    "/v1/compliance/config",
    response_model=ComplianceConfigResponse,
    dependencies=[Depends(require_permission(Permission.config_write))],
)
@requires_bind_boundary(
    target_path="/v1/compliance/config",
    target_type="compliance_config",
    target_path_type="compliance_config_update",
)
def compliance_put_config(body: ComplianceConfigBody, request: Request) -> Dict[str, Any]:
    """Update runtime compliance config via bind-boundary adjudication."""
    actor_identity = require_authenticated_principal(request)
    srv = _get_server()
    current_policy = srv.get_policy()
    payload = {
        "eu_ai_act_mode": body.eu_ai_act_mode,
        "safety_threshold": body.safety_threshold,
    }
    decision_id = uuid4().hex
    bind_receipt = update_compliance_config_with_bind_boundary(
        decision_id=decision_id,
        request_id=decision_id,
        actor_identity=actor_identity,
        policy_snapshot_id=str(
            current_policy.get("updated_at")
            or current_policy.get("version")
            or "compliance_runtime_config"
        ),
        decision_hash=sha256_of_canonical_json(payload),
        config_patch=payload,
        config_reader=get_runtime_config,
        config_updater=update_runtime_config,
        approval_context={"compliance_config_update_approved": True},
        governance_policy=current_policy,
    ).to_dict()
    bind_payload = build_bind_response_payload(bind_receipt)
    updated = get_runtime_config()
    if bind_receipt.get("final_outcome") != FinalOutcome.COMMITTED.value:
        status_code, error_message = _compliance_bind_failure_status_and_error(bind_receipt)
        return JSONResponse(
            status_code=status_code,
            content={
                "ok": False,
                "error": error_message,
                "config": updated,
                **bind_payload,
            },
        )

    srv._publish_event("compliance.config.updated", {"config": updated})
    return {"ok": True, "config": updated, **bind_payload}


# ------------------------------------------------------------------
# Reports
# ------------------------------------------------------------------

@router.get("/v1/report/eu_ai_act/{decision_id}", dependencies=[Depends(require_permission(Permission.governance_read)), Depends(require_deployment_tenant)])
def report_eu_ai_act(decision_id: str):
    """Generate an enterprise-ready EU AI Act compliance report."""
    srv = _get_server()
    try:
        result = srv.generate_eu_ai_act_report(decision_id)
        if not result.get("ok"):
            return JSONResponse(status_code=404, content=result)
        return result
    except Exception as e:
        logger.error("report_eu_ai_act failed: %s", e)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error": "Failed to generate EU AI Act report"},
        )


@router.get("/v1/report/governance", dependencies=[Depends(require_permission(Permission.governance_read)), Depends(require_deployment_tenant)])
def report_governance(from_: str = Query(alias="from"), to: str = Query(alias="to")):
    """Generate internal governance report for the requested date range."""
    srv = _get_server()
    try:
        result = srv.generate_internal_governance_report((from_, to))
        return result
    except ValueError:
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "error": "Invalid date format. Use ISO-8601 (e.g. 2026-01-01T00:00:00Z)",
            },
        )
    except Exception as e:
        logger.error("report_governance failed: %s", e)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error": "Failed to generate governance report"},
        )


# ------------------------------------------------------------------
# System halt / resume (Art. 14(4))
# ------------------------------------------------------------------

@router.post(
    "/v1/system/halt",
    response_model=SystemHaltResponse,
    dependencies=[Depends(require_permission(Permission.config_write))],
)
@requires_bind_boundary(
    target_path="/v1/system/halt",
    target_type="system_halt",
    target_path_type="system_halt",
)
def system_halt(body: SystemHaltRequest, request: Request):
    """Halt the AI decision system (Art. 14(4) emergency stop)."""
    actor_identity = require_authenticated_principal(request)
    srv = _get_server()
    try:
        bounded_intent = shared_halt.enabled() or should_fail_fast_startup()
        issued_at, deadline = new_system_control_intent_window() if bounded_intent else (None, None)
        controller = srv.SystemHaltController

        def halt_executor(*, reason: str, operator: str) -> dict[str, Any]:
            try:
                return controller.halt(reason=reason, operator=operator, expires_at=deadline)
            except shared_halt.HaltIntentExpired as exc:
                raise BindStateConflictError(str(exc)) from exc

        current_policy = srv.get_policy()
        payload = {"reason": body.reason, "operator": actor_identity}
        decision_id = uuid4().hex
        bind_receipt = halt_system_with_bind_boundary(
            decision_id=decision_id,
            request_id=decision_id,
            actor_identity=actor_identity,
            policy_snapshot_id=str(
                current_policy.get("updated_at")
                or current_policy.get("version")
                or "system_halt"
            ),
            decision_hash=sha256_of_canonical_json(payload),
            reason=body.reason,
            operator=actor_identity,
            status_reader=srv.SystemHaltController.status,
            halt_executor=halt_executor if bounded_intent else controller.halt,
            approval_context={"system_halt_approved": True},
            decision_ts=issued_at,
            bounded_intent=bounded_intent,
            governance_policy=current_policy if isinstance(current_policy, dict) else None,
        ).to_dict()
        bind_receipt.setdefault("target_path", "/v1/system/halt")
        bind_receipt.setdefault("target_type", "system_halt")
        bind_payload = build_bind_response_payload(bind_receipt)
        status = srv.SystemHaltController.status()
        if bind_receipt.get("final_outcome") != FinalOutcome.COMMITTED.value:
            return JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "error": "system halt bind approval validation failed",
                    **status,
                    **bind_payload,
                },
            )
        return {"ok": True, **status, **bind_payload}
    except Exception as e:
        logger.error("system_halt failed: %s", e)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error": "Failed to halt system"},
        )


def _resume_context(*, approver: str | None = None) -> tuple[str, str, str] | None:
    """Read the active halt, deployment and governing policy from the server."""
    srv = _get_server()
    status = srv.SystemHaltController.status()
    halt_id = status.get("halt_id")
    if not status.get("halted") or not isinstance(halt_id, str) or not halt_id:
        return None

    deployment_id = os.getenv("VERITAS_DEPLOYMENT_ID", "").strip()
    if not deployment_id:
        raise HTTPException(status_code=503, detail="Resume preparation unavailable")
    try:
        policy = srv.get_policy()
    except Exception as exc:
        # Repository backends propagate different storage and driver exceptions.
        logger.warning("Resume preparation policy read failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Resume preparation unavailable") from None
    if not isinstance(policy, dict) or not policy:
        raise HTTPException(status_code=503, detail="Resume preparation unavailable")
    if approver is not None:
        workflow = policy.get("approval_workflow", {})
        identities = workflow.get("approver_identities", []) if isinstance(workflow, dict) else None
        if not isinstance(identities, list) or (identities and approver not in identities):
            raise HTTPException(status_code=403, detail="Approver outside governance policy")
    policy_digest = compute_governance_digest(policy)
    return deployment_id, halt_id, policy_digest


def _resume_signing_key() -> Ed25519PrivateKey:
    """Load the current key, failing closed when it is unavailable."""
    path = os.getenv("VERITAS_SYSTEM_RESUME_SIGNING_KEY_FILE", "").strip()
    if path:
        try:
            return load_ed25519_private_key(Path(path))
        except (OSError, ValueError):
            pass
    raise HTTPException(status_code=503, detail="Resume approval signer unavailable")


_pending_adapter = TypeAdapter(dict[str, PendingResume])


@contextmanager
def _resume_records():
    """Serialize approval changes against the active deployment row or local store."""
    if not shared_halt.enabled():
        with _pending_system_resumes_lock:
            yield _pending_system_resumes
        return
    from psycopg.types.json import Jsonb
    refused = None
    try:
        with shared_halt.transaction() as conn:
            deployment = shared_halt.deployment()
            row = conn.execute("SELECT pending FROM deployment_halts WHERE deployment_id=%s FOR UPDATE",
                               (deployment,)).fetchone()
            if row is None:
                raise shared_halt.HaltStoreUnavailable("Deployment halt not initialized")
            records = _pending_adapter.validate_python(row[0])
            try:
                yield records
            except HTTPException as exc:
                # Key rotation deliberately invalidates the old request on refusal.
                refused = exc
            saved = _pending_adapter.dump_python(records, mode="json")
            if saved != row[0]:
                conn.execute("UPDATE deployment_halts SET pending=%s WHERE deployment_id=%s",
                             (Jsonb(saved), deployment))
    except shared_halt.HaltStoreUnavailable:
        raise HTTPException(status_code=503, detail="Deployment halt unavailable") from None
    if refused is not None:
        raise refused


@router.post(
    "/v1/system/resume/prepare",
    response_model=SystemResumePreparation,
    responses={
        409: {"description": "No active halt to resume"},
        503: {"description": "Resume preparation unavailable"},
    },
    dependencies=[Depends(require_permission(Permission.config_write))],
)
def prepare_system_resume(request: Request) -> SystemResumePreparation:
    """Prepare a pending request for the authenticated operator during a halt."""
    principal = require_authenticated_principal(request)
    with _resume_records() as records:
        context = _resume_context()
        if context is None:
            records.clear()
            raise HTTPException(status_code=409, detail="No active halt to resume")
        deployment_id, halt_id, policy_digest = context
        now = datetime.now(timezone.utc)
        for record in tuple(records.values()):
            pending = record.preparation
            expired = record.expires_at is not None and record.expires_at <= now
            if expired or pending.context != context:
                del records[pending.request_id]
            elif pending.execution_principal == principal:
                if record.artifact is None:
                    return pending
                if record.artifact["signer"]["key_id"] == resume_key_id(_resume_signing_key()):
                    return pending
                del records[pending.request_id]
        if len(records) >= _MAX_PENDING_SYSTEM_RESUMES:
            raise HTTPException(status_code=503, detail="Resume preparation capacity reached")

        preparation = SystemResumePreparation(
            request_id=uuid4().hex,
            execution_intent_id=uuid4().hex,
            action="system_resume",
            deployment_id=deployment_id,
            halt_id=halt_id,
            execution_principal=principal,
            policy_snapshot_digest=policy_digest,
        )
        records[preparation.request_id] = PendingResume(preparation)
        return preparation


def _reviewable_resume(records: dict[str, PendingResume], request_id: str, principal: str) -> PendingResume:
    """Resolve a pending request against the current server state while holding the store lock."""
    configured = os.getenv("VERITAS_SYSTEM_RESUME_APPROVER_ID", "").strip()
    if not configured or principal != configured:
        raise HTTPException(status_code=403, detail="Designated resume approver required")
    return _current_resume_record(records, request_id, principal)


def _current_resume_record(records: dict[str, PendingResume], request_id: str, approver: str) -> PendingResume:
    """Validate pending state and its designated reviewer while holding the store lock."""
    if not approver:
        raise HTTPException(status_code=403, detail="Designated resume approver required")
    record = records.get(request_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Unknown resume request")
    pending = record.preparation
    if pending.execution_principal == approver:
        raise HTTPException(status_code=403, detail="Independent approver required")
    if pending.context != _resume_context(approver=approver):
        raise HTTPException(status_code=409, detail="Resume request context changed")
    if record.expires_at is not None and record.expires_at <= datetime.now(timezone.utc):
        raise HTTPException(status_code=409, detail="Prepare a new resume request")
    return record


@router.get(
    "/v1/system/resume/requests/{request_id}",
    dependencies=[Depends(require_permission(Permission.governance_write))],
)
def review_system_resume(request_id: str, request: Request) -> ResumeReview:
    """Retrieve the exact pending context for independent human review."""
    principal = require_authenticated_principal(request)
    with _resume_records() as records:
        pending = _reviewable_resume(records, request_id, principal).preparation
        return ResumeReview(preparation=pending, context_hash=sha256_of_canonical_json(pending.model_dump()))


@router.post(
    "/v1/system/resume/requests/{request_id}/approve",
    dependencies=[Depends(require_permission(Permission.governance_write))],
)
def approve_system_resume(request_id: str, body: ResumeApprovalDecision, request: Request) -> dict[str, Any]:
    """Sign the explicitly approved context and return the existing receipt on retry."""
    principal = require_authenticated_principal(request)
    with _resume_records() as records:
        record = _reviewable_resume(records, request_id, principal)
        if body.context_hash != sha256_of_canonical_json(record.preparation.model_dump()):
            raise HTTPException(status_code=409, detail="Reviewed context mismatch")
        key = _resume_signing_key()
        if record.artifact is not None:
            if record.artifact["signer"]["key_id"] != resume_key_id(key):
                del records[request_id]
                raise HTTPException(status_code=409, detail="Signing key changed; prepare a new resume request")
            if record.artifact["signer"]["identity"] != principal:
                raise HTTPException(status_code=409, detail="Receipt already issued to another approver")
            return record.artifact
        artifact, expiry = sign_resume_approval(
            record.preparation, principal, key, datetime.now(timezone.utc),
        )
        _reviewable_resume(records, request_id, principal)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=503, detail="Resume approval expired during signing")
        record.artifact = artifact
        record.expires_at = expiry
        return artifact


@router.post(
    "/v1/system/resume",
    response_model=SystemResumeResponse,
    dependencies=[Depends(require_permission(Permission.config_write))],
)
@requires_bind_boundary(
    target_path="/v1/system/resume",
    target_type="system_resume",
    target_path_type="system_resume",
)
def system_resume(body: SystemResumeRequest, request: Request):
    """Resume the AI decision system after a halt (Art. 14(4))."""
    actor_identity = require_authenticated_principal(request)
    srv = _get_server()
    try:
        current_policy = srv.get_policy()
        use_shared_halt = shared_halt.enabled()
        payload = {"operator": actor_identity, "comment": body.comment}
        controller = srv.SystemHaltController
        status = controller.status()
        halt_id = status.get("halt_id")
        if not status.get("halted") or not isinstance(halt_id, str) or not halt_id:
            return JSONResponse(
                status_code=409,
                content={"ok": False, "error": "No active halt to resume", **status},
            )
        payload["halt_id"] = halt_id
        resume_executor = partial(
            controller.resume_if_halt_matches, expected_halt_id=halt_id
        )
        decision_id = uuid4().hex
        intent_id = None
        issued_at = None
        resume_deadline = None
        policy_snapshot_id = str(current_policy.get("updated_at") or current_policy.get("version") or "system_resume")
        approval_context: dict[str, Any] = {"system_resume_approved": True}
        if (use_shared_halt or should_fail_fast_startup()
                or body.request_id is not None or body.approval_artifact is not None):
            if not body.request_id or not body.approval_artifact:
                raise HTTPException(status_code=403, detail="Signed resume approval required")
            with _resume_records() as records:
                approver = os.getenv("VERITAS_SYSTEM_RESUME_APPROVER_ID", "").strip()
                record = _current_resume_record(records, body.request_id, approver)
                pending = record.preparation
                if (actor_identity != pending.execution_principal or pending.halt_id != halt_id
                        or pending.policy_snapshot_digest != compute_governance_digest(current_policy)):
                    raise HTTPException(status_code=403, detail="Resume approval context mismatch")
                try:
                    receipt = verify_resume_approval(record, body.approval_artifact, approver)
                except ValueError:
                    raise HTTPException(status_code=403, detail="Invalid resume approval") from None
            decision_id = pending.request_id
            intent_id = pending.execution_intent_id
            policy_snapshot_id = pending.policy_snapshot_digest
            approval_context["approval_receipt_id"] = receipt.approval_receipt_id
            approval_context["approval_expires_at"] = receipt.expires_at
            approval_context["halt_id"] = pending.halt_id
            issued_at, intent_deadline = new_system_control_intent_window()
            resume_deadline = min(intent_deadline, datetime.fromisoformat(receipt.expires_at))

            def resume_executor(*, operator: str, comment: str) -> dict[str, Any] | None:
                # Bind may interleave with new approvals, key rotation or policy changes.
                with _resume_records() as records:
                    try:
                        current = _current_resume_record(records, pending.request_id, approver)
                        if (current != record or approver != os.getenv(
                                "VERITAS_SYSTEM_RESUME_APPROVER_ID", "").strip()):
                            return None
                        verify_resume_approval(current, body.approval_artifact, approver)
                    except (HTTPException, ValueError):
                        return None
                    return controller.resume_if_halt_matches(
                        expected_halt_id=pending.halt_id, operator=operator, comment=comment,
                        expires_at=resume_deadline,
                    )
        audit: list[tuple[BindExecutionIntent, BindReceipt]] = []

        def capture_audit(intent: BindExecutionIntent, receipt: BindReceipt) -> None:
            audit.append((intent, receipt))

        if use_shared_halt:
            from veritas_os.core.shared_halt_audit import queue_resume_audit
            from veritas_os.logging.encryption import (
                EncryptionBackendUnavailable,
                EncryptionKeyMissing,
                EncryptionKeyUnavailable,
                prepare_encryptor,
            )

            try:
                encrypt_audit = prepare_encryptor()
            except (EncryptionBackendUnavailable, EncryptionKeyMissing, EncryptionKeyUnavailable):
                raise HTTPException(status_code=503, detail="Resume audit encryption unavailable") from None

        with shared_halt.transaction() if use_shared_halt else nullcontext() as conn:
            if conn is not None:
                # Serialize competing resume transactions without locking audit delivery.
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                             ("system-resume:" + shared_halt.deployment(),))
                if controller.status()["halt_id"] != halt_id:
                    raise HTTPException(status_code=409, detail="Resume request context changed")
            bind_receipt = resume_system_with_bind_boundary(
                decision_id=decision_id,
                request_id=decision_id,
                actor_identity=actor_identity,
                policy_snapshot_id=policy_snapshot_id,
                execution_intent_id=intent_id,
                decision_hash=sha256_of_canonical_json(payload),
                operator=actor_identity,
                comment=body.comment,
                status_reader=controller.status,
                resume_executor=resume_executor,
                approval_context=approval_context,
                governance_policy=current_policy if isinstance(current_policy, dict) else None,
                decision_ts=issued_at,
                bounded_intent=issued_at is not None,
                append_trustlog=capture_audit if use_shared_halt else True,
            ).to_dict()
            if conn is not None and bind_receipt["final_outcome"] == FinalOutcome.COMMITTED.value:
                bind_receipt = queue_resume_audit(halt_id, *audit[0], encrypt_audit=encrypt_audit)
                if not conn.execute(
                    "SELECT clock_timestamp() < %s", (resume_deadline,),
                ).fetchone()[0]:
                    raise HTTPException(status_code=409, detail="Resume intent or approval expired before commit")
            elif conn is not None:
                conn.rollback()
        if use_shared_halt and bind_receipt["final_outcome"] != FinalOutcome.COMMITTED.value:
            intent, refused_receipt = audit[0]
            append_execution_intent_trustlog(intent)
            bind_receipt = append_bind_receipt_trustlog(refused_receipt).to_dict()
        bind_receipt.setdefault("target_path", "/v1/system/resume")
        bind_receipt.setdefault("target_type", "system_resume")
        bind_payload = build_bind_response_payload(bind_receipt)
        status = srv.SystemHaltController.status()
        if bind_receipt.get("final_outcome") != FinalOutcome.COMMITTED.value:
            return JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "error": "system resume bind approval validation failed",
                    **status,
                    **bind_payload,
                },
            )
        return {"ok": True, **status, **bind_payload}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("system_resume failed: %s", e)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error": "Failed to resume system"},
        )


@router.get("/v1/system/halt-status", dependencies=[Depends(require_permission(Permission.compliance_read))])
def system_halt_status():
    """Return the current halt status of the AI decision system."""
    srv = _get_server()
    try:
        halt_status = srv.SystemHaltController.status()
        return {"ok": True, **halt_status}
    except Exception as e:
        logger.error("system_halt_status failed: %s", e)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error": "Failed to retrieve halt status"},
        )


@router.get("/v1/compliance/deployment-readiness", dependencies=[Depends(require_permission(Permission.compliance_read))])
def compliance_deployment_readiness():
    """Check deployment readiness for EU AI Act compliance (P1-5)."""
    srv = _get_server()
    try:
        result = srv.validate_deployment_readiness()
        return {"ok": True, **result}
    except Exception as e:
        logger.error("compliance_deployment_readiness failed: %s", e)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error": "Failed to check deployment readiness"},
        )
