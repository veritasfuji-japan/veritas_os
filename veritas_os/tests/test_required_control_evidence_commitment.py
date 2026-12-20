"""RCEC-02 encoding tests only; no authority, store or effect is exercised."""

from datetime import datetime, timezone, timedelta

import pytest
from pydantic import ValidationError

from veritas_os.policy.required_control_evidence_commitment import (
    RequiredControlCommitmentBody,
    RequiredControlEvidenceCommitment,
    RCECValidationError,
    build_required_control_commitment,
    canonical_timestamp,
    verify_required_control_commitment,
)
from veritas_os.security.hash import sha256_of_canonical_json


@pytest.fixture
def fields():
    return {
        "format_version": "required-control-evidence-commitment/v1",
        "control_type": "authoritative_reconciliation",
        "profile_id": "profile-a",
        "profile_digest": "a" * 64,
        "policy_epoch": 1,
        "route_id": "route-a",
        "effect_boundary_id": "boundary-a",
        "required_policy_id": "policy-a",
        "required_policy_digest": "b" * 64,
        "required": True,
        "authorization_id": "authorization-a",
        "authorization_hash": "c" * 64,
        "execution_intent_id": "intent-a",
        "execution_intent_hash": "d" * 64,
        "bind_context_hash": "e" * 64,
        "idempotency_key": "idem-a",
        "endpoint_identity_binding_digest": "f" * 64,
        "target_configuration_digest": "0" * 64,
        "credential_reference_digest": "1" * 64,
        "credential_scope_binding_digest": "2" * 64,
        "capability_class": "AUTHORITATIVE_QUERY",
        "evidence_digest": "3" * 64,
        "verification_proof_hash": "4" * 64,
        "verifier_id": "verifier-a",
        "verifier_policy_id": "verifier-policy-a",
        "verifier_policy_hash": "5" * 64,
        "verifier_trust_policy_id": "trust-a",
        "verifier_trust_policy_hash": "6" * 64,
        "verification_time": "2030-01-01T00:00:00+00:00",
        "evidence_valid_until": "2030-01-01T00:01:00+00:00",
        "consumed_at": "2030-01-01T00:00:01+00:00",
        "current_runtime_risk_hash": "7" * 64,
        "current_authority_proof_digest": "8" * 64,
        "current_human_approval_proof_digest": "9" * 64,
        "current_runtime_authority_digest": "a" * 64,
    }


def build(fields):
    return build_required_control_commitment(
        RequiredControlCommitmentBody.model_validate(fields)
    )


@pytest.mark.parametrize("capability", ["AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE"])
def test_canonical_round_trip(fields, capability):
    fields["capability_class"] = capability
    body = RequiredControlCommitmentBody.model_validate(fields)
    record = build(fields)
    assert record.commitment_hash == sha256_of_canonical_json(fields)
    assert build(dict(reversed(list(fields.items())))) == record
    restored = RequiredControlEvidenceCommitment.model_validate_json(record.model_dump_json())
    assert verify_required_control_commitment(restored, expected_historical_body=body) == record


@pytest.mark.parametrize("key,value", [
    ("profile_id", "profile-b"), ("profile_digest", "b"*64),
    ("policy_epoch", 2), ("route_id", "route-b"),
    ("effect_boundary_id", "boundary-b"), ("required_policy_id", "policy-b"),
    ("required_policy_digest", "c"*64), ("authorization_id", "auth-b"),
    ("authorization_hash", "d"*64), ("execution_intent_id", "intent-b"),
    ("execution_intent_hash", "e"*64), ("bind_context_hash", "f"*64),
    ("idempotency_key", "idem-b"), ("endpoint_identity_binding_digest", "0"*64),
    ("target_configuration_digest", "1"*64), ("credential_reference_digest", "2"*64),
    ("credential_scope_binding_digest", "3"*64),
    ("capability_class", "AUTHORITATIVE_EVIDENCE"), ("evidence_digest", "4"*64),
    ("verification_proof_hash", "5"*64), ("verifier_id", "verifier-b"),
    ("verifier_policy_id", "verifier-policy-b"), ("verifier_policy_hash", "6"*64),
    ("verifier_trust_policy_id", "trust-b"), ("verifier_trust_policy_hash", "7"*64),
    ("verification_time", "2029-12-31T23:59:59+00:00"),
    ("consumed_at", "2030-01-01T00:00:02+00:00"),
    ("evidence_valid_until", "2030-01-01T00:02:00+00:00"),
    ("current_runtime_risk_hash", "8"*64), ("current_authority_proof_digest", "9"*64),
    ("current_human_approval_proof_digest", None), ("current_runtime_authority_digest", "b"*64),
])
def test_valid_rehash_cannot_replace_independent_expected_history(fields, key, value):
    original = build(fields)
    changed = build({**fields, key: value})
    assert changed.commitment_hash != original.commitment_hash
    with pytest.raises(RCECValidationError, match="RCEC_EXPECTED_HISTORY_MISMATCH"):
        verify_required_control_commitment(
            changed, expected_historical_body=RequiredControlCommitmentBody.model_validate(fields)
        )


