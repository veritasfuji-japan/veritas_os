"""RCEC-06C2D2C2: native preparation parity, explicitly synthetic capture.

The existing API-lineage fixtures and actual native issuance, signature,
risk and governance checks form the oracle. Capture digest projections from
lower-level native inputs/results, never from the prepared oracle or body.
The source keys, status checker, provider capability and consumed-at are
fixtures; no actual consumption or historical provider attestation is claimed.
"""
from dataclasses import asdict
from datetime import datetime, timedelta
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from veritas_os.governance import reconciliation_capability_evidence as capability_native
from veritas_os.policy import required_control_preconsumption as preparation
from veritas_os.policy.rcec_historical_capability import RCECHistoricalCapabilityPin
from veritas_os.policy.rcec_historical_field_projection import (
    RCECHistoricalProjectionError, RCECHistoricalProjectionHold,
    RCECHistoricalProjectionPins, rehearse_historical_field_projection,
)
from veritas_os.policy.required_control_evidence_commitment import (
    RequiredControlCommitmentBody, build_required_control_commitment, canonical_timestamp,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex
from veritas_os.tests.test_reconciliation_capability_consumption_gate import _ControlledVerifier
from veritas_os.tests.test_required_control_preconsumption import (
    api_risk_source as api_risk_source_fixture,
    consumable as consumable_fixture,
    issued as issued_fixture,
    inputs as preparation_inputs,
    no_writes as no_writes_fixture,
)

pytestmark = pytest.mark.slow
api_risk_source = api_risk_source_fixture
issued = issued_fixture
consumable = consumable_fixture
no_writes = no_writes_fixture

_SOURCE_REVISION = "3740f72b2c90644c4717a7b91bb36fe1d88725ad"
_DOMAIN = b"veritas.rcec-historical-capability-result/v1\x00"


def _canonical(value):
    return canonical_json_dumps(value).encode("utf-8")


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return canonical_timestamp(value)


def _capture_capability(artifact, proof, trust, now):
    """Build a proposed signed fixture result from the original native material."""
    evidence = proof.evidence
    raw = _canonical(evidence.model_dump(mode="json"))
    verifier = _ControlledVerifier()
    result = verifier.verify(evidence)
    # The existing fixture verifier defines its material digest over exactly
    # these bytes. Do not substitute arbitrary material with a claimed digest.
    material = _canonical({
        "domain": "test.reconciliation-capability-verifier/v1",
        "evidence_digest": evidence.deterministic_digest(),
        "verifier_id": verifier.verifier_id,
        "verifier_policy_id": verifier.verifier_policy_id,
        "verifier_policy_hash": verifier.verifier_policy_hash,
    })
    assert sha256_hex(material) == result.verification_material_digest
    assert result.verification_material_digest == proof.verification_material_digest
    assert result.reason == proof.verification_reason
    key = Ed25519PrivateKey.from_private_bytes(b"\x37" * 32)
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    payload = {
        "format_version": "veritas.rcec-historical-capability-result/v1",
        "projection_version": "verified-reconciliation-capability-evidence/v1",
        "phase": "CONSUMPTION", "deployment_id": "native-parity-fixture",
        "authorization_id": artifact.authorization_id, "authorization_hash": artifact.authorization_hash,
        "execution_intent_hash": artifact.execution_intent_hash, "bind_context_hash": artifact.bind_context_hash,
        "source_revision": _SOURCE_REVISION,
        "evidence_sha256": sha256_hex(raw), "material_sha256": sha256_hex(material),
        "trust_policy_hash": trust.deterministic_hash(), "result_key_sha256": sha256_hex(public),
        "verified_at": proof.verified_at, "historical_check_at": _utc(now),
        "result": asdict(result),
    }
    statement = _canonical({
        "payload": payload, "signature_ed25519": key.sign(_DOMAIN + _canonical(payload)).hex(),
    })
    pin = RCECHistoricalCapabilityPin(
        deployment_id=payload["deployment_id"], authorization_id=artifact.authorization_id,
        authorization_hash=artifact.authorization_hash, execution_intent_hash=artifact.execution_intent_hash,
        bind_context_hash=artifact.bind_context_hash, source_revision=_SOURCE_REVISION,
        endpoint_digest=evidence.endpoint_identity_binding_digest,
        target_digest=evidence.target_configuration_digest, target_id=evidence.target_id,
        capability_class=evidence.capability_class.value, evidence_sha256=sha256_hex(raw),
        statement_sha256=sha256_hex(statement), material_sha256=sha256_hex(material),
        result_signing_key=public, trust_policy=trust, trust_policy_hash=trust.deterministic_hash(),
        verifier_id=result.verifier_id, verifier_policy_id=result.verifier_policy_id,
        verifier_policy_hash=result.verifier_policy_hash, verified_at=proof.verified_at,
        historical_check_at=_utc(now), expected_proof_hash=proof.verification_proof_hash,
    )
    return raw, statement, material, pin


@pytest.mark.asyncio
@pytest.mark.parametrize("capability", [
    capability_native.ReconciliationCapabilityClass.AUTHORITATIVE_QUERY,
    capability_native.ReconciliationCapabilityClass.AUTHORITATIVE_EVIDENCE,
])
async def test_native_prepared_oracle_and_historical_projection_match_without_consumption(
    issued, consumable, api_risk_source, no_writes, monkeypatch, capability, record_property,
):
    artifact, original, _ = consumable
    _, _, _, issuance_risk, *_ = issued
    _, _, approval_required, _ = api_risk_source
    args = preparation_inputs(original, capability)
    now = args["now"]
    proof = args["reconciliation_capability_proof"]
    trust = args["reconciliation_capability_trust_policy"]
    captures = {}

    # Observe the genuine native verifier outputs within the existing
    # preparation call. No acceptance result is fabricated or overridden.
    verify = preparation.verify_native_bind_authorization
    recheck = preparation._recheck_native_consumption_inputs

    def observe_issuance(*a, **kw):
        assert "authorization" not in captures
        result = verify(*a, **kw)
        captures["authorization"] = result
        return result

    def observe_consumption(*a, **kw):
        assert "consumption" not in captures
        result = recheck(*a, **kw)
        captures["consumption"] = result
        return result

    with monkeypatch.context() as patch:
        patch.setattr(preparation, "verify_native_bind_authorization", observe_issuance)
        patch.setattr(preparation, "_recheck_native_consumption_inputs", observe_consumption)
        prepared = await preparation.prepare_required_control_evidence(artifact, **args)

    verified = captures["authorization"]
    risk, context, governance = captures["consumption"]
    assert verified == artifact
    assert risk.required_human_approval is approval_required
    assert (governance.human_approval_proof is not None) is approval_required
    assert verified.source_runtime_risk_packet == issuance_risk.model_dump(mode="json")
    raw, statement, material, cap_pin = _capture_capability(verified, proof, trust, now)
    common = {
        "deployment_id": cap_pin.deployment_id, "authorization_id": verified.authorization_id,
        "authorization_hash": verified.authorization_hash, "execution_intent_hash": verified.execution_intent_hash,
        "bind_context_hash": verified.bind_context_hash, "source_revision": _SOURCE_REVISION,
        "execution_intent_id": verified.execution_intent_id, "idempotency_key": verified.idempotency_key,
    }
    a = _canonical({
        **common, "format_version": "rcec-historical-issuance-projection/v1",
        "operation_id": verified.execution_intent["intended_action"],
        "action_contract_digest": verified.action_contract_digest,
        "source_gate_hash": verified.source_gate_hash,
        "issuance_risk_hash": issuance_risk.packet_hash,
        "issuance_authority_proof_digest": verified.authority_verification_proof_digest,
        "issuance_approval_proof_digest": verified.human_approval_verification_proof_digest,
        "issuance_runtime_authority_digest": verified.runtime_authority_result_digest,
        "approval_status": verified.human_approval_requirement_status,
        "issued_at": _utc(verified.authorization_signed_at), "valid_from": _utc(verified.valid_from),
        "valid_until": _utc(verified.valid_until),
    })
    b = _canonical({
        **common, "format_version": "rcec-historical-consumption-projection/v1",
        "operation_id": context.execution_intent["intended_action"],
        "action_contract_digest": governance.action_contract_digest,
        "source_gate_hash": context.live_adapter_dry_run_bind_authorization_gate_review_hash,
        "endpoint_identity_binding_digest": context.endpoint_identity_binding_digest,
        "credential_reference_digest": context.credential_reference_digest,
        "credential_scope_binding_digest": context.credential_scope_binding_digest,
        "risk_reviewed_at": _utc(risk.risk_decision.reviewed_at),
        "risk_recorded_at": _utc(risk.recorded_at), "risk_valid_until": _utc(risk.risk_decision.valid_until),
        "verification_time": _utc(now), "runtime_risk_hash": risk.packet_hash,
        "authority_proof_digest": governance.authority_proof.verification_proof_hash,
        "approval_proof_digest": (governance.human_approval_proof.verification_proof_hash
                                  if governance.human_approval_proof else None),
        "runtime_authority_digest": governance.runtime_result_digest,
        "approval_status": governance.human_approval_status, "risk_requires_approval": risk.required_human_approval,
    })
    # No writer is used. This is a separately declared hypothetical timestamp,
    # not a claim of actual database consumption or commit acknowledgement.
    synthetic_consumed_at = _utc(now + timedelta(microseconds=1))
    t = _canonical({
        **common, "format_version": "rcec-historical-consumed-at/v1",
        "consumed_at": synthetic_consumed_at,
    })
    pins = RCECHistoricalProjectionPins(
        sha256_hex(a), sha256_hex(b), sha256_hex(t), args["expected"], cap_pin,
    )

    # Only now construct the oracle body from native prepared output. Neither
    # that output nor any body field was used to form capture bytes or pins.
    oracle = RequiredControlCommitmentBody.model_validate({
        **prepared.model_dump(mode="json"),
        "format_version": "required-control-evidence-commitment/v1",
        "consumed_at": synthetic_consumed_at,
    })
    expected_hash = build_required_control_commitment(oracle).commitment_hash
    replay = dict(
        issuance=a, consumption=b, consumed_at=t, profiles=args["profiles"],
        capability_evidence=raw, capability_statement=statement, capability_material=material,
        presented_body=_canonical(oracle.model_dump(mode="json")), pins=pins,
    )

    def forbidden(*_a, **_kw):
        pytest.fail("historical comparison must not invoke native preparation or proof sealing")

    with monkeypatch.context() as patch:
        patch.setattr(preparation, "verify_native_bind_authorization", forbidden)
        patch.setattr(preparation, "_recheck_native_consumption_inputs", forbidden)
        patch.setattr(capability_native, "verify_reconciliation_capability_evidence_to_proof", forbidden)
        before = dict(capability_native._VERIFIED_RECONCILIATION_CAPABILITY_REGISTRY)
        with pytest.raises(RCECHistoricalProjectionHold, match="^RCEC_HIST_FIELD_PROJECTION_MATCH_HOLD$") as caught:
            rehearse_historical_field_projection(**replay)
        assert caught.value.observation.compared_body_fields == 35
        assert caught.value.observation.commitment_hash == expected_hash
        assert caught.value.observation.disposition == "HISTORICAL_FIELD_PROJECTION_MATCH_ONLY"

        # Alter authentic-oracle fields and recompute a valid commitment. The
        # independent capture pins remain unchanged; coherent tampering refuses.
        for field in ("current_runtime_risk_hash", "current_authority_proof_digest",
                      "current_human_approval_proof_digest", "current_runtime_authority_digest"):
            old = getattr(oracle, field)
            changed = oracle.model_dump(mode="json")
            changed[field] = "0" * 64 if old != "0" * 64 else "1" * 64
            replacement = RequiredControlCommitmentBody.model_validate(changed)
            assert build_required_control_commitment(replacement).commitment_hash != expected_hash
            with pytest.raises(RCECHistoricalProjectionError, match="^RCEC_HIST_FIELD_PROJECTION_MISMATCH$"):
                rehearse_historical_field_projection(**{**replay, "presented_body": _canonical(changed)})

        capture = json.loads(b)
        changed = oracle.model_dump(mode="json")
        replacement_digest = "0" * 64 if risk.packet_hash != "0" * 64 else "1" * 64
        capture["runtime_risk_hash"] = changed["current_runtime_risk_hash"] = replacement_digest
        with pytest.raises(RCECHistoricalProjectionError, match="^RCEC_HIST_FIELD_INPUT_INVALID$"):
            rehearse_historical_field_projection(**{
                **replay, "consumption": _canonical(capture), "presented_body": _canonical(changed),
            })
        assert capability_native._VERIFIED_RECONCILIATION_CAPABILITY_REGISTRY == before

    record_property("source_revision", _SOURCE_REVISION)
    record_property("capability_class", capability.value)
    record_property("human_approval_required", str(approval_required).lower())
    record_property("native_projection_fields", "35")
    record_property("native_commitment_hash", expected_hash)
    record_property("historical_projection_hash", caught.value.observation.commitment_hash)
    record_property("capture_kind", "SYNTHETIC_NATIVE_FIXTURE")
    record_property("consumed_at_kind", "HYPOTHETICAL_NO_WRITE")
    record_property("execution_authority", "false")
    record_property("disposition", "HOLD")
