"""RCEC-06B: disconnected pre-effect comparison rehearsal, always HOLD.

Historical record and independently reconstructed history are supplied by
the trusted test/review caller. This function establishes neither custody
nor database persistence. It reuses the existing native preparation seam
(including its shared governance-input object) and invokes the capability
verifier anew. Independent historical/current loaders, clock uncertainty,
current issuer/withdrawal policy and governance semantic continuity remain
06C review gates. No API, store, ownership, credential or dispatch path.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, NoReturn

from veritas_os.governance.reconciliation_capability_evidence import (
    ReconciliationCapabilityEvidence,
    ReconciliationCapabilityEvidenceVerifier,
    ReconciliationCapabilityVerifierTrustPolicy,
    verify_reconciliation_capability_evidence_to_proof,
)
from veritas_os.policy.live_adapter_bind_authorization_contracts import (
    BindAuthorizationTrustInputs,
    RealBindAuthorizationGovernanceInputs,
)
from veritas_os.policy.native_bind_authorization import NativeAuthorizationSourceInputs
from veritas_os.policy.rcec_consumption_record_v2 import (
    RCECConsumptionRecordV2,
    verify_rcec_consumption_record_v2,
)
from veritas_os.policy.required_control_deployment_profile import (
    RequiredControlDeploymentProfile,
    RequiredControlExpectedContext,
)
from veritas_os.policy.required_control_evidence_commitment import (
    RequiredControlCommitmentBody,
    RequiredControlPreparedEvidence,
    canonical_timestamp,
)
from veritas_os.policy.required_control_preconsumption import prepare_required_control_evidence


class RCECPreEffectError(ValueError):
    """Sanitized rehearsal refusal; no authority or retry grant."""


@dataclass(frozen=True)
class RCECPreEffectObservation:
    """Diagnostic data only; constructible values are not trusted proof."""

    historical_consumption_id: str
    historical_consumption_hash: str
    historical_commitment_hash: str
    historical_capability_proof_hash: str
    fresh_evidence: RequiredControlPreparedEvidence
    changed_governance_fields: tuple[str, ...]


class RCECPreEffectHold(RCECPreEffectError):
    """Even a completed comparison is an unconditional stop, not success."""

    def __init__(self, observation: RCECPreEffectObservation):
        self.observation = observation
        reason = (
            "RCEC_PRE_EFFECT_GOVERNANCE_DRIFT_UNRESOLVED"
            if observation.changed_governance_fields
            else "RCEC_PRE_EFFECT_INTEGRATION_NOT_AVAILABLE"
        )
        super().__init__(reason)


# Exhaustively partition the current prepared fields. Future schema expansion
# must be reviewed rather than silently treated as a permitted difference.
_STABLE = frozenset({
    "control_type", "profile_id", "profile_digest", "policy_epoch", "route_id",
    "effect_boundary_id", "required_policy_id", "required_policy_digest", "required",
    "authorization_id", "authorization_hash", "execution_intent_id",
    "execution_intent_hash", "bind_context_hash", "idempotency_key",
    "endpoint_identity_binding_digest", "target_configuration_digest",
    "credential_reference_digest", "credential_scope_binding_digest",
    "capability_class", "evidence_digest", "verifier_id", "verifier_policy_id",
    "verifier_policy_hash", "verifier_trust_policy_id", "verifier_trust_policy_hash",
    "evidence_valid_until",
})
_GOVERNANCE = frozenset({
    "current_runtime_risk_hash", "current_authority_proof_digest",
    "current_human_approval_proof_digest", "current_runtime_authority_digest",
})
_FRESH = frozenset({"verification_time", "verification_proof_hash"})


async def rehearse_required_control_pre_effect(
    artifact: Any,
    *,
    presented_historical_record: RCECConsumptionRecordV2,
    expected_historical_body: RequiredControlCommitmentBody,
    issuance_source_inputs: NativeAuthorizationSourceInputs,
    governance_inputs: RealBindAuthorizationGovernanceInputs,
    trust_inputs: BindAuthorizationTrustInputs,
    current_source_inputs: NativeAuthorizationSourceInputs,
    current_runtime_risk_packet: Any,
    now: datetime,
    profiles: tuple[RequiredControlDeploymentProfile, ...],
    expected: RequiredControlExpectedContext,
    raw_capability_evidence: ReconciliationCapabilityEvidence,
    capability_verifier: ReconciliationCapabilityEvidenceVerifier,
    capability_trust_policy: ReconciliationCapabilityVerifierTrustPolicy,
) -> NoReturn:
    """Verify a comparison, then always stop. No successful return path.

    The historical body MUST NOT be reconstructed from the presented record.
    This isolated helper cannot attest that independence or establish a
    trusted clock. Inputs/verifier are review-owned, not request data.
    Fresh governance hashes are observed, not accepted as semantic continuity.
    """
    try:
        checked = verify_rcec_consumption_record_v2(
            presented_historical_record,
            expected_historical_body=expected_historical_body,
        )
        historical = checked.required_control_commitment
    except Exception:
        raise RCECPreEffectError("RCEC_PRE_EFFECT_HISTORY_INVALID") from None

    try:
        current = datetime.fromisoformat(canonical_timestamp(now))
        if not (
            datetime.fromisoformat(historical.consumed_at)
            < current
            < datetime.fromisoformat(historical.evidence_valid_until)
        ):
            raise ValueError("outside historical validity window")
    except Exception:
        raise RCECPreEffectError("RCEC_PRE_EFFECT_CLOCK_OR_EXPIRY_INVALID") from None

    try:
        if type(raw_capability_evidence) is not ReconciliationCapabilityEvidence:
            raise ValueError("raw evidence required")
        raw = ReconciliationCapabilityEvidence.model_validate(
            raw_capability_evidence.model_dump(mode="python")
        )
        if raw.deterministic_digest() != historical.evidence_digest:
            raise ValueError("historical evidence mismatch")
        # Invoke the verifier now; a previous seal or serialized proof is
        # never accepted as an argument to this boundary.
        proof = verify_reconciliation_capability_evidence_to_proof(
            raw,
            verifier=capability_verifier,
            trust_policy=capability_trust_policy,
            verified_at=current,
        )
        if datetime.fromisoformat(proof.verified_at) != current:
            raise ValueError("fresh proof clock mismatch")
        if proof.verification_proof_hash == historical.verification_proof_hash:
            raise ValueError("historical proof reused")
    except Exception:
        raise RCECPreEffectError("RCEC_PRE_EFFECT_FRESH_CAPABILITY_INVALID") from None

    try:
        fresh = await prepare_required_control_evidence(
            artifact,
            issuance_source_inputs=issuance_source_inputs,
            governance_inputs=governance_inputs,
            trust_inputs=trust_inputs,
            current_source_inputs=current_source_inputs,
            current_runtime_risk_packet=current_runtime_risk_packet,
            now=current,
            profiles=profiles,
            expected=expected,
            reconciliation_capability_proof=proof,
            reconciliation_capability_trust_policy=capability_trust_policy,
        )
        if type(fresh) is not RequiredControlPreparedEvidence:
            raise ValueError("unexpected prepared type")
        fresh = RequiredControlPreparedEvidence.model_validate(
            fresh.model_dump(mode="python")
        )
        if (
            fresh.verification_time != canonical_timestamp(current)
            or fresh.verification_proof_hash != proof.verification_proof_hash
        ):
            raise ValueError("fresh observation mismatch")
    except Exception:
        raise RCECPreEffectError("RCEC_PRE_EFFECT_CURRENT_CHECK_FAILED") from None

    if (
        set(RequiredControlPreparedEvidence.model_fields)
        != _STABLE | _GOVERNANCE | _FRESH | {"format_version"}
        or set(RequiredControlCommitmentBody.model_fields)
        != _STABLE | _GOVERNANCE | _FRESH | {"format_version", "consumed_at"}
    ):
        raise RCECPreEffectError("RCEC_PRE_EFFECT_SCHEMA_UNREVIEWED")
    if any(getattr(fresh, key) != getattr(historical, key) for key in _STABLE):
        raise RCECPreEffectError("RCEC_PRE_EFFECT_STABLE_LINEAGE_MISMATCH")
    if (
        (fresh.current_human_approval_proof_digest is None)
        != (historical.current_human_approval_proof_digest is None)
    ):
        raise RCECPreEffectError("RCEC_PRE_EFFECT_APPROVAL_REQUIREMENT_CHANGED")

    changed = tuple(sorted(
        key for key in _GOVERNANCE
        if getattr(fresh, key) != getattr(historical, key)
    ))
    # Do not interpret changed timestamp-bearing hashes as accepted semantics.
    # Even identical hashes and valid fresh capability cannot mint authority.
    raise RCECPreEffectHold(RCECPreEffectObservation(
        historical_consumption_id=checked.consumption_id,
        historical_consumption_hash=checked.consumption_hash,
        historical_commitment_hash=historical.commitment_hash,
        historical_capability_proof_hash=historical.verification_proof_hash,
        fresh_evidence=fresh,
        changed_governance_fields=changed,
    ))
