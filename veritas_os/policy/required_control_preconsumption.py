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
from veritas_os.policy.required_control_policy_selection import (
    select_required_control_policy,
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
    """Require native and capability checks, then stop at the persistence hold.

    No store, credential resolver, transport, optional policy, raw evidence
    or previously selected policy is accepted. The final refusal indicates
    checks completed at this boundary, not consumption or authorization to
    proceed. In this rehearsal, operation_id is the verified intended_action;
    route/effect-boundary provenance remains a trusted deployment assumption.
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
    _, context, _ = _recheck_native_consumption_inputs(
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

    # RCEC-04 must introduce atomic commitment persistence before this hold
    # can be replaced. Never call the legacy v1 record writer here.
    raise NativeAuthorizationConsumptionError("RCEC_ATOMIC_PERSISTENCE_NOT_AVAILABLE")
