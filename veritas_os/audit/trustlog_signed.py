"""Signed, append-only TrustLog utilities.

This module provides cryptographic integrity and authenticity checks for
structured decision audit logs.

Design (post-compaction):
    The signed TrustLog stores a *lightweight audit summary* per decision,
    not the full decision payload.  Full payloads are persisted separately
    in ``decide_*.json`` / ``trust_log.jsonl`` (encrypted).  Each signed
    entry carries:

    - ``decision_payload``: compact summary (see :func:`build_trustlog_summary`)
    - ``payload_hash``: SHA-256 of the *compact summary* (chain-verified)
    - ``full_payload_hash``: SHA-256 of the *original full payload* so that
      an auditor can correlate the summary back to the full artifact on disk.
    - ``artifact_ref`` (optional): structured locator metadata that helps
      verifiers resolve the exact full artifact and recompute linkage hashes.

    This keeps individual JSONL lines small while preserving cryptographic
    traceability to the original data.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from contextlib import contextmanager
from functools import lru_cache
from time import perf_counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Protocol


try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX environments
    fcntl = None

from veritas_os.logging.paths import LOG_DIR
from veritas_os.audit.storage_mirror import S3ObjectLockMirror, build_storage_mirror
from veritas_os.security.hash import canonical_json_dumps, sha256_hex, sha256_of_canonical_json
from veritas_os.audit.trustlog_verify import verify_witness_ledger
from veritas_os.security.signing import (
    Signer,
    build_trustlog_signer,
    store_keypair,
)
from veritas_os.observability.metrics import (
    observe_trustlog_mirror_latency,
    observe_trustlog_sign_latency,
    record_trustlog_anchor_failure,
    record_trustlog_mirror_failure,
    record_trustlog_sign_failure,
    record_trustlog_verify_failure,
    set_trustlog_anchor_lag_seconds,
)

SIGNED_TRUSTLOG_JSONL = LOG_DIR / "trustlog.jsonl"
SIGNED_TRUSTLOG_KEYS = LOG_DIR / "keys"
PRIVATE_KEY_PATH = SIGNED_TRUSTLOG_KEYS / "trustlog_ed25519_private.key"
PUBLIC_KEY_PATH = SIGNED_TRUSTLOG_KEYS / "trustlog_ed25519_public.key"

_lock = threading.RLock()
_mirror_backend_cache: Optional[tuple[str, Any]] = None
_logger = logging.getLogger(__name__)
TRUSTLOG_SIGNER_METADATA_VERSION = "v2"
TRUSTLOG_VERIFICATION_POLICY_VERSION = "trustlog_witness_v2"


class SignedTrustLogWriteError(RuntimeError):
    """Raised when signed TrustLog append fails for expected runtime reasons."""


@lru_cache(maxsize=1)
def _warn_jsonl_trustlog_process_lock_unavailable_once() -> None:
    """Emit one warning when process-level JSONL locking is unavailable."""
    _logger.warning(
        "[security-warning] JSONL TrustLog process-level file locking is unavailable "
        "because fcntl is not available. Cross-process append serialization is not "
        "enforced for the JSONL backend on this platform; use PostgreSQL backend for "
        "production multi-worker deployments."
    )


@contextmanager
def _jsonl_trustlog_process_lock(path: Path) -> Iterator[None]:
    """Serialize JSONL append critical section across processes when available."""
    lock_path = path.with_suffix(path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_acquired = False

    with lock_path.open("a+", encoding="utf-8") as lock_file:
        try:
            if fcntl is None:
                _warn_jsonl_trustlog_process_lock_unavailable_once()
            else:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                lock_acquired = True
            yield
        finally:
            if fcntl is not None and lock_acquired:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                except OSError:
                    _logger.warning(
                        "[security-warning] Failed to release JSONL TrustLog process lock",
                        exc_info=True,
                    )


def _worm_mirror_path() -> Optional[Path]:
    """Resolve optional immutable mirror destination for TrustLog JSONL.

    The path is configured via ``VERITAS_TRUSTLOG_WORM_MIRROR_PATH`` and is
    intended to point to a WORM/object-lock mounted location managed by
    infrastructure.
    """
    mirror = os.getenv("VERITAS_TRUSTLOG_WORM_MIRROR_PATH", "").strip()
    if not mirror:
        return None
    return Path(mirror)


def _worm_hard_fail_enabled() -> bool:
    """Return whether WORM mirror failures must abort TrustLog writes.

    When the runtime posture is *secure* or *prod* and no explicit env
    var is set, the posture-derived default is used (True).
    """
    raw = os.getenv("VERITAS_TRUSTLOG_WORM_HARD_FAIL")
    if raw is not None:
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    # Fall back to posture-derived default.
    try:
        from veritas_os.core.posture import get_active_posture
        return get_active_posture().trustlog_worm_hard_fail
    except Exception:
        return False


def _transparency_log_path() -> Optional[Path]:
    """Resolve optional transparency log destination for TrustLog anchors."""
    anchor_path = os.getenv("VERITAS_TRUSTLOG_TRANSPARENCY_LOG_PATH", "").strip()
    if not anchor_path:
        return None
    return Path(anchor_path)


def _transparency_anchor_backend() -> str:
    """Resolve transparency anchor backend from environment."""
    raw = (os.getenv("VERITAS_TRUSTLOG_ANCHOR_BACKEND") or "local").strip().lower()
    if raw in {"", "local", "file"}:
        return "local"
    if raw in {"none", "noop", "no_op"}:
        return "noop"
    if raw == "tsa":
        return "tsa"
    return raw


def _transparency_required_enabled() -> bool:
    """Return whether transparency anchoring failures must abort writes.

    When the runtime posture is *secure* or *prod* and no explicit env
    var is set, the posture-derived default is used (True).
    """
    raw = os.getenv("VERITAS_TRUSTLOG_TRANSPARENCY_REQUIRED")
    if raw is not None:
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    try:
        from veritas_os.core.posture import get_active_posture
        return get_active_posture().trustlog_transparency_required
    except Exception:
        return False


def _append_line(path: Path, line: str) -> None:
    """Append a line to ``path``, creating parent directories when required.

    Uses ``fsync`` to ensure durability — matching the main TrustLog's
    write-ahead guarantee so that signed entries survive process crashes.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(line)
        file.flush()
        os.fsync(file.fileno())


