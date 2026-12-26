"""Synthetic historical commitment plus native current inputs, never effects."""
import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest

from scripts.validation.rcec_historical_current_capability_rehearsal import (
    RCECPreEffectCompositionError, RCECPreEffectCompositionHold,
    rehearse_historical_current_capability,
)
from veritas_os.governance.reconciliation_capability_evidence import (
    ReconciliationCapabilityClass, ReconciliationCapabilityVerificationResult,
)
from veritas_os.policy.rcec_consumption_record_v2 import build_rcec_consumption_record_v2
from veritas_os.policy.required_control_evidence_commitment import RequiredControlCommitmentBody
from veritas_os.policy.required_control_pre_effect import _STABLE
from veritas_os.policy.required_control_preconsumption import prepare_required_control_evidence
from veritas_os.tests.test_native_bind_authorization_consumption import _fresh
from veritas_os.tests.test_reconciliation_capability_consumption_gate import (
    _ControlledVerifier, _trust_policy,
)
from veritas_os.tests.test_required_control_preconsumption import inputs
from veritas_os.tests.test_rcec_current_inputs_rehearsal import (
    combined, no_write, consumable, issued, api_risk_source,
)

pytestmark = pytest.mark.slow


class CountingVerifier(_ControlledVerifier):
    def __init__(self, mode="valid"):
        super().__init__()
        self.mode = mode
        self.calls = []

    def verify(self, evidence):
        self.calls.append(evidence.deterministic_digest())
        if self.mode == "reject":
            return ReconciliationCapabilityVerificationResult(verified=False)
        if self.mode == "error":
            raise RuntimeError("sensitive fixture detail")
        if self.mode == "cancel":
            raise asyncio.CancelledError()
        return super().verify(evidence)


async def scenario(consumable, capability=ReconciliationCapabilityClass.AUTHORITATIVE_QUERY,
                   short_profile=False):
    artifact, original, issuance = consumable
    later = original["now"] + timedelta(seconds=1)
    risk, source = _fresh(issuance, later)
    current = {**original, "now": later, "current_runtime_risk_packet": risk,
               "current_source_inputs": source}
    _, opts, _, _ = combined((artifact, current, issuance))
    op = opts["operation_pin"]
    # Synthetic historical body prepared from real native fixtures BEFORE
    # constructing its v2 record. No database write or provenance claim.
    historical_args = inputs(original, capability)
    profile = historical_args["profiles"][0].model_copy(update={
        "profile_id": op.profile_id, "route_id": op.route_id, "policy_epoch": op.policy_epoch,
        **({"valid_until": (later+timedelta(milliseconds=110)).isoformat()} if short_profile else {}),
    })
    expected = historical_args["expected"].model_copy(update={
        "profile_id": profile.profile_id, "route_id": profile.route_id,
        "policy_epoch": profile.policy_epoch, "profile_digest": profile.digest(),
    })
    historical_args.update(profiles=(profile,), expected=expected)
    prepared = await prepare_required_control_evidence(artifact, **historical_args)
    historical = RequiredControlCommitmentBody.model_validate({
        **prepared.model_dump(mode="python", exclude={"format_version"}),
        "format_version": "required-control-evidence-commitment/v1",
        "consumed_at": original["now"].isoformat(),
    })
    presented = build_rcec_consumption_record_v2(historical)
    opts.pop("historical_consumed_at")
    old_proof = historical_args["reconciliation_capability_proof"]
    verifier = CountingVerifier()
    opts.update(
        presented_historical_record=presented, expected_historical_body=historical,
        profiles=(profile,), expected_profile=expected, raw_capability_evidence=old_proof.evidence,
        capability_verifier=verifier,
        capability_trust_policy=historical_args["reconciliation_capability_trust_policy"],
    )
    return artifact, opts, verifier, old_proof


@pytest.mark.asyncio
@pytest.mark.parametrize("capability", [ReconciliationCapabilityClass.AUTHORITATIVE_QUERY,
                                       ReconciliationCapabilityClass.AUTHORITATIVE_EVIDENCE])
async def test_historical_current_and_fresh_capability_always_hold(consumable, no_write, capability):
    artifact, opts, verifier, old_proof = await scenario(consumable, capability)
    record = opts["presented_historical_record"]
    before = record.model_dump_json(), artifact.model_dump_json()
    with pytest.raises(RCECPreEffectCompositionHold) as caught:
        rehearse_historical_current_capability(artifact, **opts)
    o = caught.value.observation
    assert o.disposition == "HOLD"
    assert o.historical_consumption_id == record.consumption_id
    assert o.historical_consumption_hash == record.consumption_hash
    assert o.historical_commitment_hash == record.required_control_commitment.commitment_hash
    assert o.historical_capability_proof_hash == old_proof.verification_proof_hash
    assert o.fresh_capability_proof_hash != old_proof.verification_proof_hash
    assert o.current_risk_hash == opts["current_runtime_risk_packet"].packet_hash
    assert o.current_inputs.authorization_hash == artifact.authorization_hash
    assert o.current_inputs.approval_requirement == artifact.human_approval_requirement_status
    assert set(o.compared_stable_fields) == _STABLE
    assert verifier.calls == [old_proof.evidence_digest]
    assert (record.model_dump_json(), artifact.model_dump_json()) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["missing", "serialized", "other_body", "bad_hash",
                                  "repinned_lineage", "approval_presence", "other_context"])
