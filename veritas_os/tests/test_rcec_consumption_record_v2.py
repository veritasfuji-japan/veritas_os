"""RCEC-04A structural checks; no store, authority or effect is exercised."""
import hashlib
import json

import pytest
from pydantic import ValidationError

from veritas_os.policy.live_adapter_bind_authorization_consumption_store import (
    AuthorizationConsumptionRecord,
    build_authorization_consumption_record,
)
from veritas_os.policy.rcec_consumption_record_v2 import (
    RCECConsumptionRecordV2,
    build_rcec_consumption_record_v2,
    verify_rcec_consumption_record_v2,
)
from veritas_os.policy.required_control_evidence_commitment import (
    RCECValidationError,
    RequiredControlCommitmentBody,
    RequiredControlPreparedEvidence,
)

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


def historical(fields):
    return RequiredControlCommitmentBody.model_validate(fields)


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def rehash(data):
    body = {k: v for k, v in data.items() if k not in {"consumption_id", "consumption_hash"}}
    h = digest(body)
    return {**body, "consumption_id": f"labac:v2:sha256:{h}", "consumption_hash": h}


@pytest.mark.parametrize("capability", ["AUTHORITATIVE_QUERY", "AUTHORITATIVE_EVIDENCE"])
def test_roundtrip_and_canonical_hash(fields, capability):
    body = historical({**fields, "capability_class": capability})
    record = build_rcec_consumption_record_v2(body)
    data = record.model_dump(mode="json")
    assert rehash(data) == data
    assert record.required_control_commitment.commitment_hash == digest(
        record.required_control_commitment.model_dump(mode="json", exclude={"commitment_hash"})
    )
    assert RCECConsumptionRecordV2.model_validate_json(record.model_dump_json()) == record
    assert verify_rcec_consumption_record_v2(record, expected_historical_body=body) == record
    assert build_rcec_consumption_record_v2(historical(dict(reversed(list(
        {**fields, "capability_class": capability}.items()
    ))))) == record


@pytest.mark.parametrize("field,value", [
    ("live_adapter_bind_authorization_id", "auth-b"),
    ("live_adapter_bind_authorization_hash", "0" * 64),
    ("idempotency_key", "idem-b"),
    ("bind_context_hash", "0" * 64),
    ("execution_intent_id", "intent-b"),
    ("execution_intent_hash", "0" * 64),
    ("endpoint_identity_binding_digest", "0" * 64),
    ("credential_reference_digest", "0" * 64),
    ("credential_scope_binding_digest", "0" * 64),
    ("consumed_at", "2030-01-01T00:00:02+00:00"),
])
def test_outer_rehash_cannot_hide_mismatched_lineage(fields, field, value):
    data = build_rcec_consumption_record_v2(historical(fields)).model_dump(mode="json")
    with pytest.raises(ValidationError, match="RCEC_CONSUMPTION_LINEAGE_MISMATCH"):
        RCECConsumptionRecordV2.model_validate(rehash({**data, field: value}))


@pytest.mark.parametrize("field,value", [
    ("profile_digest", "0" * 64), ("policy_epoch", 2), ("route_id", "route-b"),
    ("effect_boundary_id", "boundary-b"), ("required_policy_digest", "0" * 64),
    ("evidence_digest", "0" * 64), ("verification_proof_hash", "0" * 64),
    ("verifier_trust_policy_hash", "0" * 64), ("authorization_id", "auth-b"),
    ("execution_intent_hash", "0" * 64), ("current_runtime_risk_hash", "0" * 64),
    ("current_human_approval_proof_digest", None), ("consumed_at", "2030-01-01T00:00:02+00:00"),
])
def test_valid_coordinated_rehash_fails_independent_history(fields, field, value):
    original = historical(fields)
    changed = build_rcec_consumption_record_v2(historical({**fields, field: value}))
    with pytest.raises(RCECValidationError, match="RCEC_CONSUMPTION_EXPECTED_HISTORY_MISMATCH"):
        verify_rcec_consumption_record_v2(changed, expected_historical_body=original)


