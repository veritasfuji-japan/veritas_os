"""Synthetic signed result and native hash oracle; not historical source proof."""
from dataclasses import asdict, replace
from datetime import datetime
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from veritas_os.governance import reconciliation_capability_evidence as native
from veritas_os.policy.rcec_historical_capability import (
    RCECHistoricalCapabilityError, RCECHistoricalCapabilityPin,
    compare_historical_capability_projection,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex
from veritas_os.tests.test_reconciliation_capability_evidence import _query_payload

DOMAIN = b"veritas.rcec-historical-capability-result/v1\x00"


def canonical(data):
    return canonical_json_dumps(data).encode("utf-8")


def sign(payload, key, domain=DOMAIN):
    return canonical({"payload": payload, "signature_ed25519": key.sign(domain + canonical(payload)).hex()})


def bundle(capability="AUTHORITATIVE_QUERY", reason="fixture result", verified_at="2026-09-20T09:00:00+09:00"):
    data = _query_payload()
    if capability == "AUTHORITATIVE_EVIDENCE":
        data.update(capability_class=capability, correlation_identity_type=None,
                    correlation_identity_pre_dispatch=False, correlation_identity_caller_controlled=False,
                    exact_attempt_lookup_available=False, authoritative_evidence_available=True)
    evidence = native.ReconciliationCapabilityEvidence(**data)
    raw = canonical(evidence.model_dump(mode="json"))
    material = b"synthetic native verifier material"
    result = native.ReconciliationCapabilityVerificationResult(
        verified=True, semantic_consistent=True, evidence_digest=evidence.deterministic_digest(),
        verifier_id=evidence.verifier_id, verifier_policy_id=evidence.verifier_policy_id,
        verifier_policy_hash=evidence.verifier_policy_hash,
        verification_material_digest=sha256_hex(material), reason=reason,
    )
    policy = native.ReconciliationCapabilityVerifierTrustPolicy("fixture-trust", (
        native.ApprovedReconciliationCapabilityVerifier(
            evidence.verifier_id, evidence.verifier_policy_id, evidence.verifier_policy_hash
        ),
    ))

    class Verifier:
        def verify(self, candidate):
            assert candidate == evidence
            return result

    # Native production hash oracle in tests only; no historical implementation
    # imports, constructs or registers the runtime proof.
    proof = native.verify_reconciliation_capability_evidence_to_proof(
        evidence, verifier=Verifier(), trust_policy=policy,
        verified_at=datetime.fromisoformat(verified_at),
    )
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    payload = {
        "format_version": "veritas.rcec-historical-capability-result/v1",
        "projection_version": "verified-reconciliation-capability-evidence/v1",
        "phase": "CONSUMPTION", "deployment_id": "fixture",
        "authorization_id": "fixture-authorization", "authorization_hash": "a"*64,
        "execution_intent_hash": "b"*64, "bind_context_hash": "c"*64, "source_revision": "d"*40,
        "evidence_sha256": sha256_hex(raw), "material_sha256": sha256_hex(material),
        "trust_policy_hash": policy.deterministic_hash(), "result_key_sha256": sha256_hex(public),
        "verified_at": verified_at, "historical_check_at": "2026-09-20T00:00:01+00:00",
        "result": asdict(result),
    }
    statement = sign(payload, key)
    pin = RCECHistoricalCapabilityPin(
        deployment_id="fixture", authorization_id="fixture-authorization", authorization_hash="a"*64,
        execution_intent_hash="b"*64, bind_context_hash="c"*64, source_revision="d"*40,
        endpoint_digest=evidence.endpoint_identity_binding_digest,
        target_digest=evidence.target_configuration_digest, target_id=evidence.target_id,
        capability_class=capability, evidence_sha256=sha256_hex(raw),
        statement_sha256=sha256_hex(statement), material_sha256=sha256_hex(material),
        result_signing_key=public, trust_policy=policy, trust_policy_hash=policy.deterministic_hash(),
        verifier_id=evidence.verifier_id, verifier_policy_id=evidence.verifier_policy_id,
        verifier_policy_hash=evidence.verifier_policy_hash, verified_at=verified_at,
        historical_check_at=payload["historical_check_at"], expected_proof_hash=proof.verification_proof_hash,
    )
    return key, payload, raw, statement, material, pin, proof


def compare(raw, statement, material, pin):
    return compare_historical_capability_projection(raw, statement, material, pin=pin)


@pytest.mark.parametrize("capability", ["AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE"])
@pytest.mark.parametrize("reason", ["fixture result", None, ""])
def test_projection_matches_actual_native_hash_without_seal(capability, reason, monkeypatch):
    _, _, raw, statement, material, pin, proof = bundle(capability, reason)
    before = dict(native._VERIFIED_RECONCILIATION_CAPABILITY_REGISTRY)

    def forbidden(*args, **kwargs):
        raise AssertionError("historical code must not invoke live verification")

    monkeypatch.setattr(native, "verify_reconciliation_capability_evidence_to_proof", forbidden)
    result = compare(raw, statement, material, pin)
    assert result.projected_proof_hash == proof.verification_proof_hash
    assert result.verified_at == "2026-09-20T09:00:00+09:00"
    assert result.disposition == "CAPABILITY_PROJECTION_MATCH_ONLY"
    assert native._VERIFIED_RECONCILIATION_CAPABILITY_REGISTRY == before
    assert native.validate_verified_reconciliation_capability_evidence(
        result, trust_policy=pin.trust_policy, current_endpoint_identity_binding_digest=pin.endpoint_digest,
        current_target_configuration_digest=pin.target_digest,
        verification_time=datetime.fromisoformat(pin.historical_check_at),
    ) == ["reconciliation_capability_verified_proof_required"]


@pytest.mark.parametrize("field,value", [
    ("deployment_id", "other"), ("authorization_id", "other"),
    ("authorization_hash", "0"*64), ("execution_intent_hash", "0"*64),
    ("bind_context_hash", "0"*64), ("source_revision", "0"*40),
    ("phase", "ISSUANCE"), ("projection_version", "other"), ("format_version", "other"),
    ("result_key_sha256", "0"*64), ("trust_policy_hash", "0"*64),
    ("verified_at", "2026-09-20T00:00:00+00:00"), ("historical_check_at", "2026-09-20T00:00:02+00:00"),
    ("evidence_sha256", "0"*64), ("material_sha256", "0"*64),
])
def test_signed_statement_wrong_binding(field, value):
    key, payload, raw, _, material, pin, _ = bundle()
    payload[field] = value
    statement = sign(payload, key)
    with pytest.raises(RCECHistoricalCapabilityError, match="^RCEC_HIST_CAP_STATEMENT_BINDING_MISMATCH$"):
        compare(raw, statement, material, replace(pin, statement_sha256=sha256_hex(statement)))


@pytest.mark.parametrize("field,value", [
    ("verified", 1), ("verified", False), ("semantic_consistent", False),
    ("semantic_consistent", 1), ("evidence_digest", "0"*64), ("verifier_id", "other"),
    ("verifier_policy_id", "other"), ("verifier_policy_hash", "0"*64),
    ("verification_material_digest", "0"*64), ("reason", True),
])
def test_invalid_signed_result(field, value):
    key, payload, raw, _, material, pin, _ = bundle()
    payload["result"][field] = value
    statement = sign(payload, key)
    with pytest.raises(RCECHistoricalCapabilityError, match="^RCEC_HIST_CAP_RESULT_INVALID$"):
        compare(raw, statement, material, replace(pin, statement_sha256=sha256_hex(statement)))


@pytest.mark.parametrize("mode", ["bad_signature", "wrong_key", "domain"])
def test_direct_signature_rejection(mode):
    key, payload, raw, _, material, pin, _ = bundle()
    if mode == "bad_signature":
        statement = canonical({"payload": payload, "signature_ed25519": "00"*64})
    elif mode == "wrong_key":
        statement = sign(payload, Ed25519PrivateKey.from_private_bytes(b"x"*32))
    else:
        statement = sign(payload, key, b"other-domain\x00")
    with pytest.raises(RCECHistoricalCapabilityError, match="^RCEC_HIST_CAP_SIGNATURE_INVALID$"):
        compare(raw, statement, material, replace(pin, statement_sha256=sha256_hex(statement)))


@pytest.mark.parametrize("mode", ["reason", "timestamp"])
def test_same_key_resign_and_projection_mismatch(mode):
    key, payload, raw, _, material, pin, _ = bundle()
    if mode == "reason":
        payload["result"]["reason"] = "changed"
    else:
        payload["verified_at"] = "2026-09-20T00:00:00+00:00"
    statement = sign(payload, key)
    with pytest.raises(RCECHistoricalCapabilityError, match="^RCEC_HIST_CAP_RAW_PIN_MISMATCH$"):
        compare(raw, statement, material, pin)
    # Even with the alternate statement pin, the old proof hash differs.
    new_pin = replace(pin, statement_sha256=sha256_hex(statement), verified_at=payload["verified_at"])
    with pytest.raises(RCECHistoricalCapabilityError, match="^RCEC_HIST_CAP_PROJECTION_MISMATCH$"):
        compare(raw, statement, material, new_pin)


@pytest.mark.parametrize("field,value", [
    ("endpoint_digest", "0"*64), ("target_digest", "0"*64),
    ("target_id", "other"), ("capability_class", "AUTHORITATIVE_EVIDENCE"),
])
def test_independent_target_mismatch(field, value):
    _, _, raw, statement, material, pin, _ = bundle()
    with pytest.raises(RCECHistoricalCapabilityError, match="^RCEC_HIST_CAP_EVIDENCE_INVALID$"):
        compare(raw, statement, material, replace(pin, **{field: value}))


@pytest.mark.parametrize("mode", ["expiry", "future", "absent_expiry", "heuristic", "coerced", "missing", "extra"])
def test_rebound_signed_but_invalid_evidence(mode):
    key, payload, raw, _, material, pin, _ = bundle()
    data = json.loads(raw)
    if mode == "expiry":
        data["valid_until"] = "2026-09-20T00:00:01Z"
    elif mode == "future":
        data["assessed_at"] = "2026-09-20T00:00:01Z"
    elif mode == "absent_expiry":
        data["valid_until"] = None
    elif mode == "heuristic":
        data["capability_class"] = "HEURISTIC_ONLY"
    elif mode == "coerced":
        data["exact_attempt_lookup_available"] = 1
    elif mode == "missing":
        del data["metadata"]
    else:
        data["proof_seal"] = "serialized"
    raw = canonical(data)
    payload["evidence_sha256"] = sha256_hex(raw)
    payload["result"]["evidence_digest"] = sha256_hex(raw)
    statement = sign(payload, key)
    with pytest.raises(RCECHistoricalCapabilityError, match="^RCEC_HIST_CAP_EVIDENCE_INVALID$"):
        compare(raw, statement, material, replace(
            pin, evidence_sha256=sha256_hex(raw), statement_sha256=sha256_hex(statement),
        ))


@pytest.mark.parametrize("mode", ["raw", "material", "statement", "oversize", "mutable", "missing"])
def test_exact_bytes_and_bounds(mode):
    _, _, raw, statement, material, pin, _ = bundle()
    if mode == "raw":
        raw += b" "
    elif mode == "material":
        material += b"x"
    elif mode == "statement":
        statement += b" "
    elif mode == "oversize":
        material = b"x" * (2*1024*1024+1)
    elif mode == "mutable":
        material = bytearray(material)
    else:
        material = b""
    expected = "RAW_PIN_MISMATCH" if mode in {"raw", "material", "statement"} else "ENCODING_INVALID"
    with pytest.raises(RCECHistoricalCapabilityError, match=f"^RCEC_HIST_CAP_{expected}$"):
        compare(raw, statement, material, pin)


@pytest.mark.parametrize("mode", ["duplicate", "float", "nan", "utf8", "extra", "noncanonical"])
def test_malformed_statement_with_matching_pin(mode):
    _, _, raw, statement, material, pin, _ = bundle()
    if mode == "duplicate":
        statement = b'{"payload":null,' + statement[1:]
    elif mode == "float":
        statement = statement.replace(b'"verified":true', b'"verified":1.0')
    elif mode == "nan":
        statement = statement.replace(b'"verified":true', b'"verified":NaN')
    elif mode == "utf8":
        statement = b"\xff" + statement
    elif mode == "extra":
        statement = canonical({**json.loads(statement), "runtime_seal": "fake"})
    else:
        statement += b" "
    with pytest.raises(RCECHistoricalCapabilityError, match="^RCEC_HIST_CAP_ENCODING_INVALID$"):
        compare(raw, statement, material, replace(pin, statement_sha256=sha256_hex(statement)))


@pytest.mark.parametrize("mode", ["duplicate", "empty", "wrong_hash", "unknown_verifier", "future", "wrong_key_size"])
def test_invalid_independent_trust_pin(mode):
    _, _, raw, statement, material, pin, _ = bundle()
    if mode in {"duplicate", "empty"}:
        policy = replace(pin.trust_policy, approved_verifiers=(
            pin.trust_policy.approved_verifiers * 2 if mode == "duplicate" else ()
        ))
        pin = replace(pin, trust_policy=policy, trust_policy_hash=policy.deterministic_hash())
    elif mode == "wrong_hash":
        pin = replace(pin, trust_policy_hash="0"*64)
    elif mode == "unknown_verifier":
        pin = replace(pin, verifier_id="other")
    elif mode == "future":
        pin = replace(pin, verified_at="2026-09-20T00:00:02+00:00")
    else:
        pin = replace(pin, result_signing_key=b"")
    with pytest.raises(RCECHistoricalCapabilityError, match="^RCEC_HIST_CAP_PIN_INVALID$"):
        compare(raw, statement, material, pin)
