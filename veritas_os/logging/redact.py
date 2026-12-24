"""TrustLog entry redaction — PII and secret masking before persistence.

This module provides deep redaction of dict-based log entries so that
sensitive values (PII, API keys, bearer tokens, secret-like strings)
are replaced with safe placeholders **before** the entry is
canonicalized, hashed, or encrypted.

Usage::

    from veritas_os.logging.redact import redact_entry

    safe = redact_entry(raw_entry)
    # safe contains no PII or secret values in any string field
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Secret / credential patterns
# ---------------------------------------------------------------------------

# API key patterns (various providers)
_RE_API_KEY = re.compile(
    r"""(?x)
    (?:
        (?:sk|pk|ak|rk)[-_][a-zA-Z0-9]{20,}            # sk-xxx, pk-xxx style
        | (?:AKIA|ASIA)[A-Z0-9]{16}                      # AWS access key ID
        | ghp_[a-zA-Z0-9]{36}                             # GitHub PAT
        | gho_[a-zA-Z0-9]{36}                             # GitHub OAuth
        | glpat-[a-zA-Z0-9\-_]{20,}                      # GitLab PAT
        | xox[bpars]-[a-zA-Z0-9\-]+                       # Slack token
        | AIza[a-zA-Z0-9_\-]{35}                          # Google API key
    )
    """,
)

# Bearer / Authorization header values
_RE_BEARER = re.compile(
    r"[Bb]earer\s+[A-Za-z0-9\-_\.]{20,}",
)

# Generic secret-like strings: long hex or base64 that look like keys/tokens
# Matches 32+ hex chars or 40+ base64-ish chars
_RE_SECRET_HEX = re.compile(r"\b[0-9a-fA-F]{40,}\b")
_RE_SECRET_B64 = re.compile(
    r"\b[A-Za-z0-9+/\-_]{40,}={0,3}\b"
)

# Key=value patterns for common secret field names
_RE_SECRET_KV = re.compile(
    r"""(?xi)
    (?:api[_-]?key|api[_-]?secret|access[_-]?token|secret[_-]?key
       |auth[_-]?token|private[_-]?key|client[_-]?secret
       |password|passwd|credential)
    \s*[=:]\s*
    \S{8,}
    """,
)

_SECRET_PLACEHOLDER = "〔REDACTED-SECRET〕"
_API_KEY_PLACEHOLDER = "〔REDACTED-API-KEY〕"
_BEARER_PLACEHOLDER = "〔REDACTED-BEARER〕"

# Fields that are part of the hash chain or structural metadata — never redact
_STRUCTURAL_FIELDS = frozenset({
    "sha256",
    "sha256_prev",
    "created_at",
    "request_id",
    "decision_id",
    "timestamp",
})

# ---------------------------------------------------------------------------
# PII redaction (delegates to core.sanitize)
# ---------------------------------------------------------------------------

try:
    from veritas_os.core.sanitize import mask_pii as _mask_pii
except (ImportError, AttributeError):
    _mask_pii = None  # type: ignore[assignment]

try:
    from veritas_os.core.sanitize import detect_pii as _detect_pii
except (ImportError, AttributeError):
    _detect_pii = None  # type: ignore[assignment]


_CLASSIFICATION_FIELD = "_data_classification"
_CLASS_PUBLIC = "public"
_CLASS_IDENTIFIER = "identifier"
_CLASS_PII = "pii"
_CLASS_SECRET = "secret"

_IDENTIFIER_FIELDS = frozenset({
    "request_id",
    "decision_id",
    "user_id",
    "session_id",
    "tenant_id",
    "trace_id",
})


def _redact_secrets(text: str) -> str:
    """Replace API keys, bearer tokens, and secret-like strings in *text*."""
    text = _RE_BEARER.sub(_BEARER_PLACEHOLDER, text)
    text = _RE_API_KEY.sub(_API_KEY_PLACEHOLDER, text)
    text = _RE_SECRET_KV.sub(
        lambda m: m.group(0).split("=")[0] + "=" + _SECRET_PLACEHOLDER
        if "=" in m.group(0)
        else m.group(0).split(":")[0] + ":" + _SECRET_PLACEHOLDER,
        text,
    )
    return text


def _redact_string(value: str) -> str:
    """Apply all redaction rules to a single string value."""
    result = _redact_secrets(value)
    if _mask_pii is not None:
        result = _mask_pii(result)
    return result


def _contains_secret(value: str) -> bool:
    """Return True when *value* matches known secret/token patterns."""
    return bool(
        _RE_BEARER.search(value)
        or _RE_API_KEY.search(value)
        or _RE_SECRET_KV.search(value)
        or _RE_SECRET_HEX.search(value)
        or _RE_SECRET_B64.search(value)
    )


def _contains_pii(value: str) -> bool:
    """Return True when PII markers are detected in *value*."""
    if _detect_pii is None:
        return False
    try:
        return len(_detect_pii(value)) > 0
    except (ValueError, TypeError):
        logger.warning("PII classification failed for trust-log field", exc_info=True)
        return False


def _classify_scalar(field_name: str, value: Any) -> str:
    """Classify a scalar value for audit metadata."""
    if field_name in _IDENTIFIER_FIELDS:
        return _CLASS_IDENTIFIER
    if not isinstance(value, str):
        return _CLASS_PUBLIC
    if _contains_secret(value):
        return _CLASS_SECRET
    if _contains_pii(value):
        return _CLASS_PII
    return _CLASS_PUBLIC


def _collect_field_classification(
    value: Any,
    *,
    path: str,
    field_map: Dict[str, str],
) -> None:
    """Collect per-field classification labels recursively."""
    if isinstance(value, dict):
        for child_key, child_value in value.items():
            child_path = f"{path}.{child_key}" if path else str(child_key)
            _collect_field_classification(
                child_value,
                path=child_path,
                field_map=field_map,
            )
        return

    if isinstance(value, list):
        for idx, item in enumerate(value):
            child_path = f"{path}[{idx}]"
            _collect_field_classification(
                item,
                path=child_path,
                field_map=field_map,
            )
        return

    field_name = path.split(".")[-1] if path else ""
    field_map[path] = _classify_scalar(field_name, value)


def _build_data_classification(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Build data-classification metadata for a TrustLog entry."""
    field_map: Dict[str, str] = {}
    for key, value in entry.items():
        if key == _CLASSIFICATION_FIELD:
            continue
        _collect_field_classification(value, path=key, field_map=field_map)

    labels = set(field_map.values())
    return {
        "schema_version": "1.0",
        "fields": field_map,
        "contains_pii": _CLASS_PII in labels,
        "contains_secret": _CLASS_SECRET in labels,
    }


