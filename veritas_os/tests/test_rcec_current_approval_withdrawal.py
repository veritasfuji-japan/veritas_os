"""06C3D synthetic signed source, real native fixture rechecks, never effects."""
from dataclasses import replace
from datetime import timedelta
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from veritas_os.policy import native_bind_authorization_consumption as native
from veritas_os.policy.rcec_current_approval_withdrawal import (
    RCECApprovalOperationPin, RCECApprovalSourcePin, RCECApprovalWithdrawalError,
    rehearse_current_approval_withdrawal,
)
from veritas_os.policy.required_control_clock import RCECClockSample
from veritas_os.security.hash import canonical_json_dumps, sha256_hex
from veritas_os.tests.test_native_bind_authorization_consumption import (
    consumable as consumable_fixture, issued as issued_fixture,
    api_risk_source as source_fixture,
)

pytestmark = pytest.mark.slow
consumable = consumable_fixture
issued = issued_fixture
api_risk_source = source_fixture
DOMAIN = b"veritas.rcec-current-approval-withdrawal/v1\x00"


def canonical(value):
    return canonical_json_dumps(value).encode("utf-8")


def sign(payload, key, domain=DOMAIN):
    return canonical({"payload": payload, "signature_ed25519": key.sign(domain+canonical(payload)).hex()})


@pytest.fixture
def no_write(monkeypatch):
    calls = []

    async def forbidden(*args, **kwargs):
        calls.append("write")
        raise AssertionError("no consumption permitted")

    for store in (native.InMemoryAtomicAuthorizationConsumptionStore,
                  native.PostgresAtomicAuthorizationConsumptionStore):
        monkeypatch.setattr(store, "consume_once", forbidden)
    yield
    assert not calls


def bundle(consumable):
    artifact, original, _ = consumable
    now = original["now"]
    gov = original["governance_inputs"]
    current_gov = replace(gov, verification_now=now)
    pin = RCECApprovalOperationPin(
        "synthetic-deployment", "rehearsal", "fixture-profile", 1,
        artifact.authorization_hash, artifact.bind_context_hash,
    )
    health = now-timedelta(seconds=2)
    options = dict(
        issuance_source_inputs=original["issuance_source_inputs"],
        issuance_governance_inputs=gov, trust_inputs=original["trust_inputs"],
        current_source_inputs=original["current_source_inputs"],
        current_governance_inputs=current_gov,
        current_runtime_risk_packet=original["current_runtime_risk_packet"],
        operation_pin=pin, source_pin=None, raw_status=None,
        source_material=None, signed_receipt_bytes=None,
        started=RCECClockSample(now-timedelta(milliseconds=200), 0, health, 10_000),
        acquired=RCECClockSample(now, 200_000, health, 10_000),
        finished=RCECClockSample(now+timedelta(milliseconds=100), 300_000, health, 10_000),
        historical_consumed_at=now-timedelta(milliseconds=500),
        operation_budget_us=1_000_000,
    )
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    if artifact.human_approval_requirement_status == "NOT_REQUIRED":
        return artifact, options, key, None
    risk, _, outcome = native._recheck_native_consumption_inputs(
        artifact, governance_inputs=current_gov,
        current_source_inputs=options["current_source_inputs"],
        current_runtime_risk_packet=options["current_runtime_risk_packet"], current=now,
    )
    proof = outcome.human_approval_proof
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    material = b"synthetic withdrawal status source"
    receipt = canonical(gov.signed_human_approval_artifact)
    source = RCECApprovalSourcePin(
        "fixture-source", "v1", "a"*64, 2, sha256_hex(pub), pub,
        sha256_hex(material), "fixture-request", "b"*64, 30,
    )
    payload = {
        "format_version": "veritas.rcec-current-approval-withdrawal/v1",
        "phase": "CURRENT_PRE_EFFECT", "key_purpose": "CURRENT_APPROVAL_WITHDRAWAL",
        "query": {
            "deployment_id": pin.deployment_id, "route_id": pin.route_id,
            "profile_id": pin.profile_id, "policy_epoch": pin.policy_epoch,
            "authorization_id": artifact.authorization_id,
            "authorization_hash": artifact.authorization_hash,
            "execution_intent_id": artifact.execution_intent_id,
            "execution_intent_hash": artifact.execution_intent_hash,
            "bind_context_hash": artifact.bind_context_hash,
            "idempotency_key": artifact.idempotency_key,
            "action_contract_digest": artifact.action_contract_digest,
            "runtime_risk_hash": risk.packet_hash,
            "subject_id": proof.receipt.approval_receipt_id,
            "receipt_hash": proof.receipt_hash,
            "signed_receipt_sha256": sha256_hex(receipt),
            "approval_signer_policy_hash": proof.signer_policy_hash,
            "approval_verifier_policy_hash": proof.verifier_policy_hash,
            "as_of": now.isoformat(),
            "source_identity": source.source_identity, "source_version": source.source_version,
            "source_policy_sha256": source.source_policy_sha256,
            "source_epoch": source.source_epoch, "source_key_sha256": source.source_key_sha256,
            "source_material_sha256": source.source_material_sha256,
            "request_id": source.request_id, "challenge": source.challenge,
        },
        "status": {"state": "NOT_WITHDRAWN", "reason": "synthetic",
                   "observed_at": now.isoformat(),
                   "valid_from": (now-timedelta(seconds=1)).isoformat(),
                   "valid_until": (now+timedelta(seconds=2)).isoformat()},
    }
    options.update(source_pin=source, source_material=material,
                   signed_receipt_bytes=receipt, raw_status=sign(payload, key))
    return artifact, options, key, payload


