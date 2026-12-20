"""Pinned required-control deployment profile validation (RCEC-03A).

No loader, key custody, enrollment, execution-path enforcement or permission
is implemented here. The pin, current epoch, clock and expected operation
must originate independently from a trusted deployment boundary. A caller
who controls both the profile and its pin can construct matching values.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from veritas_os.policy.required_control_evidence_commitment import (
    Hash,
    Identifier,
    Timestamp,
    canonical_timestamp,
)
from veritas_os.security.hash import sha256_of_canonical_json


class RequiredControlProfileError(ValueError):
    """Non-authorizing profile validation refusal."""


class RequiredControlPolicyAnchors(BaseModel):
    """All anchors required for the authoritative reconciliation gate."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    format_version: Literal["rcec-required-policy/v1"]
    policy_id: Identifier
    required: Literal[True]
    target_configuration_digest: Hash
    verifier_id: Identifier
    verifier_policy_id: Identifier
    verifier_policy_hash: Hash
    evidence_digest: Hash
    verifier_trust_policy_id: Identifier
    verifier_trust_policy_hash: Hash

    @model_validator(mode="before")
    @classmethod
    def require_boolean(cls, data):
        if isinstance(data, dict) and data.get("required") is not True:
            raise RequiredControlProfileError("RCEC_PROFILE_REQUIRED_FLAG")
        return data

    def digest(self) -> str:
        """Canonical policy identity, not proof of policy provenance."""
        checked = RequiredControlPolicyAnchors.model_validate(
            self.model_dump(mode="python")
        )
        return sha256_of_canonical_json(checked.model_dump(mode="json"))


class RequiredControlDeploymentProfile(BaseModel):
    """One explicit required route, not a default or optional profile."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    format_version: Literal["rcec-deployment-profile/v1"]
    profile_id: Identifier
    policy_epoch: Annotated[int, Field(strict=True, ge=1, le=2**53 - 1)]
    route_id: Identifier
    effect_boundary_id: Identifier
    operation_id: Identifier
    endpoint_identity_binding_digest: Hash
    credential_scope_binding_digest: Hash
    valid_from: Timestamp
    valid_until: Timestamp
    policy: RequiredControlPolicyAnchors

    @model_validator(mode="after")
    def validate_window(self):
        start = _parse_time(self.valid_from)
        end = _parse_time(self.valid_until)
        if start >= end:
            raise RequiredControlProfileError("RCEC_PROFILE_WINDOW_INVALID")
        return self

    def digest(self) -> str:
        """Bind the complete versioned profile including policy anchors."""
        checked = RequiredControlDeploymentProfile.model_validate(
            self.model_dump(mode="python")
        )
        return sha256_of_canonical_json(checked.model_dump(mode="json"))


class RequiredControlExpectedContext(BaseModel):
    """Independent deployment selection and verified target/context inputs."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    profile_id: Identifier
    profile_digest: Hash
    policy_epoch: Annotated[int, Field(strict=True, ge=1, le=2**53 - 1)]
    route_id: Identifier
    effect_boundary_id: Identifier
    operation_id: Identifier
    endpoint_identity_binding_digest: Hash
    credential_scope_binding_digest: Hash
    target_configuration_digest: Hash


def _parse_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
        if canonical_timestamp(parsed) != value:
            raise ValueError("noncanonical")
    except (ValueError, TypeError, OverflowError):
        raise RequiredControlProfileError("RCEC_PROFILE_TIME_INVALID") from None
    return parsed


def validate_pinned_required_control_profile(
    profile: RequiredControlDeploymentProfile,
    *,
    expected: RequiredControlExpectedContext,
    now: datetime,
) -> RequiredControlDeploymentProfile:
    """Validate a required profile against independent pins and current context.

    This is not a source of trust. No default profile, optional-mode fallback
    or permission object is returned. Downstream trusted integration must
    enforce this check on every enrolled entrypoint before any consumption.
    """
    if type(profile) is not RequiredControlDeploymentProfile:
        raise RequiredControlProfileError("RCEC_PROFILE_REQUIRED")
    if type(expected) is not RequiredControlExpectedContext:
        raise RequiredControlProfileError("RCEC_PROFILE_EXPECTED_CONTEXT_REQUIRED")
    checked = RequiredControlDeploymentProfile.model_validate(
        profile.model_dump(mode="python")
    )
    context = RequiredControlExpectedContext.model_validate(
        expected.model_dump(mode="python")
    )
    if checked.digest() != context.profile_digest:
        raise RequiredControlProfileError("RCEC_PROFILE_PIN_MISMATCH")
    if checked.policy_epoch != context.policy_epoch:
        raise RequiredControlProfileError("RCEC_PROFILE_EPOCH_MISMATCH")
    if (
        checked.profile_id,
        checked.route_id,
        checked.effect_boundary_id,
        checked.operation_id,
        checked.endpoint_identity_binding_digest,
        checked.credential_scope_binding_digest,
        checked.policy.target_configuration_digest,
    ) != (
        context.profile_id,
        context.route_id,
        context.effect_boundary_id,
        context.operation_id,
        context.endpoint_identity_binding_digest,
        context.credential_scope_binding_digest,
        context.target_configuration_digest,
    ):
        raise RequiredControlProfileError("RCEC_PROFILE_CONTEXT_MISMATCH")
    try:
        current = _parse_time(canonical_timestamp(now))
    except (ValueError, TypeError, OverflowError):
        raise RequiredControlProfileError("RCEC_PROFILE_CLOCK_INVALID") from None
    if not _parse_time(checked.valid_from) <= current < _parse_time(checked.valid_until):
        raise RequiredControlProfileError("RCEC_PROFILE_NOT_CURRENT")
    return checked
