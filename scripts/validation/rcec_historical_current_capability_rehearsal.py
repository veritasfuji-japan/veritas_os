"""RCEC-06C3E2: disconnected historical/current and fresh capability composition.

Uses the fixed E1 candidate, not a production gate. Historical expected fields
and current deployment/source pins are separately supplied prerequisites.
No historical-origin claim, DB access, permit, credential or dispatch. Even a
complete comparison raises HOLD; unreviewed governance continuity remains open.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from time import monotonic_ns
from typing import Any, NoReturn

from scripts.validation.rcec_current_inputs_rehearsal import (
    RCECAuthorityInput, RCECApprovalInput, RCECIssuerInput,
    RCECCombinedHold, RCECCombinedObservation, rehearse_current_inputs,
)
from veritas_os.governance.reconciliation_capability_evidence import (
    ReconciliationCapabilityEvidence,
    ReconciliationCapabilityEvidenceVerifier,
    ReconciliationCapabilityVerifierTrustPolicy,
    verify_reconciliation_capability_evidence_to_proof,
)
from veritas_os.policy.live_adapter_bind_authorization_contracts import (
    BindAuthorizationTrustInputs, RealBindAuthorizationGovernanceInputs,
)
from veritas_os.policy.native_bind_authorization import (
    NativeBindAuthorizationArtifact, NativeAuthorizationSourceInputs, _verified_source,
)
from veritas_os.policy.native_bind_authorization_consumption import (
    _enforce_reconciliation_capability_before_consumption,
)
from veritas_os.policy.rcec_consumption_record_v2 import (
    RCECConsumptionRecordV2, verify_rcec_consumption_record_v2,
)
from veritas_os.policy.rcec_current_approval_withdrawal import RCECApprovalOperationPin
from veritas_os.policy.required_control_clock import (
    RCECClockObservation, RCECClockSample, RCECValidityWindow, observe_rcec_clock_window,
    _MAX_CURRENT_SEGMENT_US, _MAX_OPERATION_BUDGET_US,
)
from veritas_os.policy.required_control_deployment_profile import (
    RequiredControlDeploymentProfile, RequiredControlExpectedContext,
)
from veritas_os.policy.required_control_evidence_commitment import (
    RequiredControlCommitmentBody, RequiredControlPreparedEvidence, canonical_timestamp,
)
from veritas_os.policy.required_control_policy_selection import select_required_control_policy
from veritas_os.policy.required_control_pre_effect import _STABLE, _GOVERNANCE, _FRESH


class RCECPreEffectCompositionError(ValueError):
    """Sanitized refusal; never a retry or execution grant."""


@dataclass(frozen=True)
class RCECPreEffectCompositionObservation:
    historical_consumption_id: str
    historical_consumption_hash: str
    historical_commitment_hash: str
    historical_capability_proof_hash: str
    fresh_capability_proof_hash: str
    current_risk_hash: str
    current_inputs: RCECCombinedObservation
    compared_stable_fields: tuple[str, ...]
    disposition: str = "HOLD"


class RCECPreEffectCompositionHold(RCECPreEffectCompositionError):
    def __init__(self, observation: RCECPreEffectCompositionObservation):
        self.observation = observation
        super().__init__("RCEC_PRE_EFFECT_COMPOSITION_HOLD")


def rehearse_historical_current_capability(
    artifact: NativeBindAuthorizationArtifact, *,
    presented_historical_record: RCECConsumptionRecordV2,
    expected_historical_body: RequiredControlCommitmentBody,
    issuance_source_inputs: NativeAuthorizationSourceInputs,
    issuance_governance_inputs: RealBindAuthorizationGovernanceInputs,
    trust_inputs: BindAuthorizationTrustInputs,
    current_source_inputs: NativeAuthorizationSourceInputs,
    current_governance_inputs: RealBindAuthorizationGovernanceInputs,
    current_runtime_risk_packet: Any,
    operation_pin: RCECApprovalOperationPin,
    issuer: RCECIssuerInput,
    authority: RCECAuthorityInput,
    approval: RCECApprovalInput,
    profiles: tuple[RequiredControlDeploymentProfile, ...],
    expected_profile: RequiredControlExpectedContext,
    raw_capability_evidence: ReconciliationCapabilityEvidence,
    capability_verifier: ReconciliationCapabilityEvidenceVerifier,
    capability_trust_policy: ReconciliationCapabilityVerifierTrustPolicy,
    started: RCECClockSample,
    acquired: RCECClockSample,
    finished: RCECClockSample,
    operation_budget_us: int,
) -> NoReturn:
    """Compare history then invoke fresh capability and raw current-input checks.

    The record is checked against separately supplied expected history, not
    used to reconstruct that expectation. The consumed_at coordinate used
    by every component is from the compared commitment, not another caller
    timestamp. It remains a synthetic consumption claim in this rehearsal.

    The named profile/capability windows extend E1's timing checks; the full
    native/control/source timing roster and trusted acquisition are not
    established. No new native proof is returned and no changed governance
    digest is accepted as semantic continuity.
    """
    try:
        if (
            type(artifact) is not NativeBindAuthorizationArtifact
            or type(operation_pin) is not RCECApprovalOperationPin
            or set(RequiredControlPreparedEvidence.model_fields)
            != _STABLE | _GOVERNANCE | _FRESH | {"format_version"}
            or set(RequiredControlCommitmentBody.model_fields)
            != _STABLE | _GOVERNANCE | _FRESH | {"format_version", "consumed_at"}
        ):
            raise ValueError("unreviewed schema or input")
        checked = verify_rcec_consumption_record_v2(
            presented_historical_record, expected_historical_body=expected_historical_body,
        )
        historical = checked.required_control_commitment
        consumed = datetime.fromisoformat(historical.consumed_at)
        current = acquired.wall_time
        if (
            (historical.authorization_id, historical.authorization_hash,
             historical.execution_intent_id, historical.execution_intent_hash,
             historical.bind_context_hash, historical.idempotency_key)
            != (artifact.authorization_id, artifact.authorization_hash,
                artifact.execution_intent_id, artifact.execution_intent_hash,
                artifact.bind_context_hash, artifact.idempotency_key)
            or (operation_pin.authorization_hash, operation_pin.bind_context_hash)
            != (historical.authorization_hash, historical.bind_context_hash)
            or (operation_pin.route_id, operation_pin.profile_id, operation_pin.policy_epoch)
            != (historical.route_id, historical.profile_id, historical.policy_epoch)
            or (historical.current_human_approval_proof_digest is not None)
            != (artifact.human_approval_requirement_status == "VERIFIED")
            or not datetime.fromisoformat(artifact.valid_from) <= consumed
            < datetime.fromisoformat(artifact.valid_until)
        ):
            raise ValueError("historical lineage")
    except Exception:
        raise RCECPreEffectCompositionError("RCEC_COMPOSITION_HISTORY_REFUSED") from None

    try:
        if type(raw_capability_evidence) is not ReconciliationCapabilityEvidence:
            raise ValueError("raw evidence required")
        raw = ReconciliationCapabilityEvidence.model_validate(
            raw_capability_evidence.model_dump(mode="python")
        )
        selected = select_required_control_policy(
            profiles, expected=expected_profile, now=current,
        )
        profile = selected.profile
        # Profile and evidence must cover both the historical consumption
        # observation and the conservative entire current operation interval.
        profile_start = datetime.fromisoformat(profile.valid_from)
        profile_end = datetime.fromisoformat(profile.valid_until)
        assessed = datetime.fromisoformat(raw.assessed_at)
        expires = datetime.fromisoformat(raw.valid_until)
        if (
            not profile_start <= consumed < profile_end
            or not assessed <= datetime.fromisoformat(historical.verification_time)
            <= consumed < expires
            or raw.deterministic_digest() != historical.evidence_digest
            or canonical_timestamp(expires) != historical.evidence_valid_until
            or (profile.profile_id, selected.profile_digest, profile.policy_epoch,
                profile.route_id, profile.effect_boundary_id, profile.policy.policy_id,
                selected.policy_digest, profile.operation_id)
            != (historical.profile_id, historical.profile_digest, historical.policy_epoch,
                historical.route_id, historical.effect_boundary_id, historical.required_policy_id,
                historical.required_policy_digest, artifact.execution_intent.get("intended_action"))
        ):
            raise ValueError("profile or evidence drift")
        observe_rcec_clock_window(
            started=started, acquired=acquired, finished=finished,
            historical_consumed_at=consumed, operation_budget_us=operation_budget_us,
            validity_windows=(
                RCECValidityWindow("required_profile", profile_start, profile_end, "operation"),
                RCECValidityWindow("capability_evidence", assessed, expires, "operation"),
                RCECValidityWindow(
                    "native_authorization", datetime.fromisoformat(artifact.valid_from),
                    datetime.fromisoformat(artifact.valid_until), "operation",
                ),
            ),
        )
    except Exception:
        raise RCECPreEffectCompositionError("RCEC_COMPOSITION_PROFILE_OR_CLOCK_REFUSED") from None

    try:
        # Do not accept a previous sealed proof, a result or a caller PASS.
        proof = verify_reconciliation_capability_evidence_to_proof(
            raw, verifier=capability_verifier, trust_policy=capability_trust_policy,
            verified_at=current,
        )
        if (
            proof.verified_at != canonical_timestamp(current)
            or proof.verification_proof_hash == historical.verification_proof_hash
            or proof.evidence_digest != historical.evidence_digest
        ):
            raise ValueError("fresh capability")
    except Exception:
        raise RCECPreEffectCompositionError("RCEC_COMPOSITION_FRESH_CAPABILITY_REFUSED") from None

    try:
        rehearse_current_inputs(
            artifact, issuance_source_inputs=issuance_source_inputs,
            issuance_governance_inputs=issuance_governance_inputs, trust_inputs=trust_inputs,
            current_source_inputs=current_source_inputs,
            current_governance_inputs=current_governance_inputs,
            current_runtime_risk_packet=current_runtime_risk_packet,
            operation_pin=operation_pin, issuer=issuer, authority=authority, approval=approval,
            started=started, acquired=acquired, finished=finished,
            historical_consumed_at=consumed, operation_budget_us=operation_budget_us,
        )
    except RCECCombinedHold as matched:
        observation = matched.observation
    except Exception:
        raise RCECPreEffectCompositionError("RCEC_COMPOSITION_CURRENT_INPUTS_REFUSED") from None
    else:
        raise RCECPreEffectCompositionError("RCEC_COMPOSITION_UNEXPECTED_RETURN")

    try:
        if (
            type(observation) is not RCECCombinedObservation
            or observation.disposition != "HOLD"
            or observation.authorization_hash != historical.authorization_hash
            or (observation.approval_requirement == "VERIFIED")
            != (historical.current_human_approval_proof_digest is not None)
            or observation.approval_requirement not in ("VERIFIED", "NOT_REQUIRED")
        ):
            raise ValueError("current observation")
        # Reconstruct the current native source context without invoking a
        # second current revocation checker. E1 already did the native
        # signature, contract, authority and approval recheck from raw inputs.
        risk, final, context = _verified_source(
            current_runtime_risk_packet, current_source_inputs, current_governance_inputs,
        )
        if (
            final.bind_context_hash != historical.bind_context_hash
            or final.exact_bind_context.action_contract_digest != artifact.action_contract_digest
            or context.execution_intent != artifact.execution_intent
            or context.execution_intent_id != historical.execution_intent_id
            or context.execution_intent_hash != historical.execution_intent_hash
            or final.exact_bind_context.gate_packet_hash != artifact.source_gate_hash
        ):
            raise ValueError("current context")
        policy_id, digest, proof_hash, satisfied = _enforce_reconciliation_capability_before_consumption(
            policy=selected.native_policy, proof=proof, trust_policy=capability_trust_policy,
            raw_evidence=None, current_endpoint_identity_binding_digest=context.endpoint_identity_binding_digest,
            verification_time=current,
        )
        if (
            satisfied is not True
            or proof_hash != proof.verification_proof_hash
            or profile.endpoint_identity_binding_digest != context.endpoint_identity_binding_digest
            or profile.credential_scope_binding_digest != context.credential_scope_binding_digest
        ):
            raise ValueError("required native policy gate")
        stable = {
            "control_type": "authoritative_reconciliation",
            "profile_id": profile.profile_id, "profile_digest": selected.profile_digest,
            "policy_epoch": profile.policy_epoch, "route_id": profile.route_id,
            "effect_boundary_id": profile.effect_boundary_id, "required_policy_id": policy_id,
            "required_policy_digest": selected.policy_digest, "required": True,
            "authorization_id": artifact.authorization_id, "authorization_hash": artifact.authorization_hash,
            "execution_intent_id": artifact.execution_intent_id,
            "execution_intent_hash": artifact.execution_intent_hash,
            "bind_context_hash": final.bind_context_hash, "idempotency_key": artifact.idempotency_key,
            "endpoint_identity_binding_digest": context.endpoint_identity_binding_digest,
            "target_configuration_digest": profile.policy.target_configuration_digest,
            "credential_reference_digest": context.credential_reference_digest,
            "credential_scope_binding_digest": context.credential_scope_binding_digest,
            "capability_class": proof.evidence.capability_class.value, "evidence_digest": digest,
            "verifier_id": proof.verifier_id, "verifier_policy_id": proof.verifier_policy_id,
            "verifier_policy_hash": proof.verifier_policy_hash,
            "verifier_trust_policy_id": proof.trust_policy_id,
            "verifier_trust_policy_hash": proof.trust_policy_hash,
            "evidence_valid_until": canonical_timestamp(datetime.fromisoformat(proof.evidence.valid_until)),
        }
        if set(stable) != _STABLE or any(
            getattr(historical, name) != value for name, value in stable.items()
        ):
            raise ValueError("stable lineage")
    except Exception:
        raise RCECPreEffectCompositionError("RCEC_COMPOSITION_STABLE_OR_CAPABILITY_REFUSED") from None

    raise RCECPreEffectCompositionHold(RCECPreEffectCompositionObservation(
        checked.consumption_id, checked.consumption_hash, historical.commitment_hash,
        historical.verification_proof_hash, proof.verification_proof_hash,
        risk.packet_hash, observation, tuple(sorted(stable)),
    ))


class RCECMeasuredCompletionHold(RCECPreEffectCompositionError):
    """Timing-checked diagnostic only, not portable trust or permission."""

    def __init__(
        self, observation: RCECPreEffectCompositionObservation,
        timing: RCECClockObservation,
    ):
        self.observation = observation
        self.timing = timing
        super().__init__("RCEC_MEASURED_COMPLETION_HOLD")


def rehearse_with_measured_completion(
    artifact: NativeBindAuthorizationArtifact, *,
    read_clock: Callable[[], RCECClockSample],
    load_inputs: Callable[[RCECClockSample], dict[str, Any]],
    operation_budget_us: int,
) -> NoReturn:
    """06C3E4: bound the isolated E2 diagnostic by measured completion.

    Own start/acquisition/finish sampling; start before the loader. The
    original E2 receives a conservative planned horizon, NOT a measured
    finish. After its HOLD, obtain an actual finish observation and require
    the complete measured envelope to be inside the checked horizon. Never
    rerun E2 or extend/reset the original budget. Local monotonic duration
    independently bounds the callback and verifier work even if the supplied
    clock understates it. Health, UTC truth and loader independence remain
    deployment assumptions. Only named existing windows are covered.
    Late results are refused, not interrupted. No live gate or new authority.
    """
    if (
        type(operation_budget_us) is not int
        or not 0 < operation_budget_us <= _MAX_OPERATION_BUDGET_US
        or type(artifact) is not NativeBindAuthorizationArtifact
    ):
        raise RCECPreEffectCompositionError("RCEC_MEASURED_INPUTS_REFUSED")
    budget = operation_budget_us
    try:
        local_start = monotonic_ns()
        started = read_clock()
        local_acquired = monotonic_ns()
        acquired = read_clock()
        supplied = load_inputs(acquired)
        if type(supplied) is not dict or set(supplied).intersection({
            "artifact", "started", "acquired", "finished", "operation_budget_us",
        }):
            raise ValueError("reserved timing inputs")
        inputs = dict(supplied)
        body = inputs["expected_historical_body"]
        if type(body) is not RequiredControlCommitmentBody:
            raise ValueError("historical expectation")
        # Snapshot refusal-only bounds before running E2; E2 independently
        # validates the actual historical record and all its existing windows.
        consumed = datetime.fromisoformat(body.consumed_at)
        windows = (RCECValidityWindow(
            "native_authorization", datetime.fromisoformat(artifact.valid_from),
            datetime.fromisoformat(artifact.valid_until), "operation",
        ),)
        initial = observe_rcec_clock_window(
            started=started, acquired=acquired, finished=acquired,
            historical_consumed_at=consumed, validity_windows=windows,
            operation_budget_us=budget,
        )
        remaining = min(
            _MAX_CURRENT_SEGMENT_US,
            budget - max(
                initial.operation_wall_elapsed_us, initial.operation_monotonic_elapsed_us,
            ),
        )
        if remaining <= 0:
            raise ValueError("no remaining budget")
        horizon = replace(
            acquired, wall_time=acquired.wall_time + timedelta(microseconds=remaining),
            monotonic_us=acquired.monotonic_us + remaining,
            uncertainty_us=max(started.uncertainty_us, acquired.uncertainty_us),
        )
        planned = observe_rcec_clock_window(
            started=started, acquired=acquired, finished=horizon,
            historical_consumed_at=consumed, validity_windows=windows,
            operation_budget_us=budget,
        )
    except Exception:
        raise RCECPreEffectCompositionError("RCEC_MEASURED_INPUTS_OR_HORIZON_REFUSED") from None

    try:
        rehearse_historical_current_capability(
            artifact, **inputs, started=started, acquired=acquired,
            finished=horizon, operation_budget_us=budget,
        )
    except RCECPreEffectCompositionHold as held:
        observation = held.observation
    else:
        raise RCECPreEffectCompositionError("RCEC_MEASURED_UNEXPECTED_RETURN")

    try:
        if type(observation) is not RCECPreEffectCompositionObservation or observation.disposition != "HOLD":
            raise ValueError("unexpected observation")
        finished = read_clock()
        local_finished = monotonic_ns()
        if not (
            0 <= local_acquired - local_start
            <= local_finished - local_start <= budget * 1000
            and 0 <= local_finished - local_acquired <= _MAX_CURRENT_SEGMENT_US * 1000
        ):
            raise ValueError("measured local budget")
        measured = observe_rcec_clock_window(
            started=started, acquired=acquired, finished=finished,
            historical_consumed_at=consumed, validity_windows=windows,
            operation_budget_us=budget,
        )
        if not (
            finished.wall_time <= horizon.wall_time
            and finished.monotonic_us <= horizon.monotonic_us
            and planned.operation_lower <= measured.operation_lower
            <= measured.operation_upper <= planned.operation_upper
            and planned.current_lower <= measured.current_lower
            <= measured.current_upper <= planned.current_upper
        ):
            raise ValueError("actual interval exceeds verified horizon")
    except Exception:
        raise RCECPreEffectCompositionError("RCEC_MEASURED_COMPLETION_REFUSED") from None
    raise RCECMeasuredCompletionHold(observation, measured)
