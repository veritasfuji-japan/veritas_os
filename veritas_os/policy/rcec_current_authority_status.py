"""RCEC-06C3C: isolated signed current authority-status fixture contract.

No provider enrollment, authenticated clock acquisition, replay store, native
checker adapter, fencing, permission or effect. Expected query, key and timing
transcript are independently supplied prerequisites, not established here.
A diagnostic match is always HOLD; the source material is opaque.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
import hmac
import json
import re

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.policy.required_control_clock import (
    RCECClockSample, RCECValidityWindow, observe_rcec_clock_window,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex

_FORMAT = "veritas.rcec-current-authority-revocation/v1"
_DOMAIN = b"veritas.rcec-current-authority-revocation/v1\x00"
_MAX_RESPONSE = 32 * 1024
_MAX_MATERIAL = 2 * 1024 * 1024
# Fixture policy ceiling, not a production SLA.
_MAX_AGE_SECONDS = 300


class RCECCurrentAuthorityStatusError(ValueError):
    """Sanitized fixture verification refusal."""


@dataclass(frozen=True)
class RCECCurrentAuthorityQuery:
    deployment_id: str
    authorization_id: str
    authorization_sha256: str
    execution_intent_id: str
    execution_intent_hash: str
    bind_context_hash: str
    idempotency_key: str
    route_id: str
    profile_id: str
    policy_epoch: int
    subject_id: str
    authority_artifact_sha256: str
    request_id: str
    challenge: str
    source_identity: str
    source_version: str
    source_policy_sha256: str
    source_epoch: int
    source_key_sha256: str
    source_material_sha256: str
    as_of: str


@dataclass(frozen=True)
class RCECCurrentAuthorityPin:
    query: RCECCurrentAuthorityQuery
    source_public_key: bytes
    max_age_seconds: int


@dataclass(frozen=True)
class RCECCurrentAuthorityObservation:
    """Diagnostic only; not a native revocation verification result."""

    request_id: str
    subject_id: str
    response_sha256: str
    observed_at: str
    valid_until: str
    disposition: str = "HOLD"


def _hex(value, length=64):
    return type(value) is str and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


def _id(value):
    return type(value) is str and re.fullmatch(r"[!-~]{1,512}", value) is not None


def _utc(value):
    if type(value) is not str:
        raise ValueError("time type")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise ValueError("UTC encoding")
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


def _expected(pin):
    if (
        type(pin) is not RCECCurrentAuthorityPin
        or type(pin.query) is not RCECCurrentAuthorityQuery
        or type(pin.source_public_key) is not bytes
        or len(pin.source_public_key) != 32
        or type(pin.max_age_seconds) is not int
        or not 1 <= pin.max_age_seconds <= _MAX_AGE_SECONDS
    ):
        raise ValueError("pin")
    query = {f.name: getattr(pin.query, f.name) for f in fields(RCECCurrentAuthorityQuery)}
    hashes = {
        "authorization_sha256", "execution_intent_hash", "bind_context_hash",
        "authority_artifact_sha256", "source_policy_sha256", "source_key_sha256",
        "source_material_sha256", "challenge",
    }
    epochs = {"policy_epoch", "source_epoch"}
    if (
        any(not _hex(query[k]) for k in hashes)
        or any(type(query[k]) is not int or not 1 <= query[k] <= 2**63 - 1 for k in epochs)
        or any(not _id(query[k]) for k in set(query) - hashes - epochs - {"as_of"})
        or not hmac.compare_digest(query["source_key_sha256"], sha256_hex(pin.source_public_key))
    ):
        raise ValueError("query")
    _utc(query["as_of"])
    return query


def verify_current_authority_status_statement(
    raw: bytes, *, material: bytes, authority_artifact: bytes,
    pin: RCECCurrentAuthorityPin,
    started: RCECClockSample, acquired: RCECClockSample, finished: RCECClockSample,
    historical_consumed_at: datetime, operation_budget_us: int,
) -> RCECCurrentAuthorityObservation:
    """Check a synthetic signed observation against exact expected context.

    The caller must establish unique challenges, trusted acquisition, active
    source/key enrollment, truthful material and the original operation budget.
    Repeating an identical invocation is not prevented by this pure verifier.
    A different expected challenge rejects an earlier signed response.
    The clock helper checks only the supplied samples and status window here;
    the full integration timing roster and actual post-check sample are future work.
    """
    try:
        expected = _expected(pin)
    except Exception:
        raise RCECCurrentAuthorityStatusError("RCEC_CURRENT_STATUS_PIN_INVALID") from None
    try:
        if (type(raw) is not bytes or not 0 < len(raw) <= _MAX_RESPONSE
                or type(material) is not bytes or not 0 < len(material) <= _MAX_MATERIAL
                or type(authority_artifact) is not bytes
                or not 0 < len(authority_artifact) <= _MAX_MATERIAL):
            raise ValueError("input")
        if (not hmac.compare_digest(sha256_hex(material), expected["source_material_sha256"])
                or not hmac.compare_digest(
                    sha256_hex(authority_artifact), expected["authority_artifact_sha256"]
                )):
            raise RCECCurrentAuthorityStatusError("RCEC_CURRENT_STATUS_MATERIAL_MISMATCH")
        envelope = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                              parse_float=_number, parse_constant=_number)
        if (type(envelope) is not dict or set(envelope) != {"payload", "signature_ed25519"}
                or not _hex(envelope["signature_ed25519"], 128)
                or _canonical(envelope) != raw):
            raise ValueError("encoding")
        payload = envelope["payload"]
        if (
            type(payload) is not dict
            or set(payload) != {"format_version", "phase", "key_purpose", "query", "status"}
            or payload["format_version"] != _FORMAT
            or payload["phase"] != "CURRENT_PRE_EFFECT"
            or payload["key_purpose"] != "CURRENT_AUTHORITY_REVOCATION"
            or type(payload["query"]) is not dict
            or _canonical(payload["query"]) != _canonical(expected)
        ):
            raise RCECCurrentAuthorityStatusError("RCEC_CURRENT_STATUS_BINDING_MISMATCH")
    except RCECCurrentAuthorityStatusError:
        raise
    except Exception:
        raise RCECCurrentAuthorityStatusError("RCEC_CURRENT_STATUS_ENCODING_INVALID") from None
    try:
        Ed25519PublicKey.from_public_bytes(pin.source_public_key).verify(
            bytes.fromhex(envelope["signature_ed25519"]), _DOMAIN + _canonical(payload),
        )
    except Exception:
        raise RCECCurrentAuthorityStatusError("RCEC_CURRENT_STATUS_SIGNATURE_INVALID") from None
    try:
        status = payload["status"]
        if (
            type(status) is not dict
            or set(status) != {"state", "observed_at", "valid_from", "valid_until", "reason"}
            or status["state"] != "NOT_REVOKED"
            or type(status["reason"]) is not str
            or not 0 < len(status["reason"]) <= 512
            or not status["reason"].strip()
        ):
            raise ValueError("status")
        observed = _utc(status["observed_at"])
        start = _utc(status["valid_from"])
        end = _utc(status["valid_until"])
        as_of = _utc(expected["as_of"])
        if type(acquired) is not RCECClockSample or acquired.wall_time != as_of:
            raise ValueError("acquisition binding")
        clock = observe_rcec_clock_window(
            started=started, acquired=acquired, finished=finished,
            historical_consumed_at=historical_consumed_at,
            validity_windows=(RCECValidityWindow("authority_status", start, end, "current"),),
            operation_budget_us=operation_budget_us,
        )
        if (not start <= observed <= as_of < end
                or clock.current_upper - observed > timedelta(seconds=pin.max_age_seconds)):
            raise ValueError("observation age or validity")
    except Exception:
        raise RCECCurrentAuthorityStatusError("RCEC_CURRENT_STATUS_UNESTABLISHED") from None
    return RCECCurrentAuthorityObservation(
        request_id=pin.query.request_id, subject_id=pin.query.subject_id,
        response_sha256=sha256_hex(raw), observed_at=status["observed_at"],
        valid_until=status["valid_until"],
    )