def _mirror_to_worm(line: str) -> Dict[str, Any]:
    """Best-effort append using the configured mirror backend."""
    global _mirror_backend_cache
    started = perf_counter()
    try:
        mirror_backend_name = os.getenv("VERITAS_TRUSTLOG_MIRROR_BACKEND", "local").strip().lower()
        mirror_mode = os.getenv("VERITAS_TRUSTLOG_S3_MIRROR_MODE", "single_entry_objects").strip().lower()
        cache_enabled = mirror_backend_name == "s3_object_lock" and mirror_mode == "sealed_segments"
        if not cache_enabled:
            _mirror_backend_cache = None
            mirror_backend = build_storage_mirror(append_fn=_append_line)
        else:
            mirror_signature = "|".join(
                [
                    mirror_backend_name,
                    os.getenv("VERITAS_TRUSTLOG_S3_BUCKET", "").strip(),
                    os.getenv("VERITAS_TRUSTLOG_S3_PREFIX", "").strip(),
                    os.getenv("VERITAS_TRUSTLOG_S3_REGION", "").strip(),
                    os.getenv("VERITAS_TRUSTLOG_S3_OBJECT_LOCK_MODE", "").strip(),
                    os.getenv("VERITAS_TRUSTLOG_S3_RETENTION_DAYS", "").strip(),
                    mirror_mode,
                    os.getenv("VERITAS_TRUSTLOG_S3_SEGMENT_MAX_ENTRIES", "100").strip(),
                    os.getenv("VERITAS_TRUSTLOG_S3_SEGMENT_MANIFEST_HMAC_KEY", "").strip(),
                ]
            )
            if _mirror_backend_cache is None or _mirror_backend_cache[0] != mirror_signature:
                _mirror_backend_cache = (
                    mirror_signature,
                    build_storage_mirror(append_fn=_append_line),
                )
            mirror_backend = _mirror_backend_cache[1]
    except (ValueError, TypeError) as exc:
        observe_trustlog_mirror_latency("invalid", perf_counter() - started)
        record_trustlog_mirror_failure("invalid", exc.__class__.__name__)
        return {
            "configured": True,
            "ok": False,
            "backend": "invalid",
            "error": f"{exc.__class__.__name__}: {exc}",
        }

    return _observe_mirror_result(mirror_backend.append_line(line), started)


def _observe_mirror_result(result: Dict[str, Any], started: float) -> Dict[str, Any]:
    observe_trustlog_mirror_latency(result.get("backend"), perf_counter() - started)
    if not result.get("ok"):
        record_trustlog_mirror_failure(
            result.get("backend"),
            result.get("error", "unknown_error"),
        )
        _logger.warning(
            "WORM mirror write failed (backend=%s): %s",
            result.get("backend"),
            result.get("error", "unknown_error"),
        )
    return result


def _publish_resume_to_s3(line: str, publication_id: str) -> Dict[str, Any]:
    """Publish a durable resume record and observe the S3 attempt."""
    started = perf_counter()
    try:
        backend = build_storage_mirror(append_fn=_append_line)
        if not isinstance(backend, S3ObjectLockMirror):
            raise ValueError("Resume S3 mirror backend changed")
        result = backend.publish_resume_line(line, publication_id)
        if (
            result.get("ok")
            and backend.mirror_mode == "sealed_segments"
            and not result.get("segment_sealed")
        ):
            result = {**result, "ok": False, "error": "resume_s3_segment_not_sealed"}
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        result = {
            "configured": True,
            "ok": False,
            "backend": S3ObjectLockMirror.backend_name,
            "error": type(exc).__name__,
        }
    return _observe_mirror_result(result, started)


