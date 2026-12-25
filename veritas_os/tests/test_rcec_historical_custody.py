"""RCEC-06C2B synthetic signed bytes, not independent custody or native proof."""
from dataclasses import replace
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from veritas_os.policy.rcec_consumption_record_v2 import build_rcec_consumption_record_v2
from veritas_os.policy.required_control_evidence_commitment import RequiredControlCommitmentBody
from veritas_os.policy.rcec_historical_custody import (
    RCECCustodyError,
    RCECCustodyPin,
    RCECEvidenceSource,
    verify_rcec_historical_custody,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex
from veritas_os.tests.test_rcec_consumption_record_v2 import fields  # noqa: F401

# Explicit test-side protocol definition; no production signing entrypoint.
DOMAIN = b"veritas.rcec-historical-custody/v1\x00"
ROLES = (
    "native_authorization", "issuance_source", "issuance_contract",
    "issuance_trust", "consumption_source", "consumption_risk",
    "consumption_profile_policy", "authority_artifact", "authority_verification_policy",
    "authority_historical_revocation", "capability_raw_evidence",
    "capability_verifier_policy_trust", "capability_verification_result_material",
    "consumed_at_observation", "historical_body",
)


def canonical(value):
    return canonical_json_dumps(value).encode("utf-8")


def sign(payload, private):
    return canonical({
        "payload": payload,
        "signature_ed25519": private.sign(DOMAIN + canonical(payload)).hex(),
    })


def fixture_bundle(fields, capability="AUTHORITATIVE_QUERY", approval=True):
    private = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    body = RequiredControlCommitmentBody.model_validate({
        **fields, "capability_class": capability,
        "current_human_approval_proof_digest": fields["current_human_approval_proof_digest"] if approval else None,
    })
    record = build_rcec_consumption_record_v2(body)
    roles = ROLES + (("approval_artifact", "approval_verification_policy") if approval else ())
    objects = {role: canonical({"synthetic_role": role}) for role in roles}
    objects["historical_body"] = canonical(body.model_dump(mode="json"))
    sources = tuple(RCECEvidenceSource(
        role=role, source_id=f"fixture-source:{role}",
        schema_version=body.format_version if role == "historical_body" else "fixture/v1",
        media_type="application/json",
    ) for role in roles)
    manifest = {
        s.role: {
            "sha256": sha256_hex(objects[s.role]), "byte_length": len(objects[s.role]),
            "source_id": s.source_id, "schema_version": s.schema_version, "media_type": s.media_type,
        } for s in sources
    }
    payload = {
        "format_version": "veritas.rcec-historical-custody/v1",
        "scope": "HISTORICAL_BODY_COMPARISON_ONLY",
        "capture_stage": "CONSUMPTION_HISTORY_CAPTURE",
        "deployment_id": "fixture-deployment", "custodian_key_sha256": sha256_hex(public),
        "source_revision": "a" * 40,
        "issued_at": "2029-12-31T23:59:59+00:00",
        "published_at": "2030-01-01T00:00:02+00:00",
        "approval_status": "VERIFIED" if approval else "NOT_REQUIRED",
        "historical_body": body.model_dump(mode="json"),
        "commitment_hash": record.required_control_commitment.commitment_hash,
        "consumption_id": record.consumption_id, "consumption_hash": record.consumption_hash,
        "manifest": manifest,
    }
    raw = sign(payload, private)
    pin = RCECCustodyPin(
        deployment_id="fixture-deployment", authorization_id=body.authorization_id,
        authorization_hash=body.authorization_hash, envelope_sha256=sha256_hex(raw),
        custodian_public_key=public, source_revision="a" * 40, sources=sources,
    )
    return private, payload, raw, objects, pin


@pytest.mark.parametrize("capability", ["AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE"])
@pytest.mark.parametrize("approval", [True, False])
def test_pinned_body_and_all_manifest_bytes(fields, capability, approval):
    _, payload, raw, objects, pin = fixture_bundle(fields, capability, approval)
    result = verify_rcec_historical_custody(raw, evidence_objects=objects, pin=pin)
    assert result.envelope_sha256 == pin.envelope_sha256
    assert result.historical_body.model_dump(mode="json") == payload["historical_body"]
    assert result.consumption_hash == payload["consumption_hash"]
    assert result.commitment_hash == payload["commitment_hash"]
    assert result.evidence_roles == tuple(sorted(objects))
    assert not hasattr(result, "execution_authority")
    assert not hasattr(result, "verification_proof")


def test_same_key_resigned_substitution_cannot_replace_exact_pin(fields):
    key, payload, _, objects, pin = fixture_bundle(fields)
    changed = {**payload, "published_at": "2030-01-01T00:00:03+00:00"}
    raw = sign(changed, key)
    # Demonstrate it is a valid same-key envelope under a different pin.
    verify_rcec_historical_custody(
        raw, evidence_objects=objects, pin=replace(pin, envelope_sha256=sha256_hex(raw)),
    )
    with pytest.raises(RCECCustodyError, match="^RCEC_CUSTODY_PIN_MISMATCH$"):
        verify_rcec_historical_custody(raw, evidence_objects=objects, pin=pin)


def test_direct_cryptographic_rejection_after_exact_digest_matches(fields):
    _, _, raw, objects, pin = fixture_bundle(fields)
    envelope = json.loads(raw)
    signature = bytes.fromhex(envelope["signature_ed25519"])
    envelope["signature_ed25519"] = (bytes([signature[0] ^ 1]) + signature[1:]).hex()
    modified = canonical(envelope)
    with pytest.raises(RCECCustodyError, match="^RCEC_CUSTODY_SIGNATURE_INVALID$"):
        verify_rcec_historical_custody(
            modified, evidence_objects=objects, pin=replace(pin, envelope_sha256=sha256_hex(modified)),
        )


def test_other_domain_signature_rejected_even_with_matching_pin(fields):
    key, payload, _, objects, pin = fixture_bundle(fields)
    raw = canonical({
        "payload": payload,
        "signature_ed25519": key.sign(b"other-domain\x00" + canonical(payload)).hex(),
    })
    with pytest.raises(RCECCustodyError, match="^RCEC_CUSTODY_SIGNATURE_INVALID$"):
        verify_rcec_historical_custody(
            raw, evidence_objects=objects, pin=replace(pin, envelope_sha256=sha256_hex(raw)),
        )


@pytest.mark.parametrize("field,value,reason", [
    ("deployment_id", "other", "SCOPE_MISMATCH"),
    ("source_revision", "b" * 40, "SCOPE_MISMATCH"),
    ("authorization_id", "other", "LINEAGE_MISMATCH"),
    ("authorization_hash", "0" * 64, "LINEAGE_MISMATCH"),
    ("envelope_sha256", "0" * 64, "PIN_MISMATCH"),
    ("envelope_sha256", "", "PIN_INVALID"),
    ("custodian_public_key", b"x" * 32, "SCOPE_MISMATCH"),
    ("custodian_public_key", b"", "PIN_INVALID"),
    ("sources", (), "PIN_INVALID"),
])
def test_independent_pin_mismatch(fields, field, value, reason):
    _, _, raw, objects, pin = fixture_bundle(fields)
    with pytest.raises(RCECCustodyError, match=f"^RCEC_CUSTODY_{reason}$"):
        verify_rcec_historical_custody(raw, evidence_objects=objects, pin=replace(pin, **{field: value}))


@pytest.mark.parametrize("mode", ["space", "duplicate", "utf8", "nan", "float", "extra", "oversize", "empty"])
def test_malformed_envelope_rejected_even_with_matching_raw_pin(fields, mode):
    _, _, raw, objects, pin = fixture_bundle(fields)
    if mode == "space":
        raw += b" "
    elif mode == "duplicate":
        raw = b'{"payload":null,' + raw[1:]
    elif mode == "utf8":
        raw = b"\xff" + raw
    elif mode == "nan":
        raw = raw.replace(b'"policy_epoch":1', b'"policy_epoch":NaN')
    elif mode == "float":
        raw = raw.replace(b'"policy_epoch":1', b'"policy_epoch":1.0')
    elif mode == "extra":
        raw = canonical({**json.loads(raw), "execution_authority": True})
    elif mode == "oversize":
        raw = b"x" * (64 * 1024 + 1)
    else:
        raw = b""
    with pytest.raises(RCECCustodyError, match="^RCEC_CUSTODY_ENVELOPE_INVALID$"):
        verify_rcec_historical_custody(
            raw, evidence_objects=objects, pin=replace(pin, envelope_sha256=sha256_hex(raw)),
        )


@pytest.mark.parametrize("field,value,reason", [
    ("format_version", "other", "SCOPE_MISMATCH"),
    ("scope", "EXECUTION_AUTHORITY", "SCOPE_MISMATCH"),
    ("capture_stage", "other", "SCOPE_MISMATCH"),
    ("commitment_hash", "0" * 64, "LINEAGE_MISMATCH"),
    ("consumption_hash", "0" * 64, "LINEAGE_MISMATCH"),
    ("consumption_id", "other", "LINEAGE_MISMATCH"),
    ("approval_status", "NOT_REQUIRED", "APPROVAL_MISMATCH"),
    ("issued_at", "2030-01-01T00:00:01+00:00", "TIME_INVALID"),
    ("published_at", "2030-01-01T00:00:00+00:00", "TIME_INVALID"),
    ("published_at", "2030-01-01T00:00:02Z", "TIME_INVALID"),
])
def test_valid_signature_does_not_override_closed_contract(fields, field, value, reason):
    key, payload, _, objects, pin = fixture_bundle(fields)
    raw = sign({**payload, field: value}, key)
    with pytest.raises(RCECCustodyError, match=f"^RCEC_CUSTODY_{reason}$"):
        verify_rcec_historical_custody(
            raw, evidence_objects=objects, pin=replace(pin, envelope_sha256=sha256_hex(raw)),
        )


@pytest.mark.parametrize("mode,reason", [
    ("missing", "ROLES_MISMATCH"), ("extra", "ROLES_MISMATCH"),
    ("swapped", "MANIFEST_INVALID"), ("digest", "OBJECT_DIGEST_MISMATCH"),
    ("bytearray", "OBJECT_INVALID"), ("oversize", "OBJECT_INVALID"),
    ("empty", "OBJECT_INVALID"), ("total", "OBJECT_BUDGET_EXCEEDED"),
])
def test_object_role_size_and_digest_controls(fields, mode, reason):
    _, _, raw, objects, pin = fixture_bundle(fields)
    role = "native_authorization"
    if mode == "missing":
        del objects[role]
    elif mode == "extra":
        objects["unknown"] = b"x"
    elif mode == "swapped":
        objects[role] = objects["issuance_source"]
    elif mode == "digest":
        objects[role] = b"x" * len(objects[role])
    elif mode == "bytearray":
        objects[role] = bytearray(objects[role])
    elif mode == "oversize":
        objects[role] = b"x" * (2 * 1024 * 1024 + 1)
    elif mode == "empty":
        objects[role] = b""
    else:
        objects = {r: b"x" * (2 * 1024 * 1024) for r in objects}
    with pytest.raises(RCECCustodyError, match=f"^RCEC_CUSTODY_{reason}$"):
        verify_rcec_historical_custody(raw, evidence_objects=objects, pin=pin)


@pytest.mark.parametrize("mode,reason", [
    ("missing", "ROLES_MISMATCH"), ("extra", "ROLES_MISMATCH"),
    ("source", "MANIFEST_INVALID"), ("schema", "MANIFEST_INVALID"),
    ("media", "MANIFEST_INVALID"), ("length_bool", "MANIFEST_INVALID"),
    ("unknown_field", "MANIFEST_INVALID"), ("body_bytes", "BODY_OBJECT_MISMATCH"),
])
def test_signed_manifest_metadata_and_body_object(fields, mode, reason):
    key, payload, _, objects, pin = fixture_bundle(fields)
    role = "native_authorization"
    entry = payload["manifest"][role]
    if mode == "missing":
        del payload["manifest"][role]
    elif mode == "extra":
        payload["manifest"]["unknown"] = entry
    elif mode == "source":
        entry["source_id"] = "wrong"
    elif mode == "schema":
        entry["schema_version"] = "wrong"
    elif mode == "media":
        entry["media_type"] = "application/octet-stream"
    elif mode == "length_bool":
        entry["byte_length"] = True
    elif mode == "unknown_field":
        entry["path"] = "ignored"
    else:
        objects["historical_body"] += b" "
        payload["manifest"]["historical_body"].update(
            sha256=sha256_hex(objects["historical_body"]), byte_length=len(objects["historical_body"]),
        )
    raw = sign(payload, key)
    with pytest.raises(RCECCustodyError, match=f"^RCEC_CUSTODY_{reason}$"):
        verify_rcec_historical_custody(
            raw, evidence_objects=objects, pin=replace(pin, envelope_sha256=sha256_hex(raw)),
        )


def test_approval_role_omission_not_inferred_from_missing_files(fields):
    _, _, raw, objects, pin = fixture_bundle(fields)
    del objects["approval_artifact"]
    del objects["approval_verification_policy"]
    with pytest.raises(RCECCustodyError, match="^RCEC_CUSTODY_ROLES_MISMATCH$"):
        verify_rcec_historical_custody(raw, evidence_objects=objects, pin=pin)


def test_stale_but_valid_pin_limit_is_explicit(fields):
    key, payload, old_raw, objects, old_pin = fixture_bundle(fields)
    new_raw = sign({**payload, "published_at": "2030-01-01T00:00:03+00:00"}, key)
    new_pin = replace(old_pin, envelope_sha256=sha256_hex(new_raw))
    with pytest.raises(RCECCustodyError, match="^RCEC_CUSTODY_PIN_MISMATCH$"):
        verify_rcec_historical_custody(old_raw, evidence_objects=objects, pin=new_pin)
    # If the independent pin itself rolls back this primitive cannot detect it.
    verify_rcec_historical_custody(old_raw, evidence_objects=objects, pin=old_pin)
