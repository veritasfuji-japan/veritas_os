"""Synthetic capture projection tests, not historical native source verification."""
from dataclasses import replace
from datetime import datetime
import json

import pytest

from veritas_os.policy.rcec_historical_field_projection import (
    RCECHistoricalProjectionError, RCECHistoricalProjectionHold, RCECHistoricalProjectionPins,
    rehearse_historical_field_projection,
)
from veritas_os.policy.required_control_deployment_profile import (
    RequiredControlDeploymentProfile, RequiredControlExpectedContext,
)
from veritas_os.policy.required_control_evidence_commitment import (
    RequiredControlCommitmentBody, build_required_control_commitment,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex
from veritas_os.tests.test_rcec_historical_capability import bundle as cap_bundle


def canonical(value):
    return canonical_json_dumps(value).encode("utf-8")


def inputs(capability="AUTHORITATIVE_QUERY", approval=True):
    _, _, raw, statement, material, cap, proof = cap_bundle(capability)
    common = dict(deployment_id=cap.deployment_id, authorization_id=cap.authorization_id,
                  authorization_hash=cap.authorization_hash, execution_intent_hash=cap.execution_intent_hash,
                  bind_context_hash=cap.bind_context_hash, source_revision=cap.source_revision,
                  execution_intent_id="intent", idempotency_key="idem")
    native = dict(operation_id="payment", action_contract_digest="a"*64, source_gate_hash="b"*64,
                  approval_status="VERIFIED" if approval else "NOT_REQUIRED")
    issuance = dict(**common, **native, format_version="rcec-historical-issuance-projection/v1",
                    issuance_risk_hash="1"*64, issuance_authority_proof_digest="2"*64,
                    issuance_approval_proof_digest="3"*64 if approval else None,
                    issuance_runtime_authority_digest="4"*64, issued_at="2026-09-20T00:00:00+00:00",
                    valid_from="2026-09-20T00:00:00+00:00", valid_until="2026-09-20T00:01:00+00:00")
    consumption = dict(**common, **native, format_version="rcec-historical-consumption-projection/v1",
                       endpoint_identity_binding_digest=cap.endpoint_digest,
                       credential_reference_digest="5"*64, credential_scope_binding_digest="6"*64,
                       risk_reviewed_at=cap.historical_check_at, risk_recorded_at=cap.historical_check_at,
                       risk_valid_until="2026-09-20T00:00:30+00:00", verification_time=cap.historical_check_at,
                       runtime_risk_hash="7"*64, authority_proof_digest="8"*64,
                       approval_proof_digest="9"*64 if approval else None, runtime_authority_digest="0"*64,
                       risk_requires_approval=approval)
    consumed = dict(**common, format_version="rcec-historical-consumed-at/v1",
                    consumed_at="2026-09-20T00:00:02+00:00")
    profile = RequiredControlDeploymentProfile.model_validate({
        "format_version": "rcec-deployment-profile/v1", "profile_id": "profile", "policy_epoch": 1,
        "route_id": "route", "effect_boundary_id": "boundary", "operation_id": "payment",
        "endpoint_identity_binding_digest": cap.endpoint_digest, "credential_scope_binding_digest": "6"*64,
        "valid_from": "2026-09-20T00:00:00+00:00", "valid_until": "2026-09-20T00:00:20+00:00",
        "policy": {"format_version": "rcec-required-policy/v1", "policy_id": "policy", "required": True,
                   "target_configuration_digest": cap.target_digest, "verifier_id": cap.verifier_id,
                   "verifier_policy_id": cap.verifier_policy_id, "verifier_policy_hash": cap.verifier_policy_hash,
                   "evidence_digest": cap.evidence_sha256, "verifier_trust_policy_id": cap.trust_policy.policy_id,
                   "verifier_trust_policy_hash": cap.trust_policy_hash},
    })
    context = RequiredControlExpectedContext(
        profile_id=profile.profile_id, profile_digest=profile.digest(), policy_epoch=1,
        route_id="route", effect_boundary_id="boundary", operation_id="payment",
        endpoint_identity_binding_digest=cap.endpoint_digest, credential_scope_binding_digest="6"*64,
        target_configuration_digest=cap.target_digest,
    )
    # Independently assembled expected fixture, not from projection output.
    body = {
        "format_version": "required-control-evidence-commitment/v1", "control_type": "authoritative_reconciliation",
        "profile_id": "profile", "profile_digest": profile.digest(), "policy_epoch": 1,
        "route_id": "route", "effect_boundary_id": "boundary", "required_policy_id": "policy",
        "required_policy_digest": profile.policy.digest(), "required": True,
        "authorization_id": cap.authorization_id, "authorization_hash": cap.authorization_hash,
        "execution_intent_id": "intent", "execution_intent_hash": cap.execution_intent_hash,
        "bind_context_hash": cap.bind_context_hash, "idempotency_key": "idem",
        "endpoint_identity_binding_digest": cap.endpoint_digest, "target_configuration_digest": cap.target_digest,
        "credential_reference_digest": "5"*64, "credential_scope_binding_digest": "6"*64,
        "capability_class": capability, "evidence_digest": cap.evidence_sha256,
        "verification_proof_hash": proof.verification_proof_hash, "verifier_id": proof.verifier_id,
        "verifier_policy_id": proof.verifier_policy_id, "verifier_policy_hash": proof.verifier_policy_hash,
        "verifier_trust_policy_id": proof.trust_policy_id, "verifier_trust_policy_hash": proof.trust_policy_hash,
        "verification_time": cap.historical_check_at, "evidence_valid_until": "2026-10-18T00:00:00+00:00",
        "current_runtime_risk_hash": "7"*64, "current_authority_proof_digest": "8"*64,
        "current_human_approval_proof_digest": "9"*64 if approval else None,
        "current_runtime_authority_digest": "0"*64, "consumed_at": consumed["consumed_at"],
    }
    a, b, t = map(canonical, (issuance, consumption, consumed))
    return dict(issuance=a, consumption=b, consumed_at=t, profiles=(profile,),
                capability_evidence=raw, capability_statement=statement, capability_material=material,
                presented_body=canonical(body), pins=RCECHistoricalProjectionPins(
                    sha256_hex(a), sha256_hex(b), sha256_hex(t), context, cap,
                ))


@pytest.mark.parametrize("capability", ["AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE"])
@pytest.mark.parametrize("approval", [True, False])
def test_full_projection_always_hold(capability, approval):
    args = inputs(capability, approval)
    expected = build_required_control_commitment(
        RequiredControlCommitmentBody.model_validate_json(args["presented_body"])
    )
    with pytest.raises(RCECHistoricalProjectionHold, match="^RCEC_HIST_FIELD_PROJECTION_MATCH_HOLD$") as caught:
        rehearse_historical_field_projection(**args)
    obs = caught.value.observation
    assert obs.commitment_hash == expected.commitment_hash
    assert obs.compared_body_fields == len(RequiredControlCommitmentBody.model_fields) == 35
    assert obs.disposition == "HISTORICAL_FIELD_PROJECTION_MATCH_ONLY"
    assert not hasattr(obs, "historical_body")


# All valid mutable fields: a well-formed substituted body must not match.
_CHANGES = {
    "profile_id": "other", "profile_digest": "f"*64, "policy_epoch": 2,
    "route_id": "other", "effect_boundary_id": "other", "required_policy_id": "other",
    "required_policy_digest": "f"*64, "authorization_id": "other", "authorization_hash": "f"*64,
    "execution_intent_id": "other", "execution_intent_hash": "f"*64, "bind_context_hash": "f"*64,
    "idempotency_key": "other", "endpoint_identity_binding_digest": "f"*64,
    "target_configuration_digest": "f"*64, "credential_reference_digest": "f"*64,
    "credential_scope_binding_digest": "f"*64, "capability_class": "AUTHORITATIVE_EVIDENCE",
    "evidence_digest": "f"*64, "verification_proof_hash": "f"*64, "verifier_id": "other",
    "verifier_policy_id": "other", "verifier_policy_hash": "f"*64, "verifier_trust_policy_id": "other",
    "verifier_trust_policy_hash": "f"*64, "verification_time": "2026-09-20T00:00:00+00:00",
    "evidence_valid_until": "2026-10-19T00:00:00+00:00", "current_runtime_risk_hash": "f"*64,
    "current_authority_proof_digest": "f"*64, "current_human_approval_proof_digest": None,
    "current_runtime_authority_digest": "f"*64, "consumed_at": "2026-09-20T00:00:03+00:00",
}


@pytest.mark.parametrize("field,value", list(_CHANGES.items()))
def test_each_valid_changed_body_field_rejected(field, value):
    args = inputs()
    data = json.loads(args["presented_body"])
    assert data[field] != value
    data[field] = value
    # Valid new commitment/hash is still the wrong independently expected body.
    build_required_control_commitment(RequiredControlCommitmentBody.model_validate(data))
    args["presented_body"] = canonical(data)
    with pytest.raises(RCECHistoricalProjectionError, match="^RCEC_HIST_FIELD_PROJECTION_MISMATCH$"):
        rehearse_historical_field_projection(**args)


@pytest.mark.parametrize("field", ["format_version", "control_type", "required"])
def test_fixed_fields_invalid(field):
    args = inputs()
    data = json.loads(args["presented_body"])
    data[field] = False if field == "required" else "other"
    args["presented_body"] = canonical(data)
    with pytest.raises(RCECHistoricalProjectionError, match="^RCEC_HIST_FIELD_BODY_INVALID$"):
        rehearse_historical_field_projection(**args)


def test_missing_each_body_field_rejected():
    args = inputs()
    data = json.loads(args["presented_body"])
    for field in data:
        with pytest.raises(RCECHistoricalProjectionError, match="^RCEC_HIST_FIELD_BODY_INVALID$"):
            rehearse_historical_field_projection(**{
                **args, "presented_body": canonical({k:v for k,v in data.items() if k != field}),
            })


@pytest.mark.parametrize("role,field,value", [
    ("issuance", "operation_id", "other"), ("issuance", "action_contract_digest", "f"*64),
    ("issuance", "source_gate_hash", "f"*64), ("issuance", "issued_at", "2026-09-20T00:00:02+00:00"),
    ("consumption", "execution_intent_hash", "f"*64), ("consumption", "idempotency_key", "other"),
    ("consumption", "risk_reviewed_at", "2026-09-20T00:00:00+00:00"),
    ("consumption", "risk_recorded_at", "2026-09-20T00:00:00+00:00"),
    ("consumption", "risk_requires_approval", False), ("consumption", "approval_proof_digest", None),
    ("consumed_at", "authorization_id", "other"), ("consumed_at", "consumed_at", "2026-09-20T00:01:00+00:00"),
])
def test_rebound_capture_still_requires_cross_role_consistency(role, field, value):
    args = inputs()
    data = json.loads(args[role])
    data[field] = value
    args[role] = canonical(data)
    args["pins"] = replace(args["pins"], **{role + "_sha256": sha256_hex(args[role])})
    with pytest.raises(RCECHistoricalProjectionError, match="^RCEC_HIST_FIELD_INPUT_INVALID$"):
        rehearse_historical_field_projection(**args)


@pytest.mark.parametrize("role", ["issuance", "consumption", "consumed_at"])
def test_raw_capture_pin_rejects_changed_bytes(role):
    args = inputs()
    args[role] += b" "
    with pytest.raises(RCECHistoricalProjectionError, match="^RCEC_HIST_FIELD_INPUT_INVALID$"):
        rehearse_historical_field_projection(**args)


@pytest.mark.parametrize("mode", ["missing", "duplicate", "wrong_pin", "capability_material", "expired_profile"])
def test_policy_capability_mismatch(mode):
    args = inputs()
    if mode == "missing":
        args["profiles"] = ()
    elif mode == "duplicate":
        args["profiles"] *= 2
    elif mode == "wrong_pin":
        ctx = args["pins"].profile_context.model_copy(update={"profile_digest": "f"*64})
        args["pins"] = replace(args["pins"], profile_context=ctx)
    elif mode == "capability_material":
        args["capability_material"] += b"x"
    else:
        profile = args["profiles"][0].model_copy(update={"valid_until": "2026-09-20T00:00:02+00:00"})
        args["profiles"] = (profile,)
        ctx = args["pins"].profile_context.model_copy(update={"profile_digest": profile.digest()})
        args["pins"] = replace(args["pins"], profile_context=ctx)
    with pytest.raises(RCECHistoricalProjectionError, match="^RCEC_HIST_FIELD_POLICY_OR_CAPABILITY_INVALID$"):
        rehearse_historical_field_projection(**args)


def test_coordinated_capture_and_body_rehash_not_accepted_under_original_pin():
    args = inputs()
    capture = json.loads(args["consumption"])
    body = json.loads(args["presented_body"])
    capture["runtime_risk_hash"] = body["current_runtime_risk_hash"] = "f"*64
    args.update(consumption=canonical(capture), presented_body=canonical(body))
    with pytest.raises(RCECHistoricalProjectionError, match="^RCEC_HIST_FIELD_INPUT_INVALID$"):
        rehearse_historical_field_projection(**args)
    # A caller who controls independent pins too can construct matching data.
    # This is intentionally NOT a native provenance verifier.
    args["pins"] = replace(args["pins"], consumption_sha256=sha256_hex(args["consumption"]))
    with pytest.raises(RCECHistoricalProjectionHold):
        rehearse_historical_field_projection(**args)