def _build_mirror_receipt(mirror_result: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize mirror backend output into a stable witness receipt shape."""
    base_keys = (
        "bucket",
        "key",
        "version_id",
        "etag",
        "retention_mode",
        "retain_until_date",
        "mode",
        "segment_id",
        "segment_object_key",
        "segment_manifest_key",
        "segment_payload_hash",
        "manifest_hash",
        "manifest_version_id",
        "manifest_etag",
        "manifest",
    )
    return {
        key: mirror_result.get(key)
        for key in base_keys
        if mirror_result.get(key) is not None
    }


def _append_transparency_anchor(entry_hash: str) -> Dict[str, Any]:
    """Best-effort append of the latest chain hash to a transparency log.

    The transparency log can be a local spool file that is shipped to an
    external append-only system by infrastructure.
    """
    backend = _transparency_anchor_backend()
    if backend == "noop":
        return {"configured": True, "ok": True, "backend": "noop", "path": None}
    if backend not in {"local", "tsa"}:
        return {
            "configured": True,
            "ok": False,
            "backend": "invalid",
            "path": None,
            "error": (
                "ValueError: Unsupported VERITAS_TRUSTLOG_ANCHOR_BACKEND. "
                "Expected 'local', 'noop', or 'tsa'."
            ),
        }

    path = _transparency_log_path()
    if path is None:
        return {"configured": False, "ok": False, "path": None}

    payload = {
        "timestamp": _utc_now_iso8601(),
        "entry_hash": entry_hash,
    }
    line = json.dumps(payload, ensure_ascii=False) + "\n"
    try:
        _append_line(path, line)
    except OSError as exc:
        _logger.warning(
            "Transparency anchor write failed (path=%s): %s: %s",
            path, exc.__class__.__name__, exc,
        )
        return {
            "configured": True,
            "ok": False,
            "path": str(path),
            "error": f"{exc.__class__.__name__}: {exc}",
        }

    return {
        "configured": True,
        "ok": True,
        "backend": "local",
        "path": str(path),
        "entry_hash": entry_hash,
    }


@dataclass(frozen=True)
class AnchorReceipt:
    """Structured transparency anchor receipt.

    This normalized model keeps TrustLog witness entries backend-agnostic
    so future integrations (RFC3161 TSA, managed timestamping APIs, etc.)
    can be introduced without changing on-disk witness schema shape.
    """

    backend: str
    status: str
    anchored_hash: str
    anchored_at: str
    receipt_id: str
    receipt_location: Optional[str]
    receipt_payload_hash: Optional[str]
    external_timestamp: Optional[str]
    details: Dict[str, Any]


class AnchorBackend(Protocol):
    """Backend contract for transparency anchoring providers."""

    backend_name: str

    def anchor(self, *, entry_hash: str, anchored_at: str) -> AnchorReceipt:
        """Anchor a TrustLog chain hash and return a structured receipt."""


class LocalTransparencySpool:
    """Local append-only transparency spool backend.

    Phase 1 backend that preserves current behavior by writing an anchor
    record to a local JSONL file.
    """

    backend_name = "local"

    def __init__(self, *, spool_path: Optional[Path]) -> None:
        self._spool_path = spool_path

    def anchor(self, *, entry_hash: str, anchored_at: str) -> AnchorReceipt:
        if self._spool_path is None:
            return AnchorReceipt(
                backend=self.backend_name,
                status="not_configured",
                anchored_hash=entry_hash,
                anchored_at=anchored_at,
                receipt_id=_uuid7(),
                receipt_location=None,
                receipt_payload_hash=None,
                external_timestamp=None,
                details={"configured": False, "ok": False},
            )
        payload = {"timestamp": anchored_at, "entry_hash": entry_hash}
        payload_line = json.dumps(payload, ensure_ascii=False) + "\n"
        _append_line(self._spool_path, payload_line)
        return AnchorReceipt(
            backend=self.backend_name,
            status="anchored",
            anchored_hash=entry_hash,
            anchored_at=anchored_at,
            receipt_id=_uuid7(),
            receipt_location=str(self._spool_path),
            receipt_payload_hash=sha256_of_canonical_json(payload),
            external_timestamp=None,
            details={
                "configured": True,
                "ok": True,
                "path": str(self._spool_path),
                "entry_hash": entry_hash,
            },
        )


class NoOpAnchor:
    """No-op anchoring backend used for local/dev or explicit disable mode."""

    backend_name = "noop"

    def anchor(self, *, entry_hash: str, anchored_at: str) -> AnchorReceipt:
        return AnchorReceipt(
            backend=self.backend_name,
            status="skipped",
            anchored_hash=entry_hash,
            anchored_at=anchored_at,
            receipt_id=_uuid7(),
            receipt_location=None,
            receipt_payload_hash=None,
            external_timestamp=None,
            details={"configured": True, "ok": True},
        )


def _build_anchor_backend() -> AnchorBackend:
    """Resolve and instantiate the configured transparency backend."""
    backend_name = _transparency_anchor_backend()
    if backend_name == "local":
        return LocalTransparencySpool(spool_path=_transparency_log_path())
    if backend_name == "noop":
        return NoOpAnchor()
    if backend_name == "tsa":
        from veritas_os.audit.anchor_backends import build_tsa_anchor_backend
        return build_tsa_anchor_backend()
    raise ValueError(
        "Unsupported VERITAS_TRUSTLOG_ANCHOR_BACKEND. "
        "Expected 'local', 'noop', or 'tsa'."
    )


def _normalize_anchor_receipt(
    *,
    receipt: AnchorReceipt,
    anchor_error: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the normalized receipt payload persisted in witness entries."""
    normalized = asdict(receipt)
    if anchor_error is not None:
        normalized["error"] = anchor_error
    return normalized


def _anchor_entry_hash(entry_hash: str) -> Dict[str, Any]:
    """Anchor a chain hash using the configured backend abstraction."""
    anchored_at = _utc_now_iso8601()
    try:
        backend = _build_anchor_backend()
        receipt = backend.anchor(entry_hash=entry_hash, anchored_at=anchored_at)
    except Exception as exc:  # noqa: BLE001
        record_trustlog_anchor_failure(_transparency_anchor_backend(), exc.__class__.__name__)
        _logger.warning(
            "Transparency anchor write failed: %s: %s",
            exc.__class__.__name__,
            exc,
        )
        return {
            "backend": _transparency_anchor_backend(),
            "status": "failed",
            "receipt": {
                "backend": _transparency_anchor_backend(),
                "status": "failed",
                "anchored_hash": entry_hash,
                "anchored_at": anchored_at,
                "receipt_id": _uuid7(),
                "receipt_location": None,
                "receipt_payload_hash": None,
                "external_timestamp": None,
                "details": {"configured": True, "ok": False},
                "error": f"{exc.__class__.__name__}: {exc}",
            },
            "configured": True,
            "ok": False,
            "path": None,
            "error": f"{exc.__class__.__name__}: {exc}",
        }

    receipt_payload = _normalize_anchor_receipt(receipt=receipt)
    details = dict(receipt.details)
    configured = bool(details.get("configured", True))
    ok = bool(details.get("ok", receipt.status in {"anchored", "skipped"}))
    if not ok:
        record_trustlog_anchor_failure(receipt.backend, details.get("error", receipt.status))

    external_ts = receipt.external_timestamp
    if external_ts:
        try:
            external_dt = datetime.fromisoformat(external_ts.replace("Z", "+00:00"))
            anchored_dt = datetime.fromisoformat(receipt.anchored_at.replace("Z", "+00:00"))
            lag_seconds = (anchored_dt - external_dt).total_seconds()
            set_trustlog_anchor_lag_seconds(receipt.backend, lag_seconds)
        except ValueError:
            set_trustlog_anchor_lag_seconds(receipt.backend, 0.0)
    else:
        set_trustlog_anchor_lag_seconds(receipt.backend, 0.0)

    return {
        "backend": receipt.backend,
        "status": receipt.status,
        "receipt": receipt_payload,
        "configured": configured,
        "ok": ok,
        "path": details.get("path"),
        "entry_hash": receipt.anchored_hash,
    }


@dataclass
class TrustLogIssue:
    """Represents a detected chain or signature integrity issue."""

    index: int
    reason: str



def _uuid7() -> str:
    """Generate a UUIDv7-compatible identifier.

    Uses 48-bit Unix epoch milliseconds and random bits per RFC 9562 layout.
    """
    unix_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    rand_a = uuid.uuid4().int & ((1 << 12) - 1)
    rand_b = uuid.uuid4().int & ((1 << 62) - 1)

    value = (unix_ms & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76
    value |= rand_a << 64
    value |= 0x2 << 62
    value |= rand_b
    return str(uuid.UUID(int=value))


def _utc_now_iso8601() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def _resolve_signer(*, ensure_local_keys: bool = False) -> Signer:
    """Resolve active TrustLog signer backend.

    Environment:
        - VERITAS_TRUSTLOG_SIGNER_BACKEND=file|aws_kms (default: file)
        - VERITAS_TRUSTLOG_KMS_KEY_ID=... (required for aws_kms)
    """
    return build_trustlog_signer(
        private_key_path=PRIVATE_KEY_PATH,
        public_key_path=PUBLIC_KEY_PATH,
        ensure_local_keys=ensure_local_keys,
    )


def _ensure_signing_keys() -> None:
    """Backward-compatible shim for tests and legacy call sites.

    Historically this module exposed ``_ensure_signing_keys`` and unit tests
    monkeypatched it. The signer abstraction now owns key bootstrap logic, but
    this shim is intentionally retained to preserve compatibility.
    """
    _resolve_signer(ensure_local_keys=True)


def _resolve_signer_for_entry(entry: Dict[str, Any]) -> Signer:
    """Resolve signer for a persisted TrustLog entry.

    The signer is selected from entry metadata first so mixed-backend
    historical logs remain verifiable after backend migrations.
    """
    signer_meta = entry.get("signer_metadata")
    signer_type = str(entry.get("signer_type", "")).strip().lower()
    signer_key_id = str(entry.get("signer_key_id", "")).strip()
    if isinstance(signer_meta, dict):
        signer_type = str(signer_meta.get("signer_type", signer_type)).strip().lower()
        signer_key_id = str(signer_meta.get("signer_key_id", signer_key_id)).strip()
    if signer_type:
        return build_trustlog_signer(
            private_key_path=PRIVATE_KEY_PATH,
            public_key_path=PUBLIC_KEY_PATH,
            backend=signer_type,
            kms_key_id=signer_key_id or None,
        )
    return _resolve_signer()


def _build_signer_metadata(signer: Signer, *, signed_at: str) -> Dict[str, Any]:
    """Build normalized signer metadata for long-term witness verification.

    Normalization rules:
        - ``signer_key_version`` may be ``unknown`` for backends like AWS KMS
          that do not expose per-sign operation key versions.
        - ``public_key_fingerprint`` can be ``None`` when a backend cannot
          provide a public key during write-time.
    """
    signer_key_version_fn = getattr(signer, "signer_key_version", None)
    signature_algorithm_fn = getattr(signer, "signature_algorithm", None)
    public_key_fingerprint_fn = getattr(signer, "public_key_fingerprint", None)

    signer_key_version = (
        signer_key_version_fn()
        if callable(signer_key_version_fn)
        else "unknown"
    )
    signature_algorithm = (
        signature_algorithm_fn()
        if callable(signature_algorithm_fn)
        else "unknown"
    )
    public_key_fp = (
        public_key_fingerprint_fn()
        if callable(public_key_fingerprint_fn)
        else None
    )
    return {
        "metadata_version": TRUSTLOG_SIGNER_METADATA_VERSION,
        "signer_type": signer.signer_type,
        "signer_key_id": signer.signer_key_id(),
        "signer_key_version": signer_key_version,
        "signature_algorithm": signature_algorithm,
        "public_key_fingerprint": public_key_fp,
        "signed_at": signed_at,
        "verification_policy_version": TRUSTLOG_VERIFICATION_POLICY_VERSION,
        "key_version_normalized": signer_key_version == "unknown",
        "fingerprint_missing": public_key_fp is None,
    }


def _entry_chain_hash(entry: Dict[str, Any]) -> str:
    return sha256_hex(canonical_json_dumps(entry))


def _read_last_entry(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """最終エントリのみを読み取る（O(1) に近い性能）。"""
    path = path or SIGNED_TRUSTLOG_JSONL
    if not path.exists():
        return None
    chunk_size = 65536
    with path.open("rb") as f:
        f.seek(0, 2)
        file_size = f.tell()
        if file_size == 0:
            return None
        pos = file_size
        buf = b""
        while pos > 0:
            read_size = min(chunk_size, pos)
            pos -= read_size
            f.seek(pos)
            buf = f.read(read_size) + buf
            lines = buf.splitlines()
            # 末尾から非空行を探す
            for raw in reversed(lines):
                raw = raw.strip()
                if raw:
                    try:
                        return json.loads(raw.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        _logger.warning(
                            "Skipping corrupt trailing entry in signed TrustLog at %s",
                            path,
                        )
                        continue
            # まだ非空行が見つからなければ、さらに読み戻す
    return None


def _read_all_entries(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    path = path or SIGNED_TRUSTLOG_JSONL
    if not path.exists():
        return []

    entries: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as file:
        for line_no, line in enumerate(file, 1):
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError as exc:
                _logger.warning(
                    "Skipping corrupt TrustLog entry at %s line %d: %s",
                    path,
                    line_no,
                    exc,
                )
    return entries


# ---------------------------------------------------------------------------
# TrustLog payload compaction
# ---------------------------------------------------------------------------

#: Maximum allowed size (bytes) for a single serialized TrustLog entry line.
#: Entries exceeding this threshold trigger an ``_OVERSIZED_MARKER`` warning
#: in the logged payload so that operators can investigate without silent
#: data loss.
MAX_ENTRY_LINE_BYTES: int = 32_768  # 32 KiB — generous for a summary line

_OVERSIZED_MARKER = "__trustlog_oversized__"

#: Allowlist of top-level keys that are copied verbatim from the full
#: decision payload into the TrustLog summary.  Anything not listed here
#: is dropped.  This is deliberately conservative — add keys only when
#: they are essential for audit-chain verification or operational triage.
_SUMMARY_ALLOWLIST: frozenset[str] = frozenset({
    # Identity & linkage
    "request_id",
    "decision_snapshot_sha256",
    "created_at",
    "decision_id",
    "context_user_id",
    # Hash-chain fields (set by append_trust_log before reaching here)
    "sha256",
    "sha256_prev",
    # Decision outcome
    "decision_status",
    "chosen_title",
    "rejection_reason",
    # Risk & scoring
    "telos_score",
    "gate_risk",
    "gate_total",
    "gate_status",
    # Policy
    "fast_mode",
    "plan_steps",
    "mem_hits",
    "web_hits",
    # Critique
    "critique_ok",
    "critique_mode",
    "critique_reason",
    # RBAC denial audit fields (scalar-only, no secrets)
    "event_type",
    "actor_role",
    "requested_permission",
    "endpoint",
    "method",
    "reason_code",
    "trace_id",
    "audit_schema_version",
    "ts",
})

#: Keys inside the full payload whose *scalar* value is extracted for the
#: summary even though the parent object is excluded.  Format:
#: ``(dotted_path, summary_key)``.
_NESTED_SCALAR_EXTRACTS: tuple[tuple[str, str], ...] = (
    ("fuji.status", "fuji_status"),
    ("fuji.risk", "fuji_risk"),
    ("chosen.title", "chosen_title"),
)


def _deep_get(d: Dict[str, Any], dotted: str) -> Any:
    """Resolve a dotted key path against nested dicts, returning *None* on miss."""
    parts = dotted.split(".")
    cur: Any = d
    for p in parts:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
    return cur


def build_trustlog_summary(full_payload: Dict[str, Any]) -> Dict[str, Any]:
    """Build a compact audit summary from a full decision payload.

    The summary uses an **allowlist** approach: only keys in
    ``_SUMMARY_ALLOWLIST`` are kept.  A handful of nested scalars (e.g.
    ``fuji.status``) are promoted to top-level keys so that the summary
    remains flat and small.

    The caller is responsible for computing ``full_payload_hash`` on the
    *original* payload and attaching it to the signed entry separately.

    Returns:
        A new dict suitable for ``decision_payload`` in the signed TrustLog.
    """
    summary: Dict[str, Any] = {}

    # 1. Copy allowlisted top-level scalars
    for key in _SUMMARY_ALLOWLIST:
        if key in full_payload:
            summary[key] = full_payload[key]

    # 2. Extract selected nested scalars
    for dotted, target_key in _NESTED_SCALAR_EXTRACTS:
        if target_key not in summary:
            val = _deep_get(full_payload, dotted)
            if val is not None:
                summary[target_key] = val

    # 3. Ensure chosen_title from chosen dict if not already present
    if "chosen_title" not in summary and isinstance(full_payload.get("chosen"), dict):
        summary["chosen_title"] = full_payload["chosen"].get("title")

    return summary


def _enforce_entry_size(
    entry: Dict[str, Any],
    signer: Optional[Signer] = None,
) -> Dict[str, Any]:
    """Ensure the serialized entry does not exceed ``MAX_ENTRY_LINE_BYTES``.

    If the entry is oversized, the ``decision_payload`` is replaced with
    a minimal stub that preserves the ``request_id`` and an explicit
    ``__trustlog_oversized__`` marker so the anomaly is auditable.

    When the entry is oversized, the ``payload_hash`` and ``signature``
    are recalculated against the stub so that :func:`verify_trustlog_chain`
    can still validate the on-disk entry without false-positive mismatches.
    The ``original_payload_hash`` field in the stub preserves the link to
    the original compact summary.

    Returns:
        The (possibly replaced) entry dict.
    """
    active_signer = signer if signer is not None else _resolve_signer(ensure_local_keys=True)
    line = json.dumps(entry, ensure_ascii=False)
    if len(line.encode("utf-8")) <= MAX_ENTRY_LINE_BYTES:
        return entry

    _logger.warning(
        "Signed TrustLog entry exceeds %d bytes (%d actual); "
        "replacing decision_payload with oversized stub for request_id=%s",
        MAX_ENTRY_LINE_BYTES,
        len(line.encode("utf-8")),
        (entry.get("decision_payload") or {}).get("request_id", "?"),
    )

    stub_payload: Dict[str, Any] = {
        "request_id": (entry.get("decision_payload") or {}).get("request_id"),
        _OVERSIZED_MARKER: True,
        "original_payload_hash": entry.get("payload_hash"),
    }
    entry = dict(entry)
    entry["decision_payload"] = stub_payload

    # Recalculate payload_hash and signature so verify_trustlog_chain
    # can validate the on-disk entry without false-positive mismatches.
    entry["payload_hash"] = sha256_of_canonical_json(stub_payload)
    try:
        entry["signature"] = active_signer.sign_payload_hash(entry["payload_hash"])
    except Exception:
        _logger.warning(
            "Failed to re-sign oversized stub entry; signature will be stale",
            exc_info=True,
        )

    return entry




def _build_artifact_reference(decision_payload: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """Build structured artifact linkage metadata for full-ledger payloads.

    Newer witness entries can carry this manifest so verifiers resolve the
    exact encrypted full-ledger row and recompute ``full_payload_hash`` from
    canonical JSON content.

    Returns ``None`` for legacy/custom call sites where no stable locator is
    available (for example direct tests that call ``append_signed_decision``
    without trust-log ``sha256`` fields).
    """
    full_sha = decision_payload.get("sha256")
    if not isinstance(full_sha, str) or not full_sha.strip():
        return None
    locator = f"sha256:{full_sha.strip()}"

    return {
        "artifact_ref": "trustlog_full_payload",
        "artifact_type": "trust_log_entry",
        "artifact_storage_backend": "trustlog_full_ledger",
        "artifact_locator": locator,
        "artifact_hash_algorithm": "sha256_canonical_json",
    }

def local_worm_mirror_required() -> bool:
    """Return whether the configured local mirror must accept the publication."""
    return (
        os.getenv("VERITAS_TRUSTLOG_MIRROR_BACKEND", "local").strip().lower() == "local"
        and _worm_mirror_path() is not None
        and _worm_hard_fail_enabled()
    )


def resume_s3_mirror_required() -> bool:
    """Return whether resume audit must acknowledge delivery to S3."""
    return os.getenv("VERITAS_TRUSTLOG_MIRROR_BACKEND", "local").strip().lower() == "s3_object_lock"


def _sync_required_local_mirror() -> Dict[str, Any]:
    """Append the missing suffix of the signed ledger while its lock is held."""
    path = _worm_mirror_path()
    if path is None:
        raise SignedTrustLogWriteError("worm_mirror_not_configured")

    result = {"configured": True, "ok": True, "backend": "local", "path": str(path)}
    with SIGNED_TRUSTLOG_JSONL.open("rb") as ledger:
        try:
            mirror = path.open("rb")
        except FileNotFoundError:
            mirror = None
        except OSError as exc:
            raise SignedTrustLogWriteError("worm_mirror_write_failed") from exc
        if mirror is not None:
            try:
                with mirror:
                    mirror_stat = os.fstat(mirror.fileno())
                    if os.path.samestat(os.fstat(ledger.fileno()), mirror_stat):
                        raise SignedTrustLogWriteError("worm_mirror_overlaps_signed_ledger")
                    for mirrored_line in mirror:
                        signed_line = ledger.readline()
                        if signed_line.endswith(b"\n") and signed_line == mirrored_line:
                            continue
                        if (
                            mirrored_line.endswith(b"\n")
                            or not signed_line.endswith(b"\n")
                            or not signed_line.startswith(mirrored_line)
                        ):
                            raise SignedTrustLogWriteError("worm_mirror_prefix_mismatch")
                        # A partial last line can be completed by appending its missing bytes.
                        with os.fdopen(os.open(path, os.O_WRONLY | os.O_APPEND), "ab") as repair:
                            repair_stat = os.fstat(repair.fileno())
                            if (
                                not os.path.samestat(mirror_stat, repair_stat)
                                or mirror_stat.st_size != repair_stat.st_size
                            ):
                                raise SignedTrustLogWriteError("worm_mirror_changed")
                            repair.write(signed_line[len(mirrored_line):])
                            repair.flush()
                            os.fsync(repair.fileno())
                        break
                    os.fsync(mirror.fileno())
            except OSError as exc:
                raise SignedTrustLogWriteError("worm_mirror_write_failed") from exc

        for line in ledger:
            if not line.endswith(b"\n"):
                raise SignedTrustLogWriteError("signed_trustlog_incomplete_line")
            if not _mirror_to_worm(line.decode("utf-8"))["ok"]:
                raise SignedTrustLogWriteError("worm_mirror_write_failed")
    return result


def append_signed_decision(
    decision_payload: Dict[str, Any],
    *,
    enable_artifact_ref: bool = False,
    retry_local_mirror: bool = False,
    resume_s3_publication_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Append a signed decision entry to append-only TrustLog JSONL.

    Since the compaction redesign, ``decision_payload`` written to disk is
    the *compact summary* produced by :func:`build_trustlog_summary`.  The
    full payload hash is stored in ``full_payload_hash`` for cross-reference.

    Args:
        decision_payload: Full payload object from the decision pipeline.
        enable_artifact_ref: When ``True``, attach structured ``artifact_ref``
            metadata if a stable full-ledger locator is available. This is
            enabled by the full TrustLog integration path.
        retry_local_mirror: Reuse the signed record for the same full payload and
            ensure it is included in the configured local mirror in ledger order.
        resume_s3_publication_id: Publish the retained record to S3 under this stable ID.

    Raises:
        SignedTrustLogWriteError: If signing/write fails due to expected
            runtime errors (filesystem, serialization, or value issues).
    """
    ordered_local_mirror = retry_local_mirror or local_worm_mirror_required()
    try:
        with _lock:
            # Reuse the durable signed bytes on retry, even if the signer is unavailable.
            full_payload_hash = sha256_of_canonical_json(decision_payload)
            with _jsonl_trustlog_process_lock(SIGNED_TRUSTLOG_JSONL):
                existing = None
                if retry_local_mirror or resume_s3_publication_id is not None:
                    existing = next(
                        (saved for saved in _read_all_entries()
                         if saved.get("full_payload_hash") == full_payload_hash),
                        None,
                    )
                if existing is None:
                    signer = _resolve_signer(ensure_local_keys=True)

                    compact_payload = build_trustlog_summary(decision_payload)

                    payload_hash = sha256_of_canonical_json(compact_payload)
                    sign_started = perf_counter()
                    try:
                        signature = signer.sign_payload_hash(payload_hash)
                    except Exception as exc:
                        record_trustlog_sign_failure(signer.signer_type, exc.__class__.__name__)
                        raise
                    observe_trustlog_sign_latency(signer.signer_type, perf_counter() - sign_started)
                    signed_at = _utc_now_iso8601()
                    signer_metadata = _build_signer_metadata(signer, signed_at=signed_at)

                    entry = {
                        "decision_id": _uuid7(),
                        "timestamp": signed_at,
                        "previous_hash": None,
                        "decision_payload": compact_payload,
                        "payload_hash": payload_hash,
                        "full_payload_hash": full_payload_hash,
                        "signature": signature,
                        "signer_type": signer.signer_type,
                        "signer_key_id": signer.signer_key_id(),
                        "signer_metadata": signer_metadata,
                    }
                    if enable_artifact_ref:
                        artifact_ref = _build_artifact_reference(decision_payload)
                        if artifact_ref is not None:
                            entry["artifact_ref"] = artifact_ref
                    last_entry = _read_last_entry(SIGNED_TRUSTLOG_JSONL)
                    entry["previous_hash"] = _entry_chain_hash(last_entry) if last_entry else None
                    entry = _enforce_entry_size(entry, signer)
                    persisted_entry = json.loads(json.dumps(entry, ensure_ascii=False))
                else:
                    with SIGNED_TRUSTLOG_JSONL.open("rb") as stream:
                        os.fsync(stream.fileno())
                    persisted_entry = existing
                    entry = dict(existing)
                line = json.dumps(persisted_entry, ensure_ascii=False) + "\n"
                if existing is None:
                    _append_line(SIGNED_TRUSTLOG_JSONL, line)
                if ordered_local_mirror:
                    mirror = _sync_required_local_mirror()

            entry_hash_for_anchor = _entry_chain_hash(persisted_entry)
            if resume_s3_publication_id is not None:
                mirror = _publish_resume_to_s3(line, resume_s3_publication_id)
                if not mirror.get("ok"):
                    raise SignedTrustLogWriteError("resume_s3_mirror_write_failed")
            elif not ordered_local_mirror:
                mirror = _mirror_to_worm(line)
            if _worm_hard_fail_enabled() and mirror.get("configured") and not mirror.get("ok"):
                raise SignedTrustLogWriteError("worm_mirror_write_failed")
            entry["worm_mirror"] = mirror
            entry["mirror_backend"] = mirror.get("backend")
            entry["mirror_receipt"] = _build_mirror_receipt(mirror) if mirror.get("ok") else None

            transparency_anchor = _anchor_entry_hash(entry_hash_for_anchor)
            if (
                _transparency_required_enabled()
                and transparency_anchor.get("configured")
                and not transparency_anchor.get("ok")
            ):
                raise SignedTrustLogWriteError("transparency_anchor_write_failed")
            entry["transparency_anchor"] = transparency_anchor
            entry["anchor_backend"] = transparency_anchor.get("backend")
            entry["anchor_status"] = transparency_anchor.get("status")
            entry["anchor_receipt"] = transparency_anchor.get("receipt")

        return entry
    except (
        OSError,
        ValueError,
        TypeError,
        json.JSONDecodeError,
    ) as exc:
        raise SignedTrustLogWriteError("signed trust log append failed") from exc


def verify_signature(entry: Dict[str, Any]) -> bool:
    """Verify signature validity of one TrustLog entry."""
    required = {"payload_hash", "signature"}
    if not required.issubset(entry):
        return False
    try:
        signer = _resolve_signer_for_entry(entry)
        return signer.verify_payload_signature(
            payload_hash=str(entry["payload_hash"]),
            signature_b64=str(entry["signature"]),
        )
    except Exception:  # noqa: BLE001
        # Malformed signatures (bad base64, wrong length, etc.) are treated
        # as verification failures rather than propagating as crashes.
        return False


def verify_trustlog_chain(
    path: Optional[Path] = None, *, target_payload_hash: Optional[str] = None,
) -> Dict[str, Any]:
    """Verify the full signed TrustLog chain and per-entry signatures.

    The response includes optional WORM mirror status and key metadata when
    available, so operators can schedule this function as a periodic integrity
    job and alert on any drift.
    """
    entries = _read_all_entries(path)
    witness_result = verify_witness_ledger(entries=entries, verify_signature_fn=verify_signature)
    if not witness_result["ok"]:
        record_trustlog_verify_failure("witness", "verification_failed")

    selected_mirror_backend = os.getenv("VERITAS_TRUSTLOG_MIRROR_BACKEND", "local").strip().lower()
    worm_path = _worm_mirror_path() if selected_mirror_backend == "local" else None
    s3_bucket = os.getenv("VERITAS_TRUSTLOG_S3_BUCKET", "").strip()
    mirror_configured = worm_path is not None if selected_mirror_backend == "local" else bool(s3_bucket)
    worm_status: Dict[str, Any] = {
        "backend": selected_mirror_backend or "local",
        "configured": mirror_configured,
        "hard_fail": _worm_hard_fail_enabled(),
    }
    if worm_path is not None:
        worm_status.update({
            "path": str(worm_path),
            "exists": worm_path.exists(),
            "entries": len(_read_all_entries(worm_path)) if worm_path.exists() else 0,
        })

    transparency_path = _transparency_log_path()
    transparency_status: Dict[str, Any] = {
        "backend": _transparency_anchor_backend(),
        "configured": transparency_path is not None,
        "required": _transparency_required_enabled(),
    }
    if transparency_path is not None:
        transparency_status.update({
            "path": str(transparency_path),
            "exists": transparency_path.exists(),
        })

    key_meta: Dict[str, Any] = {
        "public_key_present": PUBLIC_KEY_PATH.exists(),
    }
    try:
        signer = _resolve_signer()
        key_meta["signer_type"] = signer.signer_type
        key_meta["signer_key_id"] = signer.signer_key_id()
    except Exception:
        _logger.warning("Could not resolve TrustLog signer metadata", exc_info=True)

    issues = [
        {"index": err["index"], "reason": err["reason"]}
        for err in witness_result["detailed_errors"]
    ]

    result = {
        "ok": witness_result["ok"],
        "entries_checked": witness_result["total_entries"],
        "issues": issues,
        "worm_mirror": worm_status,
        "transparency_anchor": transparency_status,
        "key_management": key_meta,
        "summary": {
            "total_entries": witness_result["total_entries"],
            "valid_entries": witness_result["valid_entries"],
            "invalid_entries": witness_result["invalid_entries"],
            "chain_ok": witness_result["chain_ok"],
            "signature_ok": witness_result["signature_ok"],
            "linkage_ok": witness_result["linkage_ok"],
            "mirror_ok": witness_result["mirror_ok"],
            "mirror_verification": witness_result["mirror_verification"],
            "last_hash": witness_result["last_hash"],
            "detailed_errors": witness_result["detailed_errors"],
        },
    }
    if target_payload_hash is not None:
        result["target_payload_verified"] = witness_result["ok"] and any(
            entry.get("payload_hash") == target_payload_hash
            or (
                isinstance(entry.get("decision_payload"), dict)
                and entry["decision_payload"].get("decision_snapshot_sha256") == target_payload_hash
            )
            for entry in entries
        )
    return result


def detect_tampering(path: Optional[Path] = None) -> Dict[str, Any]:
    """Detect any tampering signs in the signed TrustLog chain."""
    result = verify_trustlog_chain(path=path)
    return {
        "tampered": not result["ok"],
        "entries_checked": result["entries_checked"],
        "issues": result["issues"],
    }


def export_signed_trustlog(path: Optional[Path] = None) -> Dict[str, Any]:
    """Export all signed TrustLog entries and public verification metadata."""
    entries = _read_all_entries(path)
    return {
        "entries": entries,
        "count": len(entries),
        "public_key_path": str(PUBLIC_KEY_PATH),
    }
