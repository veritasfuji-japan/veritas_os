"""RCEC-06C2D2A: proposed offline historical authority-status wire contract.

This is a synthetic, source-specific signed-statement format, NOT an existing
authority provider protocol. The independent pins and historical source truth
are prerequisites, not established by this verifier. Snapshot bytes are opaque.
No native proof, live checker adapter, registry, current clock, I/O or permission.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
import hmac
import json
import re

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.security.hash import canonical_json_dumps, sha256_hex

_FORMAT = "veritas.rcec-historical-authority-revocation/v1"
_DOMAIN = b"veritas.rcec-historical-authority-revocation/v1\x00"
_MAX_RESPONSE = 32 * 1024
_MAX_SNAPSHOT = 2 * 1024 * 1024
_MAX_AGE_SECONDS = 86400


class RCECHistoricalStatusError(ValueError):
    """Sanitized historical comparison refusal."""


@dataclass(frozen=True)
class RCECHistoricalStatusQuery:
    """Independently expected operation/phase/source binding.

    No final authorization hash: issuance status is an input to its formation.
    The later capture contract must bind the query to the resulting authorization.
    """

    deployment_id: str
    phase: str
    request_id: str
    subject_id: str
    authority_artifact_sha256: str
    execution_intent_hash: str
    bind_context_hash: str
    as_of: str
    source_identity: str
    source_version: str
    source_revision: str
    source_policy_sha256: str
    source_epoch: int
    source_snapshot_sha256: str


@dataclass(frozen=True)
class RCECHistoricalStatusPin:
    query: RCECHistoricalStatusQuery
    response_sha256: str
    source_public_key: bytes
    max_age_seconds: int


@dataclass(frozen=True)
class RCECHistoricalStatusObservation:
    """Diagnostic statement match only; cannot be used as native checker result."""

    phase: str
    request_id: str
    subject_id: str
    as_of: str
    checked_at: str
    response_sha256: str
    snapshot_sha256: str
    reason: str


def _hex(value, length=64):
    return type(value) is str and re.fullmatch(f"[0-9a-f]{{{length}}}", value) is not None


def _id(value):
    return type(value) is str and re.fullmatch(r"[!-~]{1,512}", value) is not None


def _time(value, *, utc=False):
    if type(value) is not str:
        raise ValueError("time type")
    parsed = datetime.fromisoformat(value)
    if (parsed.utcoffset() is None or parsed.isoformat() != value
            or (utc and parsed.utcoffset() != timedelta(0))):
        raise ValueError("time encoding")
    return parsed


def _canonical(value):
    return canonical_json_dumps(value).encode("utf-8")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _number(_):
    raise ValueError("non-integer number")


def _query_dict(query):
    if type(query) is not RCECHistoricalStatusQuery:
        raise ValueError("query type")
    data = {field.name: getattr(query, field.name) for field in fields(RCECHistoricalStatusQuery)}
    if (
        any(not _id(data[k]) for k in (
            "deployment_id", "request_id", "subject_id", "source_identity", "source_version"
        ))
        or type(query.phase) is not str
        or query.phase not in ("ISSUANCE", "CONSUMPTION")
        or any(not _hex(data[k]) for k in (
            "authority_artifact_sha256", "execution_intent_hash", "bind_context_hash",
            "source_policy_sha256", "source_snapshot_sha256"
        ))
        or not _hex(query.source_revision, 40)
        or type(query.source_epoch) is not int
        or not 1 <= query.source_epoch <= 2**63 - 1
    ):
        raise ValueError("query fields")
    _time(query.as_of, utc=True)
    return data


def _validate_pin(pin):
    if (
        type(pin) is not RCECHistoricalStatusPin
        or not _hex(pin.response_sha256)
        or type(pin.source_public_key) is not bytes
        or len(pin.source_public_key) != 32
        or type(pin.max_age_seconds) is not int
        or not 1 <= pin.max_age_seconds <= _MAX_AGE_SECONDS
    ):
        raise ValueError("pin fields")
    return _query_dict(pin.query)


def verify_historical_authority_status_statement(
    raw: bytes, *, snapshot: bytes, pin: RCECHistoricalStatusPin,
) -> RCECHistoricalStatusObservation:
    """Verify one pinned statement and snapshot byte binding, never source truth."""
    try:
        expected = _validate_pin(pin)
    except Exception:
        raise RCECHistoricalStatusError("RCEC_HIST_STATUS_PIN_INVALID") from None
    try:
        if (type(raw) is not bytes or not 0 < len(raw) <= _MAX_RESPONSE
                or type(snapshot) is not bytes or not 0 < len(snapshot) <= _MAX_SNAPSHOT):
            raise ValueError("size or type")
        if not hmac.compare_digest(sha256_hex(raw), pin.response_sha256):
            raise RCECHistoricalStatusError("RCEC_HIST_STATUS_RESPONSE_PIN_MISMATCH")
        if not hmac.compare_digest(sha256_hex(snapshot), pin.query.source_snapshot_sha256):
            raise RCECHistoricalStatusError("RCEC_HIST_STATUS_SNAPSHOT_MISMATCH")
        envelope = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                              parse_float=_number, parse_constant=_number)
        if (type(envelope) is not dict or set(envelope) != {"payload", "signature_ed25519"}
                or not _hex(envelope["signature_ed25519"], 128)
                or _canonical(envelope) != raw):
            raise ValueError("envelope")
        payload = envelope["payload"]
        if (type(payload) is not dict
                or set(payload) != {"format_version", "query", "source_key_sha256", "status"}
                or payload["format_version"] != _FORMAT
                or payload["source_key_sha256"] != sha256_hex(pin.source_public_key)
                or type(payload["query"]) is not dict
                or _canonical(payload["query"]) != _canonical(expected)):
            raise RCECHistoricalStatusError("RCEC_HIST_STATUS_BINDING_MISMATCH")
    except RCECHistoricalStatusError:
        raise
    except Exception:
        raise RCECHistoricalStatusError("RCEC_HIST_STATUS_ENCODING_INVALID") from None
    try:
        Ed25519PublicKey.from_public_bytes(pin.source_public_key).verify(
            bytes.fromhex(envelope["signature_ed25519"]), _DOMAIN + _canonical(payload)
        )
    except Exception:
        raise RCECHistoricalStatusError("RCEC_HIST_STATUS_SIGNATURE_INVALID") from None
    try:
        status = payload["status"]
        if (type(status) is not dict
                or set(status) != {"checked", "revoked", "checked_at", "valid_until", "reason"}
                or status["checked"] is not True or status["revoked"] is not False
                or type(status["reason"]) is not str
                or not 0 < len(status["reason"]) <= 512
                or not status["reason"].strip()):
            raise ValueError("status")
        as_of = _time(pin.query.as_of, utc=True)
        checked = _time(status["checked_at"])
        end = _time(status["valid_until"])
        if not checked <= as_of < end or as_of - checked > timedelta(seconds=pin.max_age_seconds):
            raise ValueError("stale or invalid window")
    except Exception:
        raise RCECHistoricalStatusError("RCEC_HIST_STATUS_UNESTABLISHED") from None
    return RCECHistoricalStatusObservation(
        phase=pin.query.phase, request_id=pin.query.request_id, subject_id=pin.query.subject_id,
        as_of=pin.query.as_of, checked_at=status["checked_at"],
        response_sha256=pin.response_sha256, snapshot_sha256=pin.query.source_snapshot_sha256,
        reason=status["reason"],
    )


def compare_historical_authority_status_pair(
    issuance_raw: bytes, consumption_raw: bytes, *,
    issuance_snapshot: bytes, consumption_snapshot: bytes,
    issuance_pin: RCECHistoricalStatusPin, consumption_pin: RCECHistoricalStatusPin,
) -> tuple[RCECHistoricalStatusObservation, RCECHistoricalStatusObservation]:
    """Two explicit historical observations; no current status or reconstructed proof."""
    try:
        _validate_pin(issuance_pin)
        _validate_pin(consumption_pin)
        a, b = issuance_pin.query, consumption_pin.query
        if (
            a.phase != "ISSUANCE" or b.phase != "CONSUMPTION"
            or a.request_id == b.request_id
            or issuance_pin.response_sha256 == consumption_pin.response_sha256
            or _time(a.as_of, utc=True) > _time(b.as_of, utc=True)
            or any(getattr(a, k) != getattr(b, k) for k in (
                "deployment_id", "subject_id", "authority_artifact_sha256",
                "execution_intent_hash", "bind_context_hash"
            ))
        ):
            raise ValueError("phase or operation mismatch")
    except Exception:
        raise RCECHistoricalStatusError("RCEC_HIST_STATUS_PAIR_INVALID") from None
    return (
        verify_historical_authority_status_statement(
            issuance_raw, snapshot=issuance_snapshot, pin=issuance_pin,
        ),
        verify_historical_authority_status_statement(
            consumption_raw, snapshot=consumption_snapshot, pin=consumption_pin,
        ),
    )
