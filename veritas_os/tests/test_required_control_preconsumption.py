"""Native signed-source and sealed-capability rehearsal; no consumption."""
from datetime import timedelta

import pytest

from veritas_os.governance.reconciliation_capability_evidence import (
    ReconciliationCapabilityClass,
    VerifiedReconciliationCapabilityEvidence,
)
from veritas_os.policy import native_bind_authorization_consumption as native
from veritas_os.policy.required_control_deployment_profile import (
    RequiredControlDeploymentProfile,
    RequiredControlExpectedContext,
    RequiredControlProfileError,
)
from veritas_os.policy.required_control_preconsumption import (
    prepare_required_control_evidence,
    rehearse_required_control_preconsumption,
)
from veritas_os.tests.test_reconciliation_capability_consumption_gate import (
    _current_context,
    _evidence,
    _proof,
    _trust_policy,
    api_risk_source as api_risk_source_fixture,
    consumable as consumable_fixture,
    issued as issued_fixture,
)

pytestmark = pytest.mark.slow
api_risk_source = api_risk_source_fixture
consumable = consumable_fixture
issued = issued_fixture


def inputs(original, capability=ReconciliationCapabilityClass.AUTHORITATIVE_QUERY):
    context = _current_context(original)
    now = original["now"]
    trust = _trust_policy()
    evidence = _evidence(original, capability_class=capability)
    proof = _proof(evidence, verified_at=now, trust_policy=trust)
    profile = RequiredControlDeploymentProfile.model_validate({
        "format_version": "rcec-deployment-profile/v1",
        "profile_id": "required-lab",
        "policy_epoch": 1,
        "route_id": "rehearsal-only",
        "effect_boundary_id": "no-effect",
        "operation_id": context.execution_intent["intended_action"],
        "endpoint_identity_binding_digest": context.endpoint_identity_binding_digest,
        "credential_scope_binding_digest": context.credential_scope_binding_digest,
        "valid_from": (now - timedelta(seconds=1)).isoformat(),
        "valid_until": (now + timedelta(seconds=30)).isoformat(),
        "policy": {
            "format_version": "rcec-required-policy/v1",
            "policy_id": "required-capability",
            "required": True,
            "target_configuration_digest": evidence.target_configuration_digest,
            "verifier_id": proof.verifier_id,
            "verifier_policy_id": proof.verifier_policy_id,
            "verifier_policy_hash": proof.verifier_policy_hash,
            "evidence_digest": proof.evidence_digest,
            "verifier_trust_policy_id": trust.policy_id,
            "verifier_trust_policy_hash": trust.deterministic_hash(),
        },
    })
    expected = RequiredControlExpectedContext(
        profile_id=profile.profile_id,
        profile_digest=profile.digest(),
        policy_epoch=profile.policy_epoch,
        route_id=profile.route_id,
        effect_boundary_id=profile.effect_boundary_id,
        operation_id=profile.operation_id,
        endpoint_identity_binding_digest=profile.endpoint_identity_binding_digest,
        credential_scope_binding_digest=profile.credential_scope_binding_digest,
        target_configuration_digest=profile.policy.target_configuration_digest,
    )
    return {
        **original, "profiles": (profile,), "expected": expected,
        "reconciliation_capability_proof": proof,
        "reconciliation_capability_trust_policy": trust,
    }


@pytest.fixture
def no_writes(monkeypatch):
    calls = []

    async def forbidden(*args, **kwargs):
        calls.append("write")
        raise AssertionError("consumption forbidden")

    for store in (
        native.InMemoryAtomicAuthorizationConsumptionStore,
        native.PostgresAtomicAuthorizationConsumptionStore,
    ):
        monkeypatch.setattr(store, "consume_once", forbidden)
    yield
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("capability", [
    ReconciliationCapabilityClass.AUTHORITATIVE_QUERY,
    ReconciliationCapabilityClass.AUTHORITATIVE_EVIDENCE,
])
async def test_valid_native_and_sealed_proof_stop_at_persistence_hold(
    consumable, no_writes, capability,
):
    artifact, original, _ = consumable
    with pytest.raises(native.NativeAuthorizationConsumptionError, match="RCEC_ATOMIC_PERSISTENCE_NOT_AVAILABLE"):
        await rehearse_required_control_preconsumption(artifact, **inputs(original, capability))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,reason", [
    ("missing", "VERIFIED_PROOF_REQUIRED"),
    ("unsealed", "RECONCILIATION_CAPABILITY_REJECTED"),
    ("missing_trust", "TRUST_POLICY_REQUIRED"),
    ("wrong_trust", "TRUST_POLICY_MISMATCH"),
])
async def test_required_capability_cannot_be_omitted(consumable, no_writes, mode, reason):
    artifact, original, _ = consumable
    args = inputs(original)
    key = "reconciliation_capability_proof"
    if mode == "missing":
        args[key] = None
    elif mode == "unsealed":
        args[key] = VerifiedReconciliationCapabilityEvidence.model_validate(
            args[key].model_dump(mode="python")
        )
    elif mode == "missing_trust":
        args["reconciliation_capability_trust_policy"] = None
    else:
        args["reconciliation_capability_trust_policy"] = _trust_policy(policy_id="other")
    with pytest.raises(native.NativeAuthorizationConsumptionError, match=reason):
        await rehearse_required_control_preconsumption(artifact, **args)


