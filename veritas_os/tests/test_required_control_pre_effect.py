"""RCEC-06B isolated native/controlled-verifier rehearsal; no durable claim."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from veritas_os.governance.reconciliation_capability_evidence import (
    ReconciliationCapabilityClass,
    ReconciliationCapabilityVerificationResult,
)
from veritas_os.policy import rcec_postgres_writer
from veritas_os.policy import native_bind_authorization_consumption as native
from veritas_os.policy.rcec_consumption_record_v2 import build_rcec_consumption_record_v2
from veritas_os.policy.required_control_evidence_commitment import RequiredControlCommitmentBody
from veritas_os.policy.required_control_preconsumption import prepare_required_control_evidence
from veritas_os.policy.required_control_pre_effect import (
    RCECPreEffectError,
    RCECPreEffectHold,
    rehearse_required_control_pre_effect,
)
from veritas_os.storage import db
from veritas_os.tests.test_native_bind_authorization_consumption import _fresh, _Revocation
from veritas_os.tests.test_reconciliation_capability_consumption_gate import (
    _ControlledVerifier, _trust_policy,
)
from veritas_os.tests.test_required_control_preconsumption import (
    inputs, api_risk_source as source_fixture, issued as issued_fixture,
    consumable as consumable_fixture,
)

pytestmark = pytest.mark.slow
api_risk_source = source_fixture
issued = issued_fixture
consumable = consumable_fixture


class CountingVerifier(_ControlledVerifier):
    def __init__(self, mode="valid"):
        super().__init__()
        self.calls = []
        self.mode = mode

    def verify(self, evidence):
        self.calls.append(evidence.deterministic_digest())
        if self.mode == "exception":
            raise RuntimeError("sensitive-verifier-detail")
        if self.mode == "cancel":
            raise asyncio.CancelledError()
        if self.mode == "rejected":
            return ReconciliationCapabilityVerificationResult(verified=False)
        return super().verify(evidence)


@pytest.fixture
def forbid_store_and_pool(monkeypatch):
    calls = []

    async def forbidden(*args, **kwargs):
        calls.append("unexpected storage access")
        raise AssertionError("storage forbidden in isolated rehearsal")

    monkeypatch.setattr(db, "get_pool", forbidden)
    monkeypatch.setattr(rcec_postgres_writer, "_persist_rcec_consumption_record", forbidden)
    for store in (
        native.InMemoryAtomicAuthorizationConsumptionStore,
        native.PostgresAtomicAuthorizationConsumptionStore,
    ):
        monkeypatch.setattr(store, "consume_once", forbidden)
    yield calls
    assert not calls


async def scenario(consumable, capability=ReconciliationCapabilityClass.AUTHORITATIVE_QUERY):
    artifact, original, issuance = consumable
    historical_args = inputs(original, capability)
    prepared = await prepare_required_control_evidence(artifact, **historical_args)
    # Synthetic historical encoding from real native fixture preparation;
    # no storage transaction or independent custody is claimed in 06B.
    body = RequiredControlCommitmentBody.model_validate({
        **prepared.model_dump(mode="python", exclude={"format_version"}),
        "format_version": "required-control-evidence-commitment/v1",
        "consumed_at": original["now"].isoformat(),
    })
    record = build_rcec_consumption_record_v2(body)
    current = original["now"] + timedelta(seconds=1)
    risk, source = _fresh(issuance, current)
    old_proof = historical_args.pop("reconciliation_capability_proof")
    trust = historical_args.pop("reconciliation_capability_trust_policy")
    verifier = CountingVerifier()
    args = {
        **historical_args,
        "now": current,
        "current_source_inputs": source,
        "current_runtime_risk_packet": risk,
        "presented_historical_record": record,
        "expected_historical_body": body,
        "raw_capability_evidence": old_proof.evidence,
        "capability_verifier": verifier,
        "capability_trust_policy": trust,
    }
    return artifact, args, verifier, old_proof


@pytest.mark.asyncio
@pytest.mark.parametrize("capability", [
    ReconciliationCapabilityClass.AUTHORITATIVE_QUERY,
    ReconciliationCapabilityClass.AUTHORITATIVE_EVIDENCE,
])
async def test_fresh_native_and_capability_observation_always_holds(
    consumable, forbid_store_and_pool, capability,
):
    artifact, args, verifier, old_proof = await scenario(consumable, capability)
    record = args["presented_historical_record"]
    before = record.model_dump_json()
    signed_before = artifact.model_dump_json()
    with pytest.raises(RCECPreEffectHold, match="^RCEC_PRE_EFFECT_GOVERNANCE_DRIFT_UNRESOLVED$") as caught:
        await rehearse_required_control_pre_effect(artifact, **args)
    observed = caught.value.observation
    assert verifier.calls == [old_proof.evidence_digest]
    assert observed.historical_consumption_id == record.consumption_id
    assert observed.historical_consumption_hash == record.consumption_hash
    assert observed.historical_commitment_hash == record.required_control_commitment.commitment_hash
    assert observed.historical_capability_proof_hash == old_proof.verification_proof_hash
    assert observed.fresh_evidence.verification_proof_hash != old_proof.verification_proof_hash
    assert observed.fresh_evidence.verification_time == args["now"].isoformat()
    assert observed.fresh_evidence.evidence_digest == old_proof.evidence_digest
    assert observed.fresh_evidence.capability_class == capability.value
    assert "current_runtime_risk_hash" in observed.changed_governance_fields
    assert record.model_dump_json() == before
    assert artifact.model_dump_json() == signed_before


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["missing", "swapped", "altered", "legacy"])
async def test_history_rejected_before_fresh_verifier(
    consumable, forbid_store_and_pool, mode,
):
    artifact, args, verifier, _ = await scenario(consumable)
    record = args["presented_historical_record"]
    if mode == "missing":
        args["presented_historical_record"] = None
    elif mode == "legacy":
        args["presented_historical_record"] = record.model_dump(mode="json")
    elif mode == "altered":
        args["presented_historical_record"] = record.model_copy(update={"consumption_hash": "0" * 64})
    else:
        other = args["expected_historical_body"].model_copy(update={"route_id": "other"})
        args["presented_historical_record"] = build_rcec_consumption_record_v2(other)
    with pytest.raises(RCECPreEffectError, match="^RCEC_PRE_EFFECT_HISTORY_INVALID$"):
        await rehearse_required_control_pre_effect(artifact, **args)
    assert verifier.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["equal", "rollback", "naive", "expired"])
async def test_clock_refusal_precedes_verifier(consumable, forbid_store_and_pool, mode):
    artifact, args, verifier, _ = await scenario(consumable)
    body = args["expected_historical_body"]
    if mode == "expired":
        args["now"] = datetime.fromisoformat(body.evidence_valid_until)
    elif mode == "naive":
        args["now"] = args["now"].replace(tzinfo=None)
    else:
        args["now"] = datetime.fromisoformat(body.consumed_at)
        if mode == "rollback":
            args["now"] -= timedelta(seconds=1)
    with pytest.raises(RCECPreEffectError, match="^RCEC_PRE_EFFECT_CLOCK_OR_EXPIRY_INVALID$"):
        await rehearse_required_control_pre_effect(artifact, **args)
    assert verifier.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["missing", "old_seal", "serialized", "replaced", "rejected", "exception", "wrong_trust"])
async def test_fresh_capability_required(consumable, forbid_store_and_pool, mode):
    artifact, args, verifier, old_proof = await scenario(consumable)
    if mode == "missing":
        args["raw_capability_evidence"] = None
    elif mode == "old_seal":
        args["raw_capability_evidence"] = old_proof
    elif mode == "serialized":
        args["raw_capability_evidence"] = old_proof.model_dump(mode="json")
    elif mode == "replaced":
        args["raw_capability_evidence"] = old_proof.evidence.model_copy(update={"evidence_id": "different"})
    elif mode == "wrong_trust":
        args["capability_trust_policy"] = _trust_policy(verifier_id="other")
    else:
        verifier.mode = mode
    with pytest.raises(RCECPreEffectError, match="^RCEC_PRE_EFFECT_FRESH_CAPABILITY_INVALID$") as caught:
        await rehearse_required_control_pre_effect(artifact, **args)
    assert not isinstance(caught.value, RCECPreEffectHold)
    assert "sensitive" not in str(caught.value)
    assert len(verifier.calls) == (1 if mode in {"rejected", "exception", "wrong_trust"} else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["revoked", "stale", "unavailable", "stale_risk", "missing_profile", "tampered_signature"])
async def test_native_current_gate_refusal(consumable, forbid_store_and_pool, mode):
    artifact, args, verifier, _ = await scenario(consumable)
    if mode in {"revoked", "stale", "unavailable"}:
        gov = args["governance_inputs"]
        args["governance_inputs"] = replace(gov, authority_revocation_checker=_Revocation(gov, mode))
    elif mode == "stale_risk":
        args["current_runtime_risk_packet"] = consumable[1]["current_runtime_risk_packet"]
        args["current_source_inputs"] = consumable[1]["current_source_inputs"]
    elif mode == "missing_profile":
        args["profiles"] = ()
    else:
        artifact = artifact.model_copy(update={"bind_context_hash": "0" * 64})
    with pytest.raises(RCECPreEffectError, match="^RCEC_PRE_EFFECT_CURRENT_CHECK_FAILED$"):
        await rehearse_required_control_pre_effect(artifact, **args)
    assert len(verifier.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("policy_epoch", 2), ("route_id", "other-route")])
async def test_consistently_repinned_profile_still_cannot_replace_history(
    consumable, forbid_store_and_pool, field, value,
):
    artifact, args, verifier, _ = await scenario(consumable)
    profile = args["profiles"][0].model_copy(update={field: value})
    args["profiles"] = (profile,)
    args["expected"] = args["expected"].model_copy(update={field: value, "profile_digest": profile.digest()})
    with pytest.raises(RCECPreEffectError, match="^RCEC_PRE_EFFECT_STABLE_LINEAGE_MISMATCH$"):
        await rehearse_required_control_pre_effect(artifact, **args)
    assert len(verifier.calls) == 1


@pytest.mark.asyncio
async def test_cancellation_does_not_turn_into_completed_rehearsal(
    consumable, forbid_store_and_pool,
):
    artifact, args, verifier, _ = await scenario(consumable)
    verifier.mode = "cancel"
    with pytest.raises(asyncio.CancelledError):
        await rehearse_required_control_pre_effect(artifact, **args)
    assert len(verifier.calls) == 1
