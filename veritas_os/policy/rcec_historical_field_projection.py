"""RCEC-06C2D2C1: full-field historical projection from pinned typed inputs.

Synthetic/offline contract only. Native source and governance capture objects
are independently pinned *digest projections*, not native signature, risk,
revocation or approval verification. The capability comparison is re-run from
its raw bytes. No caller-supplied prior diagnostic, presented row as expected
data, live verifier, proof registry, database, writer or execution path.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hmac
import json
from typing import Literal, NoReturn

from pydantic import BaseModel, ConfigDict, model_validator

from veritas_os.policy.rcec_historical_capability import (
    RCECHistoricalCapabilityPin, compare_historical_capability_projection,
)
from veritas_os.policy.required_control_deployment_profile import (
    RequiredControlDeploymentProfile, RequiredControlExpectedContext,
)
from veritas_os.policy.required_control_evidence_commitment import (
    Hash, Identifier, Timestamp, RequiredControlPreparedEvidence,
    RequiredControlCommitmentBody, canonical_timestamp, build_required_control_commitment,
)
from veritas_os.policy.required_control_policy_selection import select_required_control_policy
from veritas_os.security.hash import canonical_json_dumps, sha256_hex

_MAX_OBJECT = 64 * 1024
_MAX_PROFILES = 64
_FIELDS = frozenset({
    "control_type", "profile_id", "profile_digest", "policy_epoch", "route_id",
    "effect_boundary_id", "required_policy_id", "required_policy_digest", "required",
    "authorization_id", "authorization_hash", "execution_intent_id", "execution_intent_hash",
    "bind_context_hash", "idempotency_key", "endpoint_identity_binding_digest",
    "target_configuration_digest", "credential_reference_digest",
    "credential_scope_binding_digest", "capability_class", "evidence_digest",
    "verification_proof_hash", "verifier_id", "verifier_policy_id", "verifier_policy_hash",
    "verifier_trust_policy_id", "verifier_trust_policy_hash", "verification_time",
    "evidence_valid_until", "current_runtime_risk_hash", "current_authority_proof_digest",
    "current_human_approval_proof_digest", "current_runtime_authority_digest",
})


class RCECHistoricalProjectionError(ValueError):
    """Sanitized historical comparison refusal."""


class _Capture(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    deployment_id: Identifier
    authorization_id: Identifier
    authorization_hash: Hash
    execution_intent_hash: Hash
    bind_context_hash: Hash
    source_revision: Identifier


class HistoricalIssuanceProjection(_Capture):
    """Captured digest fields, not a verified native authorization."""
    format_version: Literal["rcec-historical-issuance-projection/v1"]
    execution_intent_id: Identifier
    idempotency_key: Identifier
    operation_id: Identifier
    action_contract_digest: Hash
    source_gate_hash: Hash
    issuance_risk_hash: Hash
    issuance_authority_proof_digest: Hash
    issuance_approval_proof_digest: Hash | None
    issuance_runtime_authority_digest: Hash
    approval_status: Literal["VERIFIED", "NOT_REQUIRED"]
    issued_at: Timestamp
    valid_from: Timestamp
    valid_until: Timestamp

    @model_validator(mode="after")
    def validate_capture(self):
        if (self.approval_status == "VERIFIED") != (self.issuance_approval_proof_digest is not None):
            raise ValueError("approval status")
        if not _time(self.valid_from) <= _time(self.issued_at) < _time(self.valid_until):
            raise ValueError("issuance window")
        return self


class HistoricalConsumptionProjection(_Capture):
    """Captured consumption-check digests, not a historical native proof."""
    format_version: Literal["rcec-historical-consumption-projection/v1"]
    execution_intent_id: Identifier
    idempotency_key: Identifier
    operation_id: Identifier
    action_contract_digest: Hash
    source_gate_hash: Hash
    endpoint_identity_binding_digest: Hash
    credential_reference_digest: Hash
    credential_scope_binding_digest: Hash
    risk_reviewed_at: Timestamp
    risk_recorded_at: Timestamp
    risk_valid_until: Timestamp
    verification_time: Timestamp
    runtime_risk_hash: Hash
    authority_proof_digest: Hash
    approval_proof_digest: Hash | None
    runtime_authority_digest: Hash
    approval_status: Literal["VERIFIED", "NOT_REQUIRED"]
    risk_requires_approval: bool

    @model_validator(mode="after")
    def validate_capture(self):
        if not (
            (self.approval_status == "VERIFIED")
            == (self.approval_proof_digest is not None)
            == self.risk_requires_approval
        ):
            raise ValueError("approval status")
        if not (
            _time(self.risk_reviewed_at) == _time(self.risk_recorded_at)
            == _time(self.verification_time) < _time(self.risk_valid_until)
        ):
            raise ValueError("risk window")
        return self


class HistoricalConsumedAtProjection(_Capture):
    """Separately pinned timestamp claim, not transaction acknowledgement."""
    format_version: Literal["rcec-historical-consumed-at/v1"]
    execution_intent_id: Identifier
    idempotency_key: Identifier
    consumed_at: Timestamp


@dataclass(frozen=True)
class RCECHistoricalProjectionPins:
    issuance_sha256: str
    consumption_sha256: str
    consumed_at_sha256: str
    profile_context: RequiredControlExpectedContext
    capability: RCECHistoricalCapabilityPin


@dataclass(frozen=True)
class RCECHistoricalProjectionObservation:
    """Diagnostic hash only; no body, record or proof returned."""
    commitment_hash: str
    compared_body_fields: int
    disposition: str = "HISTORICAL_FIELD_PROJECTION_MATCH_ONLY"


class RCECHistoricalProjectionHold(RCECHistoricalProjectionError):
    def __init__(self, observation: RCECHistoricalProjectionObservation):
        self.observation = observation
        super().__init__("RCEC_HIST_FIELD_PROJECTION_MATCH_HOLD")


def _time(value):
    parsed = datetime.fromisoformat(value)
    if canonical_timestamp(parsed) != value:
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


def _number(_):
    raise ValueError("noninteger number")


def _decode(raw, model, digest=None):
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_OBJECT:
        raise ValueError("input bounds")
    if digest is not None and (
        type(digest) is not str or not hmac.compare_digest(sha256_hex(raw), digest)
    ):
        raise ValueError("input pin")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                      parse_float=_number, parse_constant=_number)
    if type(data) is not dict or set(data) != set(model.model_fields) or _canonical(data) != raw:
        raise ValueError("closed canonical schema")
    value = model.model_validate(data)
    if _canonical(value.model_dump(mode="json")) != raw:
        raise ValueError("non-normalized value")
    return value


def _operation(capture):
    return (capture.deployment_id, capture.authorization_id, capture.authorization_hash,
            capture.execution_intent_hash, capture.bind_context_hash, capture.source_revision)


def rehearse_historical_field_projection(
    *, issuance: bytes, consumption: bytes, consumed_at: bytes,
    profiles: tuple[RequiredControlDeploymentProfile, ...],
    capability_evidence: bytes, capability_statement: bytes, capability_material: bytes,
    presented_body: bytes, pins: RCECHistoricalProjectionPins,
) -> NoReturn:
    """Compare all historical fields using distinct independent inputs; always HOLD.

    No proof that the digest captures were formed by native verifiers is
    established. In particular VERIFIED/NOT_REQUIRED are capture consistency
    checks, not reconstructed action-contract or approval decisions.
    """
    try:
        if type(pins) is not RCECHistoricalProjectionPins:
            raise ValueError("pins")
        for digest in (pins.issuance_sha256, pins.consumption_sha256, pins.consumed_at_sha256):
            if (type(digest) is not str or len(digest) != 64
                    or any(c not in "0123456789abcdef" for c in digest)):
                raise ValueError("pin digest")
        a = _decode(issuance, HistoricalIssuanceProjection, pins.issuance_sha256)
        b = _decode(consumption, HistoricalConsumptionProjection, pins.consumption_sha256)
        t = _decode(consumed_at, HistoricalConsumedAtProjection, pins.consumed_at_sha256)
        cap = pins.capability
        if type(cap) is not RCECHistoricalCapabilityPin:
            raise ValueError("capability pin")
        if not _operation(a) == _operation(b) == _operation(t) == _operation(cap):
            raise ValueError("operation binding")
        for field in ("execution_intent_id", "idempotency_key"):
            if not getattr(a, field) == getattr(b, field) == getattr(t, field):
                raise ValueError("identity binding")
        for field in ("operation_id", "action_contract_digest", "source_gate_hash", "approval_status"):
            if getattr(a, field) != getattr(b, field):
                raise ValueError("native capture binding")
        if not (
            _time(a.issued_at) <= _time(b.verification_time) <= _time(t.consumed_at)
            < min(_time(a.valid_until), _time(b.risk_valid_until))
        ) or b.verification_time != cap.historical_check_at:
            raise ValueError("historical time binding")
    except Exception:
        raise RCECHistoricalProjectionError("RCEC_HIST_FIELD_INPUT_INVALID") from None

    try:
        if type(profiles) is not tuple or not 0 < len(profiles) <= _MAX_PROFILES:
            raise ValueError("profile roster")
        selected = select_required_control_policy(
            profiles, expected=pins.profile_context, now=_time(b.verification_time),
        )
        profile, policy = selected.profile, selected.profile.policy
        if (
            profile.operation_id != b.operation_id
            or profile.endpoint_identity_binding_digest != b.endpoint_identity_binding_digest
            or profile.credential_scope_binding_digest != b.credential_scope_binding_digest
            or cap.endpoint_digest != b.endpoint_identity_binding_digest
            or cap.target_digest != policy.target_configuration_digest
            or cap.evidence_sha256 != policy.evidence_digest
            or cap.verifier_id != policy.verifier_id
            or cap.verifier_policy_id != policy.verifier_policy_id
            or cap.verifier_policy_hash != policy.verifier_policy_hash
            or cap.trust_policy.policy_id != policy.verifier_trust_policy_id
            or cap.trust_policy_hash != policy.verifier_trust_policy_hash
            or _time(t.consumed_at) >= _time(profile.valid_until)
        ):
            raise ValueError("profile binding")
        observation = compare_historical_capability_projection(
            capability_evidence, capability_statement, capability_material, pin=cap,
        )
        # Exact immutable bytes have just been validated by the capability
        # comparator. Only the original expiry is extracted here.
        expiry = canonical_timestamp(datetime.fromisoformat(
            json.loads(capability_evidence)["valid_until"].replace("Z", "+00:00")
        ))
        if _time(t.consumed_at) >= _time(expiry):
            raise ValueError("capability expired at consumption")
    except Exception:
        raise RCECHistoricalProjectionError("RCEC_HIST_FIELD_POLICY_OR_CAPABILITY_INVALID") from None

    try:
        projected = {
            "control_type": "authoritative_reconciliation",
            "profile_id": profile.profile_id, "profile_digest": selected.profile_digest,
            "policy_epoch": profile.policy_epoch, "route_id": profile.route_id,
            "effect_boundary_id": profile.effect_boundary_id, "required_policy_id": policy.policy_id,
            "required_policy_digest": selected.policy_digest, "required": True,
            "authorization_id": a.authorization_id, "authorization_hash": a.authorization_hash,
            "execution_intent_id": a.execution_intent_id, "execution_intent_hash": a.execution_intent_hash,
            "bind_context_hash": a.bind_context_hash, "idempotency_key": a.idempotency_key,
            "endpoint_identity_binding_digest": b.endpoint_identity_binding_digest,
            "target_configuration_digest": policy.target_configuration_digest,
            "credential_reference_digest": b.credential_reference_digest,
            "credential_scope_binding_digest": b.credential_scope_binding_digest,
            "capability_class": cap.capability_class, "evidence_digest": observation.evidence_sha256,
            "verification_proof_hash": observation.projected_proof_hash,
            "verifier_id": cap.verifier_id, "verifier_policy_id": cap.verifier_policy_id,
            "verifier_policy_hash": cap.verifier_policy_hash,
            "verifier_trust_policy_id": cap.trust_policy.policy_id,
            "verifier_trust_policy_hash": cap.trust_policy_hash,
            "verification_time": b.verification_time, "evidence_valid_until": expiry,
            "current_runtime_risk_hash": b.runtime_risk_hash,
            "current_authority_proof_digest": b.authority_proof_digest,
            "current_human_approval_proof_digest": b.approval_proof_digest,
            "current_runtime_authority_digest": b.runtime_authority_digest,
        }
        if (
            set(projected) != _FIELDS
            or set(RequiredControlPreparedEvidence.model_fields) != _FIELDS | {"format_version"}
            or set(RequiredControlCommitmentBody.model_fields) != _FIELDS | {"format_version", "consumed_at"}
        ):
            raise ValueError("unreviewed schema")
        RequiredControlPreparedEvidence.model_validate({
            **projected, "format_version": "required-control-prepared-evidence/v1",
        })
        expected = RequiredControlCommitmentBody.model_validate({
            **projected, "format_version": "required-control-evidence-commitment/v1",
            "consumed_at": t.consumed_at,
        })
        presented = _decode(presented_body, RequiredControlCommitmentBody)
    except Exception:
        raise RCECHistoricalProjectionError("RCEC_HIST_FIELD_BODY_INVALID") from None
    if expected != presented:
        raise RCECHistoricalProjectionError("RCEC_HIST_FIELD_PROJECTION_MISMATCH")
    raise RCECHistoricalProjectionHold(RCECHistoricalProjectionObservation(
        commitment_hash=build_required_control_commitment(expected).commitment_hash,
        compared_body_fields=len(RequiredControlCommitmentBody.model_fields),
    ))
