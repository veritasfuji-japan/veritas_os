"""RCEC-03B selection tests; no runtime enforcement or trust custody claim."""
from dataclasses import replace
from datetime import timedelta

import pytest
from pydantic import ValidationError

from veritas_os.policy.native_bind_authorization_consumption import (
    _validate_reconciliation_capability_execution_policy,
)
from veritas_os.policy.required_control_deployment_profile import (
    RequiredControlDeploymentProfile,
    RequiredControlProfileError,
)
from veritas_os.policy.required_control_policy_selection import (
    select_required_control_policy,
)
from veritas_os.tests.test_required_control_deployment_profile import (
    NOW,
    expected as expected_fixture,
    profile as profile_fixture,
)

profile = profile_fixture
expected = expected_fixture


def select(profiles, expected, now=NOW):
    return select_required_control_policy(profiles, expected=expected, now=now)


def alternate(profile):
    return RequiredControlDeploymentProfile.model_validate({
        **profile.model_dump(),
        "profile_id": "other-profile",
        "route_id": "other-route",
    })


def test_exact_selection_and_native_anchor_mapping(profile, expected):
    other = alternate(profile)
    result = select((other, profile), expected)
    assert result == select((profile, other), expected)
    assert result.profile == profile
    assert result.profile_digest == expected.profile_digest
    assert result.policy_digest == profile.policy.digest()
    native = result.native_policy
    anchors = profile.policy
    assert native.require_authoritative_reconciliation is True
    assert native.policy_id == anchors.policy_id
    assert native.current_target_configuration_digest == anchors.target_configuration_digest
    assert native.expected_verifier_id == anchors.verifier_id
    assert native.expected_verifier_policy_id == anchors.verifier_policy_id
    assert native.expected_verifier_policy_hash == anchors.verifier_policy_hash
    assert native.expected_evidence_digest == anchors.evidence_digest
    assert native.expected_trust_policy_id == anchors.verifier_trust_policy_id
    assert native.expected_trust_policy_hash == anchors.verifier_trust_policy_hash
    _validate_reconciliation_capability_execution_policy(native)
    # A constructed or replaced native policy is NOT a sealed selection.
    assert replace(native, require_authoritative_reconciliation=False) != native


@pytest.mark.parametrize("registry", [None, (), [], {}])
def test_missing_registry_refused(expected, registry):
    with pytest.raises(RequiredControlProfileError, match="REGISTRY_REQUIRED"):
        select(registry, expected)


def test_no_match_never_means_optional(profile, expected):
    with pytest.raises(RequiredControlProfileError, match="NO_MATCH"):
        select((alternate(profile),), expected)


@pytest.mark.parametrize("key", ["route_id", "effect_boundary_id", "operation_id"])
def test_wrong_route_refused(profile, expected, key):
    with pytest.raises(RequiredControlProfileError, match="NO_MATCH"):
        select((profile,), expected.model_copy(update={key: "wrong"}))


def test_duplicate_profile_and_route_refused(profile, expected):
    with pytest.raises(RequiredControlProfileError, match="AMBIGUOUS"):
        select((profile, profile), expected)
    same_route = profile.model_copy(update={"profile_id": "other"})
    with pytest.raises(RequiredControlProfileError, match="AMBIGUOUS"):
        select((profile, same_route), expected)
    same_id = profile.model_copy(update={"route_id": "other"})
    with pytest.raises(RequiredControlProfileError, match="AMBIGUOUS"):
        select((profile, same_id), expected)


def test_ambiguous_unrelated_routes_refused(profile, expected):
    other = alternate(profile)
    with pytest.raises(RequiredControlProfileError, match="AMBIGUOUS"):
        select((profile, other, other), expected)


@pytest.mark.parametrize("bad", [None, {}, "optional", False])
def test_malformed_registry_entry_refused(profile, expected, bad):
    with pytest.raises(RequiredControlProfileError, match="PROFILE_INVALID"):
        select((profile, bad), expected)


def test_invalid_unrelated_profile_refused(profile, expected):
    other = alternate(profile)
    invalid = other.model_copy(update={
        "policy": other.policy.model_copy(update={"required": False})
    })
    with pytest.raises(ValidationError):
        select((profile, invalid), expected)


def test_missing_expected_context_refused(profile):
    with pytest.raises(RequiredControlProfileError, match="CONTEXT_REQUIRED"):
        select((profile,), None)


def test_rehashed_profile_substitution_refused(profile, expected):
    changed = profile.model_copy(update={
        "policy": profile.policy.model_copy(update={"evidence_digest": "0" * 64})
    })
    assert changed.digest() != expected.profile_digest
    with pytest.raises(RequiredControlProfileError, match="PIN_MISMATCH"):
        select((changed,), expected)


def test_current_epoch_and_target_refused(profile, expected):
    with pytest.raises(RequiredControlProfileError, match="EPOCH_MISMATCH"):
        select((profile,), expected.model_copy(update={"policy_epoch": 4}))
    with pytest.raises(RequiredControlProfileError, match="CONTEXT_MISMATCH"):
        select((profile,), expected.model_copy(update={"target_configuration_digest": "0" * 64}))


@pytest.mark.parametrize("seconds", [-1, 300, 301])
def test_expired_or_future_profile_refused(profile, expected, seconds):
    with pytest.raises(RequiredControlProfileError, match="NOT_CURRENT"):
        select((profile,), expected, NOW + timedelta(seconds=seconds))