def test_native_required_or_not_required_always_hold(consumable, no_write):
    artifact, options, _, payload = bundle(consumable)
    before = artifact.model_dump_json()
    result = rehearse_current_approval_withdrawal(artifact, **options)
    assert result.disposition == "HOLD"
    assert result.requirement_status == artifact.human_approval_requirement_status
    assert result.authorization_hash == artifact.authorization_hash
    assert result.response_sha256 == (sha256_hex(options["raw_status"]) if payload else None)
    assert (result.receipt_id is not None) == (payload is not None)
    assert not hasattr(result, "execution_authority")
    assert artifact.model_dump_json() == before


@pytest.mark.parametrize("mode", ["receipt", "status", "material", "source"])
def test_required_missing_or_not_required_unexpected(consumable, no_write, mode):
    artifact, options, _, payload = bundle(consumable)
    name = {"receipt": "signed_receipt_bytes", "status": "raw_status",
            "material": "source_material", "source": "source_pin"}[mode]
    options[name] = None if payload else b"unexpected"
    with pytest.raises(RCECApprovalWithdrawalError):
        rehearse_current_approval_withdrawal(artifact, **options)


@pytest.mark.parametrize("field", [
    "subject_id", "receipt_hash", "signed_receipt_sha256", "authorization_hash",
    "bind_context_hash", "runtime_risk_hash", "action_contract_digest",
    "approval_signer_policy_hash", "approval_verifier_policy_hash",
    "source_epoch", "challenge", "request_id", "as_of",
])
def test_signed_wrong_binding_or_unexpected_response(consumable, no_write, field):
    artifact, options, key, payload = bundle(consumable)
    if payload:
        payload["query"][field] = "different"
        options["raw_status"] = sign(payload, key)
    else:
        options["raw_status"] = b"unexpected"
    with pytest.raises(RCECApprovalWithdrawalError, match="BINDING_MISMATCH|UNEXPECTED_EVIDENCE"):
        rehearse_current_approval_withdrawal(artifact, **options)


@pytest.mark.parametrize("state", ["WITHDRAWN", "UNKNOWN", "UNAVAILABLE", None, True])
def test_invalid_state(consumable, no_write, state):
    artifact, options, key, payload = bundle(consumable)
    if payload:
        payload["status"]["state"] = state
        options["raw_status"] = sign(payload, key)
    else:
        options["raw_status"] = b"unexpected"
    with pytest.raises(RCECApprovalWithdrawalError, match="STATUS_UNESTABLISHED|UNEXPECTED_EVIDENCE"):
        rehearse_current_approval_withdrawal(artifact, **options)


@pytest.mark.parametrize("mode", ["wrong_key", "authority_domain", "duplicate", "float", "whitespace",
                                  "future", "expiry", "stale", "new_challenge", "receipt_swap"])
def test_encoding_signature_and_clock_faults(consumable, no_write, mode):
    artifact, options, key, payload = bundle(consumable)
    if not payload:
        options["raw_status"] = b"unexpected"
    elif mode == "wrong_key":
        options["raw_status"] = sign(payload, Ed25519PrivateKey.from_private_bytes(b"x"*32))
    elif mode == "authority_domain":
        options["raw_status"] = sign(payload, key, b"veritas.rcec-current-authority-revocation/v1\x00")
    elif mode == "duplicate":
        options["raw_status"] = b'{"payload":null,' + options["raw_status"][1:]
    elif mode == "float":
        options["raw_status"] = options["raw_status"].replace(b'"source_epoch":2', b'"source_epoch":2.0')
    elif mode == "whitespace":
        options["raw_status"] += b" "
    elif mode == "new_challenge":
        options["source_pin"] = replace(options["source_pin"], challenge="0"*64)
    elif mode == "receipt_swap":
        options["signed_receipt_bytes"] = b"other receipt"
    else:
        now = options["acquired"].wall_time
        if mode == "future":
            payload["status"]["observed_at"] = (now+timedelta(microseconds=1)).isoformat()
        elif mode == "expiry":
            payload["status"]["valid_until"] = (
                options["finished"].wall_time+timedelta(microseconds=10_000)
            ).isoformat()
        else:
            payload["status"]["observed_at"] = (now-timedelta(seconds=30)).isoformat()
            payload["status"]["valid_from"] = (now-timedelta(seconds=31)).isoformat()
        options["raw_status"] = sign(payload, key)
    with pytest.raises(RCECApprovalWithdrawalError):
        rehearse_current_approval_withdrawal(artifact, **options)


@pytest.mark.parametrize("mode", ["wrong_operation", "stale_risk", "wrong_clock",
                                  "native_tamper", "unexpected_receipt", "budget"])
def test_native_or_timing_refusal_on_both_branches(consumable, no_write, mode):
    artifact, options, _, payload = bundle(consumable)
    if mode == "wrong_operation":
        options["operation_pin"] = replace(options["operation_pin"], authorization_hash="0"*64)
    elif mode == "stale_risk":
        options["current_runtime_risk_packet"] = consumable[2]["source_inputs"].final_recheck
    elif mode == "wrong_clock":
        gov = options["current_governance_inputs"]
        options["current_governance_inputs"] = replace(gov, verification_now=gov.verification_now-timedelta(seconds=1))
    elif mode == "native_tamper":
        artifact = artifact.model_copy(update={"bind_context_hash": "0"*64})
    elif mode == "unexpected_receipt":
        gov = options["current_governance_inputs"]
        options["current_governance_inputs"] = replace(gov, signed_human_approval_artifact={} if not payload else None)
    else:
        options["operation_budget_us"] = 1
    with pytest.raises(RCECApprovalWithdrawalError):
        rehearse_current_approval_withdrawal(artifact, **options)
