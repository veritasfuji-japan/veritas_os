"""RCEC-06C2B: pinned historical custody byte comparison only.

The key and exact envelope pin MUST be provisioned independently of the
candidate and database. A signature authenticates a custodian's statement,
not native historical reconstruction, capture time, completeness or commit
acknowledgement. Evidence objects are opaque bytes except the canonical body.
No signer, storage, loader, network, current validity, ownership or authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hmac
import json
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.policy.rcec_consumption_record_v2 import build_rcec_consumption_record_v2
from veritas_os.policy.required_control_evidence_commitment import (
    RequiredControlCommitmentBody,
    canonical_timestamp,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex

_FORMAT = "veritas.rcec-historical-custody/v1"
_DOMAIN = b"veritas.rcec-historical-custody/v1\x00"
_SCOPE = "HISTORICAL_BODY_COMPARISON_ONLY"
_CAPTURE_STAGE = "CONSUMPTION_HISTORY_CAPTURE"
_MAX_ENVELOPE = 64 * 1024
_MAX_OBJECT = 2 * 1024 * 1024
_MAX_TOTAL = 16 * 1024 * 1024
_BASE_ROLES = frozenset({
    "native_authorization", "issuance_source", "issuance_contract",
    "issuance_trust", "consumption_source", "consumption_risk",
    "consumption_profile_policy", "authority_artifact", "authority_verification_policy",
    "authority_historical_revocation", "capability_raw_evidence",
    "capability_verifier_policy_trust", "capability_verification_result_material",
    "consumed_at_observation", "historical_body",
})
_APPROVAL_ROLES = frozenset({"approval_artifact", "approval_verification_policy"})
_ALL_ROLES = _BASE_ROLES | _APPROVAL_ROLES
_PAYLOAD_KEYS = frozenset({
    "format_version", "scope", "capture_stage", "deployment_id", "custodian_key_sha256",
    "source_revision", "issued_at", "published_at", "approval_status", "historical_body",
    "commitment_hash", "consumption_id", "consumption_hash", "manifest",
})
_ENTRY_KEYS = frozenset({"sha256", "byte_length", "source_id", "schema_version", "media_type"})


class RCECCustodyError(ValueError):
    """Sanitized refusal; not a retry grant."""


@dataclass(frozen=True)
class RCECEvidenceSource:
    """Deployment-owned expected role and source metadata, not candidate pins."""

    role: str
    source_id: str
    schema_version: str
    media_type: str


@dataclass(frozen=True)
class RCECCustodyPin:
    """Independent configuration; construction does not prove independence."""

    deployment_id: str
    authorization_id: str
    authorization_hash: str
    envelope_sha256: str
    custodian_public_key: bytes
    source_revision: str
    sources: tuple[RCECEvidenceSource, ...]


@dataclass(frozen=True)
class RCECHistoricalCustodyObservation:
    """Constructible diagnostic data, never a seal or reusable trusted result."""

    envelope_sha256: str
    custodian_key_sha256: str
    historical_body: RequiredControlCommitmentBody
    commitment_hash: str
    consumption_id: str
    consumption_hash: str
    evidence_roles: tuple[str, ...]


def _is_hex(value: object, count: int) -> bool:
    return type(value) is str and re.fullmatch(f"[0-9a-f]{{{count}}}", value) is not None


def _identifier(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"[!-~]{1,512}", value) is not None


def _canonical(value: object) -> bytes:
    return canonical_json_dumps(value).encode("utf-8")


def _unique_pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise RCECCustodyError("RCEC_CUSTODY_ENVELOPE_INVALID")
        value[key] = item
    return value


def _reject_number(_value):
    # No floating-point or non-finite numbers are part of this closed schema.
    raise RCECCustodyError("RCEC_CUSTODY_ENVELOPE_INVALID")


def _utc_time(value: str) -> datetime:
    if type(value) is not str:
        raise RCECCustodyError("RCEC_CUSTODY_TIME_INVALID")
    try:
        parsed = datetime.fromisoformat(value)
        if canonical_timestamp(parsed) != value:
            raise ValueError("noncanonical")
    except (ValueError, TypeError, OverflowError):
        raise RCECCustodyError("RCEC_CUSTODY_TIME_INVALID") from None
    return parsed


def _expected_sources(pin: RCECCustodyPin) -> dict[str, RCECEvidenceSource]:
    if (
        type(pin) is not RCECCustodyPin
        or not _identifier(pin.deployment_id)
        or not _identifier(pin.authorization_id)
        or not _is_hex(pin.authorization_hash, 64)
        or not _is_hex(pin.envelope_sha256, 64)
        or type(pin.custodian_public_key) is not bytes
        or len(pin.custodian_public_key) != 32
        or not _is_hex(pin.source_revision, 40)
        or type(pin.sources) is not tuple
        or not len(_BASE_ROLES) <= len(pin.sources) <= len(_ALL_ROLES)
    ):
        raise RCECCustodyError("RCEC_CUSTODY_PIN_INVALID")
    sources = {}
    for source in pin.sources:
        if (
            type(source) is not RCECEvidenceSource
            or type(source.role) is not str
            or source.role not in _ALL_ROLES
            or source.role in sources
            or not _identifier(source.source_id)
            or not _identifier(source.schema_version)
            or type(source.media_type) is not str
            or source.media_type not in ("application/json", "application/octet-stream")
        ):
            raise RCECCustodyError("RCEC_CUSTODY_PIN_INVALID")
        sources[source.role] = source
    if set(sources) not in (_BASE_ROLES, _ALL_ROLES):
        raise RCECCustodyError("RCEC_CUSTODY_PIN_INVALID")
    return sources


def _envelope(raw: bytes, pin: RCECCustodyPin) -> dict:
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_ENVELOPE:
        raise RCECCustodyError("RCEC_CUSTODY_ENVELOPE_INVALID")
    if not hmac.compare_digest(sha256_hex(raw), pin.envelope_sha256):
        raise RCECCustodyError("RCEC_CUSTODY_PIN_MISMATCH")
    try:
        envelope = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
            parse_constant=_reject_number, parse_float=_reject_number,
        )
        if (
            type(envelope) is not dict
            or set(envelope) != {"payload", "signature_ed25519"}
            or type(envelope["payload"]) is not dict
            or set(envelope["payload"]) != _PAYLOAD_KEYS
            or not _is_hex(envelope["signature_ed25519"], 128)
            or _canonical(envelope) != raw
        ):
            raise ValueError("invalid envelope")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise RCECCustodyError("RCEC_CUSTODY_ENVELOPE_INVALID") from None
    payload = envelope["payload"]
    if (
        payload["format_version"] != _FORMAT
        or payload["scope"] != _SCOPE
        or payload["capture_stage"] != _CAPTURE_STAGE
        or payload["deployment_id"] != pin.deployment_id
        or payload["source_revision"] != pin.source_revision
        or payload["custodian_key_sha256"] != sha256_hex(pin.custodian_public_key)
    ):
        raise RCECCustodyError("RCEC_CUSTODY_SCOPE_MISMATCH")
    try:
        Ed25519PublicKey.from_public_bytes(pin.custodian_public_key).verify(
            bytes.fromhex(envelope["signature_ed25519"]), _DOMAIN + _canonical(payload),
        )
    except (InvalidSignature, ValueError):
        raise RCECCustodyError("RCEC_CUSTODY_SIGNATURE_INVALID") from None
    return payload


def _verify_manifest(
    manifest: dict, objects: dict[str, bytes], sources: dict[str, RCECEvidenceSource],
    roles: frozenset[str], body: RequiredControlCommitmentBody,
) -> None:
    if (
        type(manifest) is not dict or len(manifest) != len(roles)
        or type(objects) is not dict or len(objects) != len(roles)
        or set(manifest) != roles or set(objects) != roles or set(sources) != roles
    ):
        raise RCECCustodyError("RCEC_CUSTODY_ROLES_MISMATCH")
    # Immutable byte objects only; validate the entire size budget before hashing.
    total = 0
    for raw in objects.values():
        if type(raw) is not bytes or not 0 < len(raw) <= _MAX_OBJECT:
            raise RCECCustodyError("RCEC_CUSTODY_OBJECT_INVALID")
        total += len(raw)
    if total > _MAX_TOTAL:
        raise RCECCustodyError("RCEC_CUSTODY_OBJECT_BUDGET_EXCEEDED")
    for role in sorted(roles):
        item, raw, source = manifest[role], objects[role], sources[role]
        if (
            type(item) is not dict or set(item) != _ENTRY_KEYS
            or type(item["byte_length"]) is not int
            or item["byte_length"] != len(raw)
            or not _is_hex(item["sha256"], 64)
            or item["source_id"] != source.source_id
            or item["schema_version"] != source.schema_version
            or item["media_type"] != source.media_type
        ):
            raise RCECCustodyError("RCEC_CUSTODY_MANIFEST_INVALID")
        if not hmac.compare_digest(sha256_hex(raw), item["sha256"]):
            raise RCECCustodyError("RCEC_CUSTODY_OBJECT_DIGEST_MISMATCH")
    if (
        sources["historical_body"].media_type != "application/json"
        or sources["historical_body"].schema_version != body.format_version
        or objects["historical_body"] != _canonical(body.model_dump(mode="json"))
    ):
        raise RCECCustodyError("RCEC_CUSTODY_BODY_OBJECT_MISMATCH")


def verify_rcec_historical_custody(
    raw_envelope: bytes, *, evidence_objects: dict[str, bytes], pin: RCECCustodyPin,
) -> RCECHistoricalCustodyObservation:
    """Authenticate exact historical bytes against an independently held pin.

    The caller owns input provenance, bounded acquisition and pin protection.
    This synchronous helper performs no I/O and accepts no presented DB record.
    It checks byte integrity, not the semantics/authenticity of opaque native
    evidence, status, risk or verification-result objects. Never restore a
    runtime proof seal. A later reader rehearsal must reverify raw inputs and
    retain HOLD even on a complete historical match.
    """
    try:
        sources = _expected_sources(pin)
        payload = _envelope(raw_envelope, pin)
        if type(payload["historical_body"]) is not dict:
            raise RCECCustodyError("RCEC_CUSTODY_BODY_INVALID")
        body = RequiredControlCommitmentBody.model_validate(payload["historical_body"])
        record = build_rcec_consumption_record_v2(body)
        if (
            payload["historical_body"] != body.model_dump(mode="json")
            or body.authorization_id != pin.authorization_id
            or body.authorization_hash != pin.authorization_hash
            or payload["commitment_hash"] != record.required_control_commitment.commitment_hash
            or payload["consumption_id"] != record.consumption_id
            or payload["consumption_hash"] != record.consumption_hash
        ):
            raise RCECCustodyError("RCEC_CUSTODY_LINEAGE_MISMATCH")
        if not (
            _utc_time(payload["issued_at"]) <= _utc_time(body.verification_time)
            <= _utc_time(body.consumed_at) <= _utc_time(payload["published_at"])
        ):
            raise RCECCustodyError("RCEC_CUSTODY_TIME_INVALID")
        approval_required = body.current_human_approval_proof_digest is not None
        if payload["approval_status"] != ("VERIFIED" if approval_required else "NOT_REQUIRED"):
            raise RCECCustodyError("RCEC_CUSTODY_APPROVAL_MISMATCH")
        roles = _ALL_ROLES if approval_required else _BASE_ROLES
        if type(evidence_objects) is not dict or len(evidence_objects) != len(roles):
            raise RCECCustodyError("RCEC_CUSTODY_ROLES_MISMATCH")
        # Detach the mapping; bytes are immutable. No externally owned mutable
        # collection is retained in the returned diagnostic.
        objects = evidence_objects.copy()
        _verify_manifest(payload["manifest"], objects, sources, roles, body)
        return RCECHistoricalCustodyObservation(
            envelope_sha256=pin.envelope_sha256,
            custodian_key_sha256=sha256_hex(pin.custodian_public_key),
            historical_body=body,
            commitment_hash=record.required_control_commitment.commitment_hash,
            consumption_id=record.consumption_id,
            consumption_hash=record.consumption_hash,
            evidence_roles=tuple(sorted(roles)),
        )
    except RCECCustodyError:
        raise
    except Exception:
        raise RCECCustodyError("RCEC_CUSTODY_INPUT_INVALID") from None
