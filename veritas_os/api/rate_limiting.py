# veritas_os/api/rate_limiting.py
"""Rate bucket, nonce replay prevention, and scheduled cleanup."""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from functools import lru_cache
from typing import Dict, Optional, Tuple

from fastapi import Header, HTTPException, Request

from veritas_os.api.auth import (
    _auth_store_increment_rate_limit,
    _record_auth_reject_reason,
)

logger = logging.getLogger(__name__)


def _env_int_safe(key: str, default: int) -> int:
    raw = os.getenv(key, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


# ---- rate limit（簡易）----
_RATE_LIMIT = 60
_RATE_WINDOW = 60.0
_RATE_BUCKET_MAX = 5000
# Static partition budgets: no borrowing and no increase in the nominal
# combined quota. Each bucket retains the existing first-use fixed window.
_RATE_READ_LIMIT = 20
_RATE_GOVERNANCE_LIMIT = _RATE_LIMIT - _RATE_READ_LIMIT
_PARTITION_PREFIX = "http-partition-v2:"
_PARTITION_KDF_SALT = b"veritas:http-rate-partition:v2"
_PARTITION_KDF_ITERATIONS = 600_000
_PARTITION_KDF_CACHE_MAX = 128
_READ_ROUTES = frozenset({
    ("POST", "/v1/memory/search"),
    ("POST", "/v1/memory/get"),
    ("GET", "/v1/trust/logs"),
    ("GET", "/v1/trust/stats"),
    ("GET", "/v1/trust/{request_id}/prov"),
    ("GET", "/v1/trust/{request_id}"),
    ("GET", "/v1/trustlog/verify"),
    ("GET", "/v1/trustlog/export"),
    ("GET", "/v1/wat/events"),
    ("GET", "/v1/wat/{wat_id}"),
})
_GOVERNANCE_ROUTES = frozenset({
    ("POST", "/v1/decide"),
    ("POST", "/v1/replay/{decision_id}"),
    ("POST", "/v1/decision/replay/{decision_id}"),
    ("POST", "/v1/fuji/validate"),
    ("POST", "/v1/memory/put"),
    ("POST", "/v1/memory/erase"),
    ("POST", "/v1/trust/feedback"),
    ("POST", "/v1/wat/issue-shadow"),
    ("POST", "/v1/wat/validate-shadow"),
    ("POST", "/v1/wat/revocation/{wat_id}"),
})
_rate_bucket: Dict[str, Tuple[int, float]] = {}
_rate_lock = threading.Lock()


def _cleanup_rate_bucket_unsafe() -> None:
    """内部用: ロック取得済み前提のクリーンアップ"""
    now = time.time()
    expired_keys = [k for k, (_, start) in _rate_bucket.items() if now - start > (_RATE_WINDOW * 4)]
    for k in expired_keys:
        _rate_bucket.pop(k, None)
    # Legacy direct-helper entries retain their old bounded cleanup. Live
    # partition entries cannot be evicted by another class or new key.
    legacy = [k for k in _rate_bucket if _partition_of_key(k) is None]
    if len(legacy) > _RATE_BUCKET_MAX:
        for k in legacy[:len(legacy) - _RATE_BUCKET_MAX]:
            _rate_bucket.pop(k, None)


def _partition_of_key(key: str) -> str | None:
    for partition in ("read", "governance"):
        if key.startswith(f"{_PARTITION_PREFIX}{partition}:"):
            return partition
    return None


def _partition_capacity_available_unsafe(key: str, now: float) -> bool:
    """Called under the memory store lock; reserve capacity per class."""
    partition = _partition_of_key(key)
    if partition is None or key in _rate_bucket:
        return True
    # Expired entries are not live quotas; reclaim only the same class.
    members = [k for k in _rate_bucket if _partition_of_key(k) == partition]
    for member in members:
        if now - _rate_bucket[member][1] > _RATE_WINDOW:
            _rate_bucket.pop(member, None)
    capacity = _RATE_BUCKET_MAX // 2
    return sum(member in _rate_bucket for member in members) < capacity


def partition_for_route(method: str, route_path: str) -> str:
    """Classify only resolved route templates, never client-supplied hints."""
    identity = (method, route_path)
    if identity in _READ_ROUTES:
        return "read"
    if identity in _GOVERNANCE_ROUTES:
        return "governance"
    raise ValueError("Unclassified rate-limited route")


@lru_cache(maxsize=_PARTITION_KDF_CACHE_MAX)
def _partition_key_digest(normalized_api_key: str) -> str:
    """Deterministic, domain-separated KDF for distributed quota identifiers.

    This is not a password verifier. The public salt ensures consistent
    identifiers across workers; it is not a secret. A bounded process-local
    cache amortizes KDF cost for authenticated keys. Cache entries are never
    persisted or used to authorize requests.
    """
    return hashlib.pbkdf2_hmac(
        "sha256", normalized_api_key.encode("utf-8"), _PARTITION_KDF_SALT,
        _PARTITION_KDF_ITERATIONS, dklen=32,
    ).hex()


def partition_rate_key(api_key: str, partition: str) -> str:
    if partition not in ("read", "governance"):
        raise ValueError("Unknown rate partition")
    digest = _partition_key_digest(api_key.strip())
    return f"{_PARTITION_PREFIX}{partition}:{digest}"


def partition_rate_limit(partition: str) -> int:
    if partition == "read":
        return _RATE_READ_LIMIT
    if partition == "governance":
        return _RATE_GOVERNANCE_LIMIT
    raise ValueError("Unknown rate partition")


def enforce_partition_rate_limit(request: Request) -> bool:
    """HTTP dependency, installed after require_api_key on existing routers."""
    api_key = (request.headers.get("X-API-Key") or "").strip()
    if not api_key:
        _record_auth_reject_reason("rate_limit_missing_api_key")
        raise HTTPException(status_code=401, detail="Missing API key")
    try:
        partition = partition_for_route(
            request.method, getattr(request.scope.get("route"), "path", ""),
        )
    except ValueError as exc:
        _record_auth_reject_reason("rate_limit_unclassified_route")
        raise HTTPException(status_code=503, detail="Rate limit policy unavailable") from exc
    key = partition_rate_key(api_key, partition)
    limit = partition_rate_limit(partition)
    request.state.rate_limit_partition = partition
    request.state.rate_limit_bucket_key = key
    exceeded = _auth_store_increment_rate_limit(
        api_key=key, limit=limit, window_sec=_RATE_WINDOW,
    )
    if exceeded:
        _record_auth_reject_reason("rate_limit_exceeded")
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    return True




def _cleanup_rate_bucket() -> None:
    """★ スレッドセーフ版: ロックを取得してクリーンアップ"""
    with _rate_lock:
        _cleanup_rate_bucket_unsafe()


def enforce_rate_limit(x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    """テスト契約: X-API-Key が無いなら 401"""
    if not x_api_key:
        _record_auth_reject_reason("rate_limit_missing_api_key")
        raise HTTPException(status_code=401, detail="Missing API key")

    key = x_api_key.strip()
    exceeded = _auth_store_increment_rate_limit(
        api_key=key,
        limit=_RATE_LIMIT,
        window_sec=_RATE_WINDOW,
    )
    if exceeded:
        _record_auth_reject_reason("rate_limit_exceeded")
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    return True


# ---- Nonce store ----
_NONCE_TTL_SEC = _env_int_safe("VERITAS_NONCE_TTL_SEC", 300)
_NONCE_MAX = _env_int_safe("VERITAS_NONCE_MAX_SIZE", 5000)
_nonce_store: Dict[str, float] = {}
_nonce_lock = threading.Lock()


def _effective_nonce_max() -> int:
    """Resolve nonce-store capacity with safe lower-bound validation.

    The configured value can come from module defaults, environment variables,
    or test/runtime overrides via ``veritas_os.api.server``. Non-positive
    values would effectively disable nonce replay protection by pruning all
    entries during cleanup, so those values are rejected.
    """
    def _sanitize_nonce_max(value: object) -> int:
        if isinstance(value, int) and value > 0:
            return value
        return _NONCE_MAX if isinstance(_NONCE_MAX, int) and _NONCE_MAX > 0 else 5000

    try:
        from veritas_os.api import server as srv
        v = getattr(srv, "_NONCE_MAX", _NONCE_MAX)
        return _sanitize_nonce_max(v)
    except Exception:
        return _sanitize_nonce_max(_NONCE_MAX)


def _cleanup_nonces_unsafe() -> None:
    """Remove expired entries only; callers must hold the nonce lock.

    Unexpired entries must survive capacity pressure to prevent replay.
    New registrations enforce capacity under the same lock instead.
    """
    now = time.time()
    expired_keys = [k for k, until in _nonce_store.items() if now > until]
    for k in expired_keys:
        _nonce_store.pop(k, None)


def _cleanup_nonces() -> None:
    """★ スレッドセーフ版: ロックを取得してクリーンアップ"""
    with _nonce_lock:
        _cleanup_nonces_unsafe()


# ---- Nonce cleanup scheduler ----
_nonce_cleanup_timer: threading.Timer | None = None
_nonce_cleanup_timer_lock = threading.Lock()


def _schedule_nonce_cleanup() -> None:
    """バックグラウンドでノンスストアを定期クリーンアップする。"""
    global _nonce_cleanup_timer
    try:
        _cleanup_nonces()
    except Exception as e:
        logger.warning("nonce cleanup failed: %s", e)
    with _nonce_cleanup_timer_lock:
        if _nonce_cleanup_timer is None:
            return
        next_timer = threading.Timer(60.0, _schedule_nonce_cleanup)
        next_timer.daemon = True
        _nonce_cleanup_timer = next_timer
        next_timer.start()


def _start_nonce_cleanup_scheduler() -> None:
    """Start nonce cleanup timer once per process lifecycle."""
    global _nonce_cleanup_timer
    with _nonce_cleanup_timer_lock:
        if _nonce_cleanup_timer is not None:
            return
        _nonce_cleanup_timer = threading.Timer(60.0, _schedule_nonce_cleanup)
        _nonce_cleanup_timer.daemon = True
        _nonce_cleanup_timer.start()


def _stop_nonce_cleanup_scheduler() -> None:
    """Stop nonce cleanup timer if running."""
    global _nonce_cleanup_timer
    with _nonce_cleanup_timer_lock:
        timer = _nonce_cleanup_timer
        _nonce_cleanup_timer = None
    if timer is not None:
        timer.cancel()


# ---- Rate bucket periodic cleanup scheduler ----
_rate_cleanup_timer: threading.Timer | None = None
_rate_cleanup_timer_lock = threading.Lock()
_RATE_CLEANUP_INTERVAL = 120.0


def _schedule_rate_bucket_cleanup() -> None:
    """Periodically sweep expired rate-limit buckets in the background."""
    global _rate_cleanup_timer
    try:
        _cleanup_rate_bucket()
    except Exception as e:
        logger.warning("scheduled rate bucket cleanup failed: %s", e)
    with _rate_cleanup_timer_lock:
        if _rate_cleanup_timer is None:
            return
        next_timer = threading.Timer(_RATE_CLEANUP_INTERVAL, _schedule_rate_bucket_cleanup)
        next_timer.daemon = True
        _rate_cleanup_timer = next_timer
        next_timer.start()


def _start_rate_cleanup_scheduler() -> None:
    """Start rate bucket cleanup timer once per process lifecycle."""
    global _rate_cleanup_timer
    with _rate_cleanup_timer_lock:
        if _rate_cleanup_timer is not None:
            return
        _rate_cleanup_timer = threading.Timer(_RATE_CLEANUP_INTERVAL, _schedule_rate_bucket_cleanup)
        _rate_cleanup_timer.daemon = True
        _rate_cleanup_timer.start()


def _stop_rate_cleanup_scheduler() -> None:
    """Stop rate bucket cleanup timer if running."""
    global _rate_cleanup_timer
    with _rate_cleanup_timer_lock:
        timer = _rate_cleanup_timer
        _rate_cleanup_timer = None
    if timer is not None:
        timer.cancel()
