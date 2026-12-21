"""RCEC-03A profile checks; no trusted loader or runtime gate is simulated."""
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from veritas_os.policy.required_control_deployment_profile import (
    RequiredControlDeploymentProfile,
    RequiredControlExpectedContext,
    RequiredControlProfileError,
    validate_pinned_required_control_profile,
)
from veritas_os.security.hash import sha256_of_canonical_json

NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def profile():
    return RequiredControlDeploymentProfile.model_validate({
        "format_version": "rcec-deployment-profile/v1",
        "profile_id": "lab-profile",
        "policy_epoch": 3,
        "route_id": "lab-route",
        "effect_boundary_id": "lab-boundary",
        "operation_id": "record-label",
        "endpoint_identity_binding_digest": "a" * 64,
        "credential_scope_binding_digest": "b" * 64,
        "valid_from": NOW.isoformat(),
        "valid_until": (NOW + timedelta(minutes=5)).isoformat(),
        "policy": {
            "format_version": "rcec-required-policy/v1",
            "policy_id": "required-reconciliation",
            "required": True,
            "target_configuration_digest": "c" * 64,
            "verifier_id": "verifier",
            "verifier_policy_id": "verifier-policy",
            "verifier_policy_hash": "d" * 64,
            "evidence_digest": "e" * 64,
            "verifier_trust_policy_id": "trust",
            "verifier_trust_policy_hash": "f" * 64,
        },
    })


@pytest.fixture
def expected(profile):
    # Test-only independently retained pin/context. No production trust claim.
    return RequiredControlExpectedContext(
        profile_id="lab-profile",
        profile_digest=profile.digest(),
        policy_epoch=3,
        route_id="lab-route",
        effect_boundary_id="lab-boundary",
        operation_id="record-label",
        endpoint_identity_binding_digest="a" * 64,
        credential_scope_binding_digest="b" * 64,
        target_configuration_digest="c" * 64,
    )


def check(profile, expected, now=NOW):
    return validate_pinned_required_control_profile(
        profile, expected=expected, now=now
    )


def test_pinned_profile_roundtrip(profile, expected):
    restored = RequiredControlDeploymentProfile.model_validate_json(
        profile.model_dump_json()
    )
    assert check(restored, expected) == profile
    assert profile.digest() == sha256_of_canonical_json(
        profile.model_dump(mode="json")
    )
    assert profile.policy.digest() == sha256_of_canonical_json(
        profile.policy.model_dump(mode="json")
    )


@pytest.mark.parametrize("value", [None, {}, False, "optional"])
def test_missing_or_untyped_profile(profile, expected, value):
    with pytest.raises(RequiredControlProfileError, match="RCEC_PROFILE_REQUIRED"):
        check(value, expected)


def test_expected_context_required(profile):
    with pytest.raises(RequiredControlProfileError, match="EXPECTED_CONTEXT_REQUIRED"):
        check(profile, None)


@pytest.mark.parametrize("key,value", [
    ("profile_id", "other"), ("policy_epoch", 4), ("route_id", "other"),
    ("effect_boundary_id", "other"), ("operation_id", "other"),
    ("endpoint_identity_binding_digest", "0" * 64),
    ("credential_scope_binding_digest", "0" * 64),
    ("valid_until", "2030-01-01T00:06:00+00:00"),
])
def test_changed_profile_rejected_by_independent_pin(profile, expected, key, value):
    changed = RequiredControlDeploymentProfile.model_validate({
        **profile.model_dump(), key: value,
    })
    assert changed.digest() != profile.digest()
    with pytest.raises(RequiredControlProfileError, match="PIN_MISMATCH"):
        check(changed, expected)


@pytest.mark.parametrize("key,value", [
    ("policy_id", "other"), ("target_configuration_digest", "0" * 64),
    ("verifier_id", "other"), ("verifier_policy_id", "other"),
    ("verifier_policy_hash", "0" * 64), ("evidence_digest", "0" * 64),
    ("verifier_trust_policy_id", "other"), ("verifier_trust_policy_hash", "0" * 64),
])
def test_rehashed_policy_substitution(profile, expected, key, value):
    fields = profile.model_dump()
    fields["policy"][key] = value
    changed = RequiredControlDeploymentProfile.model_validate(fields)
    assert changed.policy.digest() != profile.policy.digest()
    with pytest.raises(RequiredControlProfileError, match="PIN_MISMATCH"):
        check(changed, expected)


@pytest.mark.parametrize("key,value", [
    ("profile_id", "other"), ("route_id", "other"),
    ("effect_boundary_id", "other"), ("operation_id", "other"),
    ("endpoint_identity_binding_digest", "0" * 64),
    ("credential_scope_binding_digest", "0" * 64),
    ("target_configuration_digest", "0" * 64),
])
def test_independent_context_mismatch(profile, expected, key, value):
    wrong = expected.model_copy(update={key: value})
    with pytest.raises(RequiredControlProfileError, match="CONTEXT_MISMATCH"):
        check(profile, wrong)


def test_stale_epoch_even_with_matching_pin(profile, expected):
    with pytest.raises(RequiredControlProfileError, match="EPOCH_MISMATCH"):
        check(profile, expected.model_copy(update={"policy_epoch": 4}))


@pytest.mark.parametrize("value", [False, 1, "true", None])
def test_required_flag_cannot_be_downgraded(profile, value):
    fields = profile.model_dump()
    fields["policy"]["required"] = value
    with pytest.raises(ValidationError):
        RequiredControlDeploymentProfile.model_validate(fields)


def test_missing_and_extra_fields_refused(profile):
    fields = profile.model_dump()
    for key in fields:
        with pytest.raises(ValidationError):
            RequiredControlDeploymentProfile.model_validate({
                k: v for k, v in fields.items() if k != key
            })
    for key in fields["policy"]:
        missing = {**fields, "policy": {
            k: v for k, v in fields["policy"].items() if k != key
        }}
        with pytest.raises(ValidationError):
            RequiredControlDeploymentProfile.model_validate(missing)
    with pytest.raises(ValidationError):
        RequiredControlDeploymentProfile.model_validate({
            **fields, "execution_permission": True
        })


@pytest.mark.parametrize("delta", [-1, 300, 301])
def test_not_current(profile, expected, delta):
    with pytest.raises(RequiredControlProfileError, match="NOT_CURRENT"):
        check(profile, expected, NOW + timedelta(seconds=delta))


def test_clock_and_unvalidated_copy_refused(profile, expected):
    with pytest.raises(RequiredControlProfileError, match="CLOCK_INVALID"):
        check(profile, expected, NOW.replace(tzinfo=None))
    with pytest.raises(ValidationError):
        check(profile.model_copy(update={"policy_epoch": True}), expected)
    with pytest.raises(ValidationError):
        check(profile, expected.model_copy(update={"policy_epoch": True}))
    invalid = profile.policy.model_copy(update={"required": False})
    with pytest.raises(ValidationError):
        check(profile.model_copy(update={"policy": invalid}), expected)