def _redact_value(value: Any) -> Any:
    """Recursively redact a value (str, list, or dict)."""
    if isinstance(value, str):
        return _redact_string(value)
    if isinstance(value, dict):
        return {k: _redact_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    return value


# In-process markers for locally generated canonical v4 Bind identities.
# Origin is attached at generation, not inferred from a supplied string.
# JSON roundtrips discard both markers. Neither is an authorization
# credential or a boundary against arbitrary code in this process.
_NATIVE_UUID_V4 = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")


class _GeneratedBindUUID(str):
    """Process-local origin attached by the native UUID generator."""


class _NativeBindUUID(str):
    """Internal marker, honored only at matched native lineage positions."""


def _mark_native_bind_uuid_pair(
    entry: Dict[str, Any], payload_key: str, field_name: str,
) -> None:
    """Mark only a locally generated canonical UUID pair for preservation."""
    value = entry.get(field_name)
    payload = entry.get(payload_key)
    if (
        type(value) is _GeneratedBindUUID
        and _NATIVE_UUID_V4.fullmatch(value)
        and isinstance(payload, dict)
        and type(payload.get(field_name)) is _GeneratedBindUUID
        and payload[field_name] == value
    ):
        marked = _NativeBindUUID(value)
        entry[field_name] = marked
        payload[field_name] = marked


def _restore_native_bind_uuid_pairs(
    entry: Dict[str, Any], result: Dict[str, Any], classification: Dict[str, Any],
) -> None:
    """Restore only exact, paired, explicitly marked native lineage UUIDs."""
    kind = entry.get("kind")
    if kind == "governance.execution_intent":
        payload_key = "execution_intent"
        fields = ("execution_intent_id",)
    elif kind == "governance.bind_receipt":
        payload_key = "bind_receipt"
        fields = ("bind_receipt_id", "execution_intent_id")
    else:
        return
    payload = entry.get(payload_key)
    redacted_payload = result.get(payload_key)
    if not isinstance(payload, dict) or not isinstance(redacted_payload, dict):
        return
    for field_name in fields:
        outer = entry.get(field_name)
        inner = payload.get(field_name)
        if (
            type(outer) is _NativeBindUUID
            and type(inner) is _NativeBindUUID
            and outer == inner
            and _NATIVE_UUID_V4.fullmatch(outer)
        ):
            # Do not propagate the internal marker into persisted/readback data.
            result[field_name] = redacted_payload[field_name] = str(outer)
            classification["fields"][field_name] = _CLASS_IDENTIFIER
            classification["fields"][f"{payload_key}.{field_name}"] = _CLASS_IDENTIFIER
    labels = set(classification["fields"].values())
    classification["contains_pii"] = _CLASS_PII in labels
    classification["contains_secret"] = _CLASS_SECRET in labels


def redact_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Deep-redact a TrustLog entry dict.

    Structural fields (sha256, sha256_prev, request_id, etc.) are
    preserved as-is; all other string-bearing fields are scanned for
    PII and secrets.

    Args:
        entry: Raw log entry.

    Returns:
        A **new** dict with sensitive values replaced by placeholders.
    """
    classification = _build_data_classification(entry)
    result: Dict[str, Any] = {}
    for key, value in entry.items():
        if key in _STRUCTURAL_FIELDS or (
            key in {"decision_snapshot_sha256", "resume_publication_payload_sha256"}
            and isinstance(value, str)
            and re.fullmatch(r"[0-9a-f]{64}", value)
        ) or (
            key == "resume_publication_id"
            and isinstance(value, str)
            and re.fullmatch(r"[0-9a-f]{32}:governance\.(bind_receipt|execution_intent)", value)
        ):
            result[key] = value
        else:
            result[key] = _redact_value(value)
    _restore_native_bind_uuid_pairs(entry, result, classification)
    result[_CLASSIFICATION_FIELD] = classification
    return result


__all__ = ["redact_entry"]
