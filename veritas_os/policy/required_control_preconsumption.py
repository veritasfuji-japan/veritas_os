"""Required-only native pre-consumption gate; deliberately no write (RCEC-03C).

This dedicated rehearsal entrypoint always stops before consumption. Existing
legacy entrypoints are not enrolled or guarded by this change. The caller
must supply deployment-owned profiles, independent pins/route identity,
verified source inputs and trusted time. No API/request binding is provided.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, NoReturn

from veritas_os.governance.reconciliation_capability_evidence import (
    ReconciliationCapabilityVerifierTrustPolicy,
    VerifiedReconciliationCapabilityEvidence,
)
from veritas_os.policy.live_adapter_bind_authorization_codec import _timestamp
from veritas_os.policy.live_adapter_bind_authorization_contracts import (
    BindAuthorizationTrustInputs,
    RealBindAuthorizationGovernanceInputs,
)
from veritas_os.policy.native_bind_authorization import (
    NativeAuthorizationSourceInputs,
    verify_native_bind_authorization,
)
from veritas_os.policy.native_bind_authorization_consumption import (
    NativeAuthorizationConsumptionError,
    _enforce_reconciliation_capability_before_consumption,
    _recheck_native_consumption_inputs,
)
from veritas_os.policy.required_control_deployment_profile import (
    RequiredControlDeploymentProfile,
    RequiredControlExpectedContext,
)
from veritas_os.policy.required_control_evidence_commitment import (
    RequiredControlPreparedEvidence,
    canonical_timestamp,
)
from veritas_os.policy.required_control_policy_selection import (
    select_required_control_policy,
)


async def prepare_required_control_evidence(
    artifact: Any,
    *,
    issuance_source_inputs: NativeAuthorizationSourceInputs,
    governance_inputs: RealBindAuthorizationGovernanceInputs,
    trust_inputs: BindAuthorizationTrustInputs,
    current_source_inputs: NativeAuthorizationSourceInputs,
    current_runtime_risk_packet: Any,
    now: datetime,
    profiles: tuple[RequiredControlDeploymentProfile, ...],
    expected: RequiredControlExpectedContext,
    reconciliation_capability_proof: VerifiedReconciliationCapabilityEvidence,
    reconciliation_capability_trust_policy: ReconciliationCapabilityVerifierTrustPolicy,
) -> RequiredControlPreparedEvidence:
    """Derive non-authorizing evidence from fresh native and capability checks.

    No consumed_at, consumption record, store or permit is produced.
    Deployment custody and route provenance remain trusted prerequisites.
    """
    if not isinstance(governance_inputs, RealBindAuthorizationGovernanceInputs):
        raise NativeAuthorizationConsumptionError("NABC_GOVERNANCE_INPUTS_REQUIRED")
    current = datetime.fromisoformat(_timestamp(now))
    issued_at = datetime.fromisoformat(_timestamp(governance_inputs.verification_now))
    if current < issued_at:
        raise NativeAuthorizationConsumptionError("NABC_CLOCK_BEFORE_ISSUANCE")

    selected = select_required_control_policy(profiles, expected=expected, now=current)
    authorization = verify_native_bind_authorization(
        artifact,
        source_inputs=issuance_source_inputs,
        governance_inputs=governance_inputs,
        trust_inputs=trust_inputs,
    )
    risk, context, governance = _recheck_native_consumption_inputs(
        authorization,
        governance_inputs=governance_inputs,
        current_source_inputs=current_source_inputs,
        current_runtime_risk_packet=current_runtime_risk_packet,
        current=current,
    )
    profile = selected.profile
    if (
        context.execution_intent.get("intended_action") != profile.operation_id
        or context.endpoint_identity_binding_digest
        != profile.endpoint_identity_binding_digest
        or context.credential_scope_binding_digest
        != profile.credential_scope_binding_digest
    ):
        raise NativeAuthorizationConsumptionError("RCEC_NATIVE_CONTEXT_MISMATCH")

    policy_id, evidence_digest, proof_hash, satisfied = (
        _enforce_reconciliation_capability_before_consumption(
            policy=selected.native_policy,
            proof=reconciliation_capability_proof,
            trust_policy=reconciliation_capability_trust_policy,
            raw_evidence=None,
            current_endpoint_identity_binding_digest=context.endpoint_identity_binding_digest,
            verification_time=current,
        )
    )
    if (
        satisfied is not True
        or policy_id != profile.policy.policy_id
        or evidence_digest != profile.policy.evidence_digest
        or proof_hash is None
    ):
        raise NativeAuthorizationConsumptionError("RCEC_REQUIRED_GATE_UNSATISFIED")
    if reconciliation_capability_proof.evidence.valid_until is None:
        raise NativeAuthorizationConsumptionError("RCEC_EVIDENCE_EXPIRY_REQUIRED")

    proof = reconciliation_capability_proof
    return RequiredControlPreparedEvidence(
        format_version="required-control-prepared-evidence/v1",
        control_type="authoritative_reconciliation",
        profile_id=profile.profile_id,
        profile_digest=selected.profile_digest,
        policy_epoch=profile.policy_epoch,
        route_id=profile.route_id,
        effect_boundary_id=profile.effect_boundary_id,
        required_policy_id=policy_id,
        required_policy_digest=selected.policy_digest,
        required=True,
        authorization_id=authorization.authorization_id,
        authorization_hash=authorization.authorization_hash,
        execution_intent_id=authorization.execution_intent_id,
        execution_intent_hash=authorization.execution_intent_hash,
        bind_context_hash=authorization.bind_context_hash,
        idempotency_key=authorization.idempotency_key,
        endpoint_identity_binding_digest=context.endpoint_identity_binding_digest,
        target_configuration_digest=profile.policy.target_configuration_digest,
        credential_reference_digest=context.credential_reference_digest,
        credential_scope_binding_digest=context.credential_scope_binding_digest,
        capability_class=proof.evidence.capability_class.value,
        evidence_digest=evidence_digest,
        verification_proof_hash=proof_hash,
        verifier_id=proof.verifier_id,
        verifier_policy_id=proof.verifier_policy_id,
        verifier_policy_hash=proof.verifier_policy_hash,
        verifier_trust_policy_id=proof.trust_policy_id,
        verifier_trust_policy_hash=proof.trust_policy_hash,
        verification_time=canonical_timestamp(current),
        evidence_valid_until=canonical_timestamp(
            datetime.fromisoformat(proof.evidence.valid_until)
        ),
        current_runtime_risk_hash=risk.packet_hash,
        current_authority_proof_digest=governance.authority_proof.verification_proof_hash,
        current_human_approval_proof_digest=(
            governance.human_approval_proof.verification_proof_hash
            if governance.human_approval_proof
            else None
        ),
        current_runtime_authority_digest=governance.runtime_result_digest,
    )


async def rehearse_required_control_preconsumption(
    artifact: Any,
    *,
    issuance_source_inputs: NativeAuthorizationSourceInputs,
    governance_inputs: RealBindAuthorizationGovernanceInputs,
    trust_inputs: BindAuthorizationTrustInputs,
    current_source_inputs: NativeAuthorizationSourceInputs,
    current_runtime_risk_packet: Any,
    now: datetime,
    profiles: tuple[RequiredControlDeploymentProfile, ...],
    expected: RequiredControlExpectedContext,
    reconciliation_capability_proof: VerifiedReconciliationCapabilityEvidence,
    reconciliation_capability_trust_policy: ReconciliationCapabilityVerifierTrustPolicy,
) -> NoReturn:
    """Retain the unconditional no-write hold after successful preparation."""
    await prepare_required_control_evidence(
        artifact,
        issuance_source_inputs=issuance_source_inputs,
        governance_inputs=governance_inputs,
        trust_inputs=trust_inputs,
        current_source_inputs=current_source_inputs,
        current_runtime_risk_packet=current_runtime_risk_packet,
        now=now,
        profiles=profiles,
        expected=expected,
        reconciliation_capability_proof=reconciliation_capability_proof,
        reconciliation_capability_trust_policy=reconciliation_capability_trust_policy,
    )
    raise NativeAuthorizationConsumptionError("RCEC_ATOMIC_PERSISTENCE_NOT_AVAILABLE")