async def test_history_refusal_precedes_fresh_verifier(consumable, no_write, mode):
    artifact, opts, verifier, _ = await scenario(consumable)
    record = opts["presented_historical_record"]
    body = opts["expected_historical_body"]
    if mode == "missing":
        opts["presented_historical_record"] = None
    elif mode == "serialized":
        opts["presented_historical_record"] = record.model_dump(mode="json")
    elif mode == "bad_hash":
        opts["presented_historical_record"] = record.model_copy(update={"consumption_hash": "0"*64})
    elif mode == "other_body":
        opts["expected_historical_body"] = body.model_copy(update={"route_id": "other"})
    elif mode == "other_context":
        opts["operation_pin"] = replace(opts["operation_pin"], bind_context_hash="0"*64)
    else:
        change = ({"authorization_hash": "0"*64} if mode == "repinned_lineage"
                  else {"current_human_approval_proof_digest": (
                      None if body.current_human_approval_proof_digest is not None else "a"*64
                  )})
        changed = body.model_copy(update=change)
        opts.update(expected_historical_body=changed,
                    presented_historical_record=build_rcec_consumption_record_v2(changed))
    with pytest.raises(RCECPreEffectCompositionError, match="^RCEC_COMPOSITION_HISTORY_REFUSED$"):
        rehearse_historical_current_capability(artifact, **opts)
    assert verifier.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["missing_raw", "old_proof", "changed_evidence",
                                  "empty_registry", "other_profile", "budget", "history_order",
                                  "exact_profile_expiry"])
async def test_profile_evidence_and_clock_reject_before_verifier(consumable, no_write, mode):
    artifact, opts, verifier, old = await scenario(consumable, short_profile=mode == "exact_profile_expiry")
    if mode == "missing_raw":
        opts["raw_capability_evidence"] = None
    elif mode == "old_proof":
        opts["raw_capability_evidence"] = old
    elif mode == "changed_evidence":
        opts["raw_capability_evidence"] = old.evidence.model_copy(update={"evidence_id": "other"})
    elif mode == "empty_registry":
        opts["profiles"] = ()
    elif mode == "other_profile":
        p = opts["profiles"][0].model_copy(update={"effect_boundary_id": "other"})
        opts.update(profiles=(p,), expected_profile=opts["expected_profile"].model_copy(update={
            "effect_boundary_id": p.effect_boundary_id, "profile_digest": p.digest(),
        }))
    elif mode == "budget":
        opts["operation_budget_us"] = 1
    elif mode == "history_order":
        # Equal to the conservative start bound, with a structurally matching record.
        body = opts["expected_historical_body"]
        start = opts["started"]
        equal = start.wall_time-timedelta(microseconds=start.uncertainty_us)
        changed = body.model_copy(update={"consumed_at": equal.isoformat()})
        opts.update(expected_historical_body=changed,
                    presented_historical_record=build_rcec_consumption_record_v2(changed))
    with pytest.raises(RCECPreEffectCompositionError, match="^RCEC_COMPOSITION_PROFILE_OR_CLOCK_REFUSED$"):
        rehearse_historical_current_capability(artifact, **opts)
    assert verifier.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["reject", "error", "wrong_trust", "cancel"])
async def test_fresh_capability_cannot_be_replaced(consumable, no_write, mode):
    artifact, opts, verifier, _ = await scenario(consumable)
    if mode == "wrong_trust":
        opts["capability_trust_policy"] = _trust_policy(verifier_id="other")
    else:
        verifier.mode = mode
    if mode == "cancel":
        with pytest.raises(asyncio.CancelledError):
            rehearse_historical_current_capability(artifact, **opts)
    else:
        with pytest.raises(RCECPreEffectCompositionError, match="^RCEC_COMPOSITION_FRESH_CAPABILITY_REFUSED$") as caught:
            rehearse_historical_current_capability(artifact, **opts)
        assert "sensitive" not in str(caught.value)
    assert len(verifier.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["issuer", "authority", "approval", "stable_endpoint",
                                  "stable_credential", "stable_verifier", "stable_capability"])
async def test_fresh_proof_does_not_replace_current_or_stable_lineage(consumable, no_write, mode):
    artifact, opts, verifier, _ = await scenario(consumable)
    if mode == "issuer":
        opts["issuer"] = replace(opts["issuer"], head_record=b"invalid")
    elif mode == "authority":
        opts["authority"] = replace(opts["authority"], raw_status=b"invalid")
    elif mode == "approval":
        a = opts["approval"]
        opts["approval"] = replace(a, raw_status=None if a.raw_status else b"unexpected")
    else:
        field = {
            "stable_endpoint": "endpoint_identity_binding_digest",
            "stable_credential": "credential_reference_digest",
            "stable_verifier": "verifier_policy_hash",
            "stable_capability": "capability_class",
        }[mode]
        body = opts["expected_historical_body"]
        value = ("AUTHORITATIVE_EVIDENCE" if mode == "stable_capability" else "0"*64)
        changed = body.model_copy(update={field: value})
        opts.update(expected_historical_body=changed,
                    presented_historical_record=build_rcec_consumption_record_v2(changed))
    reason = ("CURRENT_INPUTS_REFUSED" if mode in {"issuer", "authority", "approval"}
              else "STABLE_OR_CAPABILITY_REFUSED")
    with pytest.raises(RCECPreEffectCompositionError, match=f"^RCEC_COMPOSITION_{reason}$") as caught:
        rehearse_historical_current_capability(artifact, **opts)
    assert not isinstance(caught.value, RCECPreEffectCompositionHold)
    assert len(verifier.calls) == 1
