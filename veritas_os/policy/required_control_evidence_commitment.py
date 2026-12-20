"""Canonical, non-authorizing required-control evidence commitment.

RCEC-02 only: structural encoding and comparison with independent expected
historical fields. Neither a model instance nor a matching digest establishes
provenance, deployment enrollment, authorization, consumption or permission.
The future trusted integration must construct expected fields from verified
native inputs, not from the presented commitment or an untrusted request.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from veritas_os.security.hash import sha256_of_canonical_json

Hash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$", min_length=64, max_length=64)]
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=512, pattern=r"^[!-~]+$")]
Timestamp = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{6})?\+00:00$", max_length=32)]


class RCECValidationError(ValueError):
    """Stable, non-secret failure at the evidence encoding boundary."""


def canonical_timestamp(value: datetime) -> str:
    """Normalize an aware instant to the repository UTC ISO representation."""
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise RCECValidationError("RCEC_TIMESTAMP_INVALID")
    return value.astimezone(timezone.utc).isoformat()


def _parse_timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
        if canonical_timestamp(parsed) != value:
            raise ValueError("noncanonical")
    except (ValueError, TypeError, OverflowError):
        raise RCECValidationError("RCEC_TIMESTAMP_INVALID") from None
    return parsed


class _RequiredControlEvidenceFields(BaseModel):
    """Shared verified evidence fields; no consumption claim."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    control_type: Literal["authoritative_reconciliation"]
    profile_id: Identifier
    profile_digest: Hash
    policy_epoch: Annotated[int, Field(strict=True, ge=1, le=2**53 - 1)]
    route_id: Identifier
    effect_boundary_id: Identifier
    required_policy_id: Identifier
    required_policy_digest: Hash
    required: Literal[True]
    authorization_id: Identifier
    authorization_hash: Hash
    execution_intent_id: Identifier
    execution_intent_hash: Hash
    bind_context_hash: Hash
    idempotency_key: Identifier
    endpoint_identity_binding_digest: Hash
    target_configuration_digest: Hash
    credential_reference_digest: Hash
    credential_scope_binding_digest: Hash
    capability_class: Literal["AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE"]
    evidence_digest: Hash
    verification_proof_hash: Hash
    verifier_id: Identifier
    verifier_policy_id: Identifier
    verifier_policy_hash: Hash
    verifier_trust_policy_id: Identifier
    verifier_trust_policy_hash: Hash
    verification_time: Timestamp
    evidence_valid_until: Timestamp
    current_runtime_risk_hash: Hash
    current_authority_proof_digest: Hash
    current_human_approval_proof_digest: Hash | None
    current_runtime_authority_digest: Hash

    @model_validator(mode="before")
    @classmethod
    def reject_non_boolean_required(cls, data):
        if isinstance(data, dict) and data.get("required") is not True:
            raise RCECValidationError("RCEC_REQUIRED_FLAG_INVALID")
        return data

class RequiredControlPreparedEvidence(_RequiredControlEvidenceFields):
    """Non-authorizing, unconsumed evidence from one rehearsal verification."""

    format_version: Literal["required-control-prepared-evidence/v1"]

    @model_validator(mode="after")
    def validate_prepared_window(self):
        if _parse_timestamp(self.verification_time) >= _parse_timestamp(self.evidence_valid_until):
            raise RCECValidationError("RCEC_TIME_WINDOW_INVALID")
        return self


class RequiredControlCommitmentBody(_RequiredControlEvidenceFields):
    """Historical consumption fields; not a proof of database commit."""

    format_version: Literal["required-control-evidence-commitment/v1"]
    consumed_at: Timestamp

    @model_validator(mode="after")
    def validate_window(self):
        verified = _parse_timestamp(self.verification_time)
        consumed = _parse_timestamp(self.consumed_at)
        expires = _parse_timestamp(self.evidence_valid_until)
        if not verified <= consumed < expires:
            raise RCECValidationError("RCEC_TIME_WINDOW_INVALID")
        return self


class RequiredControlEvidenceCommitment(RequiredControlCommitmentBody):
    """An immutable evidence value, not a sealed or executable capability."""

    commitment_hash: Hash

    @model_validator(mode="after")
    def validate_digest(self):
        body = self.model_dump(mode="json", exclude={"commitment_hash"})
        if sha256_of_canonical_json(body) != self.commitment_hash:
            raise RCECValidationError("RCEC_HASH_MISMATCH")
        return self


def build_required_control_commitment(
    body: RequiredControlCommitmentBody,
) -> RequiredControlEvidenceCommitment:
    """Encode already collected historical fields; do not attest their origin."""
    if type(body) is not RequiredControlCommitmentBody:
        raise RCECValidationError("RCEC_BODY_TYPE_INVALID")
    # Revalidate even instances built through model_construct/model_copy.
    checked = RequiredControlCommitmentBody.model_validate(
        body.model_dump(mode="python")
    )
    fields = checked.model_dump(mode="json")
    return RequiredControlEvidenceCommitment.model_validate(
        {**fields, "commitment_hash": sha256_of_canonical_json(fields)}
    )


def verify_required_control_commitment(
    presented: RequiredControlEvidenceCommitment,
    *,
    expected_historical_body: RequiredControlCommitmentBody,
) -> RequiredControlEvidenceCommitment:
    """Compare every field with independently reconstructed expected history.

    The caller MUST obtain expected fields from trusted verification and
    custody. Passing fields derived from presented is not independent evidence.
    This historical comparison does not establish current validity or re-seal
    a capability proof. Those are separate future enforcement steps.
    """
    if type(presented) is not RequiredControlEvidenceCommitment:
        raise RCECValidationError("RCEC_COMMITMENT_TYPE_INVALID")
    checked = RequiredControlEvidenceCommitment.model_validate(
        presented.model_dump(mode="python")
    )
    expected = build_required_control_commitment(expected_historical_body)
    if checked != expected:
        raise RCECValidationError("RCEC_EXPECTED_HISTORY_MISMATCH")
    return checked