@pytest.mark.asyncio
async def test_missing_registry_refused(consumable, no_writes):
    artifact, original, _ = consumable
    args = inputs(original)
    args["profiles"] = ()
    with pytest.raises(RequiredControlProfileError, match="REGISTRY_REQUIRED"):
        await rehearse_required_control_preconsumption(artifact, **args)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", [
    "operation_id", "endpoint_identity_binding_digest", "credential_scope_binding_digest",
])
async def test_even_consistent_profile_and_pin_must_match_native_context(
    consumable, no_writes, field,
):
    artifact, original, _ = consumable
    args = inputs(original)
    value = "wrong-action" if field == "operation_id" else "0" * 64
    profile = args["profiles"][0].model_copy(update={field: value})
    args["profiles"] = (profile,)
    args["expected"] = args["expected"].model_copy(update={
        field: value, "profile_digest": profile.digest(),
    })
    with pytest.raises(native.NativeAuthorizationConsumptionError, match="RCEC_NATIVE_CONTEXT_MISMATCH"):
        await rehearse_required_control_preconsumption(artifact, **args)


@pytest.mark.asyncio
async def test_tampered_native_signature_or_context_refused(consumable, no_writes):
    artifact, original, _ = consumable
    args = inputs(original)
    with pytest.raises(ValueError) as caught:
        await rehearse_required_control_preconsumption(
            artifact.model_copy(update={"bind_context_hash": "0" * 64}), **args
        )
    assert "RCEC_ATOMIC_PERSISTENCE_NOT_AVAILABLE" not in str(caught.value)


@pytest.mark.asyncio
async def test_backdated_clock_refused(consumable, no_writes):
    artifact, original, _ = consumable
    args = inputs(original)
    args["now"] = original["governance_inputs"].verification_now - timedelta(seconds=1)
    with pytest.raises(native.NativeAuthorizationConsumptionError, match="CLOCK_BEFORE_ISSUANCE"):
        await rehearse_required_control_preconsumption(artifact, **args)


@pytest.mark.asyncio
async def test_no_optional_policy_or_store_argument(consumable, no_writes):
    artifact, original, _ = consumable
    args = inputs(original)
    with pytest.raises(TypeError):
        await rehearse_required_control_preconsumption(
            artifact, **args, reconciliation_capability_policy=None
        )
    with pytest.raises(TypeError):
        await rehearse_required_control_preconsumption(
            artifact, **args, consumption_store=None
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("capability", [
    ReconciliationCapabilityClass.AUTHORITATIVE_QUERY,
    ReconciliationCapabilityClass.AUTHORITATIVE_EVIDENCE,
])
async def test_prepared_evidence_binds_verified_inputs_without_consumption(
    consumable, no_writes, capability,
):
    artifact, original, _ = consumable
    args = inputs(original, capability)
    result = await prepare_required_control_evidence(artifact, **args)
    proof = args["reconciliation_capability_proof"]
    profile = args["profiles"][0]
    assert result.format_version == "required-control-prepared-evidence/v1"
    assert result.authorization_id == artifact.authorization_id
    assert result.authorization_hash == artifact.authorization_hash
    assert result.execution_intent_id == artifact.execution_intent_id
    assert result.execution_intent_hash == artifact.execution_intent_hash
    assert result.bind_context_hash == artifact.bind_context_hash
    assert result.idempotency_key == artifact.idempotency_key
    assert result.profile_digest == profile.digest()
    assert result.required_policy_digest == profile.policy.digest()
    assert result.evidence_digest == proof.evidence_digest
    assert result.verification_proof_hash == proof.verification_proof_hash
    assert result.capability_class == capability.value
    assert result.current_runtime_risk_hash == original["current_runtime_risk_packet"].packet_hash
    assert result.verification_time == original["now"].isoformat()
    assert result.evidence_valid_until == proof.evidence.valid_until
    assert "consumed_at" not in result.model_dump()
    assert "commitment_hash" not in result.model_dump()
    assert "execution_permission" not in result.model_dump()
    from veritas_os.policy.required_control_evidence_commitment import (
        build_required_control_commitment,
        RCECValidationError,
    )
    with pytest.raises(RCECValidationError, match="BODY_TYPE_INVALID"):
        build_required_control_commitment(result)


@pytest.mark.asyncio
async def test_preparation_refuses_unsealed_proof(consumable, no_writes):
    artifact, original, _ = consumable
    args = inputs(original)
    args["reconciliation_capability_proof"] = (
        VerifiedReconciliationCapabilityEvidence.model_validate(
            args["reconciliation_capability_proof"].model_dump(mode="python")
        )
    )
    with pytest.raises(native.NativeAuthorizationConsumptionError, match="RECONCILIATION_CAPABILITY_REJECTED"):
        await prepare_required_control_evidence(artifact, **args)
