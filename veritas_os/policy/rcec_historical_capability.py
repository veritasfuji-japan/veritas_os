"""RCEC-06C2D2B: offline historical capability hash projection only.

Proposed fixture contract, not an existing provider protocol. Independent pins,
capture provenance and material semantics are external prerequisites. No live
verifier call, runtime proof construction/seal, registry access, I/O or grant.
The material digest convention in this contract is SHA-256 of exact raw bytes;
providers with other conventions require a separately reviewed schema.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import hmac
import json
import re

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.governance.reconciliation_capability_evidence import (
    ApprovedReconciliationCapabilityVerifier,
    ReconciliationCapabilityEvidence,
    ReconciliationCapabilityVerifierTrustPolicy,
    validate_reconciliation_capability_for_current_target,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex

_DOMAIN = b"veritas.rcec-historical-capability-result/v1\x00"
_FORMAT = "veritas.rcec-historical-capability-result/v1"
_PROJECTION = "verified-reconciliation-capability-evidence/v1"
_MAX_JSON = 128 * 1024
_MAX_MATERIAL = 2 * 1024 * 1024
_MAX_VERIFIERS = 64
_RESULT_KEYS = frozenset({
    "verified", "semantic_consistent", "evidence_digest", "verifier_id",
    "verifier_policy_id", "verifier_policy_hash", "verification_material_digest", "reason",
})
_EVIDENCE_KEYS = frozenset({
    "format_version", "artifact_type", "artifact_version", "evidence_id", "target_id",
    "endpoint_identity_binding_digest", "target_configuration_digest", "capability_class",
    "correlation_identity_type", "correlation_identity_pre_dispatch",
    "correlation_identity_caller_controlled", "exact_attempt_lookup_available",
    "exact_lineage_binding_supported", "downstream_durability_supported",
    "non_mutating_observation_supported", "authoritative_evidence_available",
    "source_type", "source_identity", "source_digest", "verifier_id",
    "verifier_policy_id", "verifier_policy_hash", "assessed_at", "valid_until", "metadata",
    "execution_eligibility_decision_created", "execution_permission_created",
    "retry_permission_created", "terminal_effect_claim_created",
})


class RCECHistoricalCapabilityError(ValueError):
    """Sanitized refusal, not a retry grant."""


@dataclass(frozen=True)
class RCECHistoricalCapabilityPin:
    """Independent operation, historical input and projection bindings."""

    deployment_id: str
    authorization_id: str
    authorization_hash: str
    execution_intent_hash: str
    bind_context_hash: str
    source_revision: str
    endpoint_digest: str
    target_digest: str
    target_id: str
    capability_class: str
    evidence_sha256: str
    statement_sha256: str
    material_sha256: str
    result_signing_key: bytes
    trust_policy: ReconciliationCapabilityVerifierTrustPolicy
    trust_policy_hash: str
    verifier_id: str
    verifier_policy_id: str
    verifier_policy_hash: str
    verified_at: str
    historical_check_at: str
    expected_proof_hash: str


@dataclass(frozen=True)
class RCECHistoricalCapabilityObservation:
    """Historical hash comparison diagnostic, never a runtime proof."""

    evidence_sha256: str
    statement_sha256: str
    material_sha256: str
    projected_proof_hash: str
    verified_at: str
    disposition: str = "CAPABILITY_PROJECTION_MATCH_ONLY"


def _hex(value, count=64):
    return type(value) is str and re.fullmatch(f"[0-9a-f]{{{count}}}", value) is not None


def _id(value):
    return type(value) is str and re.fullmatch(r"[!-~]{1,512}", value) is not None


def _time(value, *, utc=False):
    if type(value) is not str:
        raise ValueError("timestamp type")
    parsed = datetime.fromisoformat(value)
    if (parsed.utcoffset() is None or parsed.isoformat() != value
            or (utc and parsed.utcoffset() != timedelta(0))):
        raise ValueError("timestamp encoding")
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


def _reject_number(_value):
    # Deliberately narrow historical fixture schema: no floating-point metadata.
    raise ValueError("unsupported number")


def _decode(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_JSON:
        raise ValueError("raw size/type")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                      parse_float=_reject_number, parse_constant=_reject_number)
    if type(data) is not dict or _canonical(data) != raw:
        raise ValueError("noncanonical object")
    return data


def _validate_pin(pin):
    if type(pin) is not RCECHistoricalCapabilityPin:
        raise ValueError("pin type")
    if (
        any(not _id(getattr(pin, k)) for k in (
            "deployment_id", "authorization_id", "target_id", "verifier_id", "verifier_policy_id"
        ))
        or any(not _hex(getattr(pin, k)) for k in (
            "authorization_hash", "execution_intent_hash", "bind_context_hash",
            "endpoint_digest", "target_digest", "evidence_sha256", "statement_sha256",
            "material_sha256", "trust_policy_hash", "verifier_policy_hash", "expected_proof_hash",
        ))
        or not _hex(pin.source_revision, 40)
        or type(pin.capability_class) is not str
        or pin.capability_class not in ("AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE")
        or type(pin.result_signing_key) is not bytes or len(pin.result_signing_key) != 32
        or _time(pin.verified_at) > _time(pin.historical_check_at, utc=True)
    ):
        raise ValueError("pin binding")
    policy = pin.trust_policy
    if (type(policy) is not ReconciliationCapabilityVerifierTrustPolicy
            or not _id(policy.policy_id) or type(policy.approved_verifiers) is not tuple
            or not 0 < len(policy.approved_verifiers) <= _MAX_VERIFIERS):
        raise ValueError("trust policy")
    seen = set()
    for entry in policy.approved_verifiers:
        if (type(entry) is not ApprovedReconciliationCapabilityVerifier
                or not _id(entry.verifier_id) or not _id(entry.verifier_policy_id)
                or not _hex(entry.verifier_policy_hash) or entry.verifier_id in seen):
            raise ValueError("trust roster")
        seen.add(entry.verifier_id)
    approved = policy.approved(pin.verifier_id)
    if (approved is None or approved.verifier_policy_id != pin.verifier_policy_id
            or approved.verifier_policy_hash != pin.verifier_policy_hash
            or policy.deterministic_hash() != pin.trust_policy_hash):
        raise ValueError("trust binding")


def _statement_binding(pin):
    return {
        "format_version": _FORMAT, "projection_version": _PROJECTION,
        "phase": "CONSUMPTION", "deployment_id": pin.deployment_id,
        "authorization_id": pin.authorization_id, "authorization_hash": pin.authorization_hash,
        "execution_intent_hash": pin.execution_intent_hash, "bind_context_hash": pin.bind_context_hash,
        "source_revision": pin.source_revision, "evidence_sha256": pin.evidence_sha256,
        "material_sha256": pin.material_sha256, "trust_policy_hash": pin.trust_policy_hash,
        "result_key_sha256": sha256_hex(pin.result_signing_key),
        "verified_at": pin.verified_at, "historical_check_at": pin.historical_check_at,
    }


def compare_historical_capability_projection(
    raw_evidence: bytes, raw_statement: bytes, material: bytes, *,
    pin: RCECHistoricalCapabilityPin,
) -> RCECHistoricalCapabilityObservation:
    """Compare exact pinned original inputs with a native v1 hash projection.

    No original-event, material-semantic or current-validity claim. The
    statement signing key is separately provisioned; it is not inferred from
    a verifier ID, evidence, DB row or the custody key. No provider adapter.
    """
    try:
        _validate_pin(pin)
    except Exception:
        raise RCECHistoricalCapabilityError("RCEC_HIST_CAP_PIN_INVALID") from None
    try:
        if (type(raw_evidence) is not bytes or not 0 < len(raw_evidence) <= _MAX_JSON
                or type(raw_statement) is not bytes or not 0 < len(raw_statement) <= _MAX_JSON
                or type(material) is not bytes or not 0 < len(material) <= _MAX_MATERIAL):
            raise ValueError("input bounds")
        if any(not hmac.compare_digest(sha256_hex(raw), digest) for raw, digest in (
            (raw_evidence, pin.evidence_sha256), (raw_statement, pin.statement_sha256),
            (material, pin.material_sha256),
        )):
            raise RCECHistoricalCapabilityError("RCEC_HIST_CAP_RAW_PIN_MISMATCH")
        envelope = _decode(raw_statement)
        if set(envelope) != {"payload", "signature_ed25519"} or not _hex(envelope["signature_ed25519"], 128):
            raise ValueError("envelope")
        payload = envelope["payload"]
        expected = _statement_binding(pin)
        if (type(payload) is not dict or set(payload) != set(expected) | {"result"}
                or _canonical({k: payload[k] for k in expected}) != _canonical(expected)):
            raise RCECHistoricalCapabilityError("RCEC_HIST_CAP_STATEMENT_BINDING_MISMATCH")
    except RCECHistoricalCapabilityError:
        raise
    except Exception:
        raise RCECHistoricalCapabilityError("RCEC_HIST_CAP_ENCODING_INVALID") from None
    try:
        Ed25519PublicKey.from_public_bytes(pin.result_signing_key).verify(
            bytes.fromhex(envelope["signature_ed25519"]), _DOMAIN + _canonical(payload)
        )
    except Exception:
        raise RCECHistoricalCapabilityError("RCEC_HIST_CAP_SIGNATURE_INVALID") from None
    try:
        data = _decode(raw_evidence)
        # Reject schema drift, omitted defaults and coercion (including bool/int).
        if set(ReconciliationCapabilityEvidence.model_fields) != _EVIDENCE_KEYS or set(data) != _EVIDENCE_KEYS:
            raise ValueError("unreviewed evidence schema")
        evidence = ReconciliationCapabilityEvidence.model_validate(data)
        if _canonical(evidence.model_dump(mode="json")) != raw_evidence:
            raise ValueError("non-normalized evidence")
        if (evidence.deterministic_digest() != pin.evidence_sha256
                or evidence.target_id != pin.target_id
                or evidence.capability_class.value != pin.capability_class
                or evidence.valid_until is None):
            raise ValueError("evidence binding")
        # This is the native pure validator, not the live proof validator.
        # Both timestamps are historical inputs; no clock or registry is read.
        for instant in (_time(pin.verified_at), _time(pin.historical_check_at, utc=True)):
            if validate_reconciliation_capability_for_current_target(
                evidence, current_endpoint_identity_binding_digest=pin.endpoint_digest,
                current_target_configuration_digest=pin.target_digest, verification_time=instant,
                require_authoritative=True, expected_verifier_id=pin.verifier_id,
                expected_verifier_policy_id=pin.verifier_policy_id,
                expected_verifier_policy_hash=pin.verifier_policy_hash,
                expected_evidence_digest=pin.evidence_sha256,
            ):
                raise ValueError("historical target/time binding")
    except Exception:
        raise RCECHistoricalCapabilityError("RCEC_HIST_CAP_EVIDENCE_INVALID") from None
    try:
        result = payload["result"]
        if (type(result) is not dict or set(result) != _RESULT_KEYS
                or result["verified"] is not True or result["semantic_consistent"] is not True
                or result["evidence_digest"] != pin.evidence_sha256
                or result["verifier_id"] != pin.verifier_id
                or result["verifier_policy_id"] != pin.verifier_policy_id
                or result["verifier_policy_hash"] != pin.verifier_policy_hash
                or result["verification_material_digest"] != pin.material_sha256
                or (result["reason"] is not None and (
                    type(result["reason"]) is not str or len(result["reason"]) > 512
                ))):
            raise ValueError("verifier result")
        # Frozen explicit native v1 hash payload; do not construct a
        # VerifiedReconciliationCapabilityEvidence or restore its runtime seal.
        projected = {
            "format_version": _PROJECTION,
            "artifact_type": "verified_reconciliation_capability_evidence",
            "artifact_version": "v1", "evidence": data,
            "evidence_digest": pin.evidence_sha256, "verifier_id": pin.verifier_id,
            "verifier_policy_id": pin.verifier_policy_id, "verifier_policy_hash": pin.verifier_policy_hash,
            "trust_policy_id": pin.trust_policy.policy_id, "trust_policy_hash": pin.trust_policy_hash,
            "verification_material_digest": pin.material_sha256,
            "verified_at": pin.verified_at, "verification_reason": result["reason"] or "verified",
            "verification_source": "reconciliation_capability_evidence_verifier",
            "execution_eligibility_decision_created": False, "execution_permission_created": False,
            "retry_permission_created": False, "terminal_effect_claim_created": False,
        }
        digest = sha256_hex(_canonical(projected))
        if not hmac.compare_digest(digest, pin.expected_proof_hash):
            raise RCECHistoricalCapabilityError("RCEC_HIST_CAP_PROJECTION_MISMATCH")
    except RCECHistoricalCapabilityError:
        raise
    except Exception:
        raise RCECHistoricalCapabilityError("RCEC_HIST_CAP_RESULT_INVALID") from None
    return RCECHistoricalCapabilityObservation(
        evidence_sha256=pin.evidence_sha256, statement_sha256=pin.statement_sha256,
        material_sha256=pin.material_sha256, projected_proof_hash=digest, verified_at=pin.verified_at,
    )