@pytest.mark.parametrize("key,value", [
    ("format_version", "required-control-evidence-commitment/v2"),
    ("control_type", "other"), ("required", False), ("required", 1),
    ("required", "true"), ("policy_epoch", True), ("policy_epoch", "1"),
    ("policy_epoch", 0), ("policy_epoch", 2**53), ("profile_id", " "),
    ("profile_id", "a\nb"), ("evidence_digest", "A"*64),
    ("evidence_digest", "a"*63), ("evidence_digest", "g"*64),
    ("capability_class", "HEURISTIC_ONLY"),
    ("capability_class", "UNAVAILABLE_OR_UNVERIFIED"),
    ("verification_time", "2030-01-01T00:00:00Z"),
    ("verification_time", "2030-01-01T00:00:00"),
    ("verification_time", "2030-01-01T09:00:00+09:00"),
    ("verification_time", "2030-02-30T00:00:00+00:00"),
    ("verification_time", "2030-01-01T00:00:02+00:00"),
    ("evidence_valid_until", "2030-01-01T00:00:01+00:00"),
    ("consumed_at", "2030-01-01T00:01:01+00:00"),
])
def test_invalid_values_fail(fields, key, value):
    with pytest.raises(ValidationError):
        build({**fields, key: value})


def test_all_body_fields_required(fields):
    for key in fields:
        with pytest.raises(ValidationError):
            build({k: v for k, v in fields.items() if k != key})


def test_unknown_field_and_raw_input_refused(fields):
    with pytest.raises(ValidationError):
        build({**fields, "execution_permission": True})
    with pytest.raises(RCECValidationError, match="BODY_TYPE"):
        build_required_control_commitment(fields)
    with pytest.raises(RCECValidationError, match="COMMITMENT_TYPE"):
        verify_required_control_commitment(
            build(fields).model_dump(), expected_historical_body=RequiredControlCommitmentBody.model_validate(fields)
        )


def test_unvalidated_model_copy_and_construct_refused(fields):
    record = build(fields)
    body = RequiredControlCommitmentBody.model_validate(fields)
    for invalid in [
        record.model_copy(update={"evidence_digest": "f"*64}),
        RequiredControlEvidenceCommitment.model_construct(**{**record.model_dump(), "commitment_hash": "0"*64}),
    ]:
        with pytest.raises(ValidationError):
            verify_required_control_commitment(invalid, expected_historical_body=body)
    with pytest.raises(ValidationError):
        build_required_control_commitment(body.model_copy(update={"required": False}))


def test_explicit_null_and_utc_normalization(fields):
    fields["current_human_approval_proof_digest"] = None
    assert build(fields).current_human_approval_proof_digest is None
    instant = datetime(2030, 1, 1, 9, tzinfo=timezone(timedelta(hours=9)))
    assert canonical_timestamp(instant) == fields["verification_time"]
    with pytest.raises(RCECValidationError):
        canonical_timestamp(datetime(2030, 1, 1))


def test_immutable_fields(fields):
    record = build(fields)
    with pytest.raises(ValidationError):
        record.evidence_digest = "b"*64