@pytest.mark.parametrize("field,value", [
    ("format_version", "live-adapter-bind-authorization-consumption/v1"),
    ("format_version", "live-adapter-bind-authorization-consumption/v3"),
    ("single_use_enforced", False), ("single_use_enforced", 1),
    ("single_use_enforced", "true"), ("consumption_state", "PREPARED"),
    ("consumed_at", "2030-01-01T00:00:01Z"),
    ("required_control_commitment", None), ("permission", True),
])
def test_invalid_and_downgraded_records_rejected(fields, field, value):
    data = build_rcec_consumption_record_v2(historical(fields)).model_dump(mode="json")
    with pytest.raises(ValidationError):
        RCECConsumptionRecordV2.model_validate(rehash({**data, field: value}))


def test_required_fields_and_digest_namespace(fields):
    data = build_rcec_consumption_record_v2(historical(fields)).model_dump(mode="json")
    for key in data:
        with pytest.raises(ValidationError):
            RCECConsumptionRecordV2.model_validate({k: v for k, v in data.items() if k != key})
    for key, value in (
        ("consumption_hash", "0" * 64),
        ("consumption_id", "labac:v1:sha256:" + data["consumption_hash"]),
        ("consumption_id", "labac:v2:sha256:" + "0" * 64),
    ):
        with pytest.raises(ValidationError):
            RCECConsumptionRecordV2.model_validate({**data, key: value})


def test_nested_hash_and_unchecked_copy_rejected(fields):
    body = historical(fields)
    record = build_rcec_consumption_record_v2(body)
    data = record.model_dump(mode="json")
    data["required_control_commitment"]["evidence_digest"] = "0" * 64
    with pytest.raises(ValidationError):
        RCECConsumptionRecordV2.model_validate(rehash(data))
    unchecked = record.model_copy(update={"consumption_hash": "0" * 64})
    with pytest.raises(ValidationError):
        verify_rcec_consumption_record_v2(unchecked, expected_historical_body=body)
    nested = record.required_control_commitment.model_copy(update={"evidence_digest": "0" * 64})
    unchecked_nested = record.model_copy(update={"required_control_commitment": nested})
    with pytest.raises(ValidationError):
        verify_rcec_consumption_record_v2(unchecked_nested, expected_historical_body=body)


def test_prepared_raw_and_v1_are_not_v2(fields):
    body = historical(fields)
    prepared_fields = {k: v for k, v in fields.items() if k != "consumed_at"}
    prepared_fields["format_version"] = "required-control-prepared-evidence/v1"
    prepared = RequiredControlPreparedEvidence.model_validate(prepared_fields)
    for invalid in (prepared, body.model_dump()):
        with pytest.raises(RCECValidationError, match="BODY_TYPE"):
            build_rcec_consumption_record_v2(invalid)
    v2 = build_rcec_consumption_record_v2(body)
    assert not isinstance(v2, AuthorizationConsumptionRecord)
    with pytest.raises(ValidationError):
        AuthorizationConsumptionRecord.model_validate(v2.model_dump())
    with pytest.raises(RCECValidationError, match="RCEC_CONSUMPTION_TYPE_INVALID"):
        verify_rcec_consumption_record_v2(v2.model_dump(), expected_historical_body=body)


def test_legacy_hash_unchanged_and_v1_cannot_enter_v2(fields):
    body = historical(fields)
    v2 = build_rcec_consumption_record_v2(body)
    legacy_fields = v2.model_dump(exclude={
        "format_version", "consumption_state", "single_use_enforced",
        "consumption_id", "consumption_hash", "required_control_commitment",
    })
    v1 = build_authorization_consumption_record(**legacy_fields)
    expected_hash = digest({
        "format_version": "live-adapter-bind-authorization-consumption/v1",
        **legacy_fields, "consumption_state": "CONSUMED", "single_use_enforced": True,
    })
    assert v1.consumption_hash == expected_hash
    assert v1.consumption_id == "labac:v1:sha256:" + expected_hash
    assert v2.consumption_hash != v1.consumption_hash
    assert AuthorizationConsumptionRecord.model_validate_json(v1.model_dump_json()) == v1
    with pytest.raises(ValidationError):
        RCECConsumptionRecordV2.model_validate(v1.model_dump())


def test_immutable_record(fields):
    record = build_rcec_consumption_record_v2(historical(fields))
    with pytest.raises(ValidationError):
        record.consumption_state = "PREPARED"
