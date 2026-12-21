"""Required-only policy selection from deployment-owned inputs (RCEC-03B).

The selector is a pure composition primitive, not a trusted configuration
loader or epoch service. Its caller must own the registry and independent
pins, derive the route from the actual verified operation, and supply a
trusted current clock. Never expose these inputs as request parameters.
No existing runtime route is enrolled by this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veritas_os.policy.native_bind_authorization_consumption import (
    ReconciliationCapabilityExecutionPolicy,
)
from veritas_os.policy.required_control_deployment_profile import (
    RequiredControlDeploymentProfile,
    RequiredControlExpectedContext,
    RequiredControlProfileError,
    validate_pinned_required_control_profile,
)


@dataclass(frozen=True)
class SelectedRequiredControlPolicy:
    """Validated selection data, not a sealed proof or execution authority."""

    profile: RequiredControlDeploymentProfile
    profile_digest: str
    policy_digest: str
    native_policy: ReconciliationCapabilityExecutionPolicy


def select_required_control_policy(
    profiles: tuple[RequiredControlDeploymentProfile, ...],
    *,
    expected: RequiredControlExpectedContext,
    now: datetime,
) -> SelectedRequiredControlPolicy:
    """Require exactly one route match; never fall back to optional policy.

    All supplied profiles are structurally validated before matching. The
    registry is a snapshot of required-only profiles, not an authorization
    registry. A nonmatching route raises rather than implying non-enrollment.
    An independent deployment owner must establish enrollment before calling.
    """
    if type(expected) is not RequiredControlExpectedContext:
        raise RequiredControlProfileError("RCEC_SELECTION_CONTEXT_REQUIRED")
    context = RequiredControlExpectedContext.model_validate(
        expected.model_dump(mode="python")
    )
    if type(profiles) is not tuple or not profiles:
        raise RequiredControlProfileError("RCEC_SELECTION_REGISTRY_REQUIRED")

    candidates = []
    seen_ids = set()
    seen_routes = set()
    for profile in profiles:
        if type(profile) is not RequiredControlDeploymentProfile:
            raise RequiredControlProfileError("RCEC_SELECTION_PROFILE_INVALID")
        checked = RequiredControlDeploymentProfile.model_validate(
            profile.model_dump(mode="python")
        )
        route = (checked.route_id, checked.effect_boundary_id, checked.operation_id)
        if checked.profile_id in seen_ids or route in seen_routes:
            raise RequiredControlProfileError("RCEC_SELECTION_AMBIGUOUS")
        seen_ids.add(checked.profile_id)
        seen_routes.add(route)
        if route == (context.route_id, context.effect_boundary_id, context.operation_id):
            candidates.append(checked)

    if len(candidates) != 1:
        raise RequiredControlProfileError("RCEC_SELECTION_NO_MATCH")
    selected = validate_pinned_required_control_profile(
        candidates[0], expected=context, now=now
    )
    anchors = selected.policy
    return SelectedRequiredControlPolicy(
        profile=selected,
        profile_digest=selected.digest(),
        policy_digest=anchors.digest(),
        native_policy=ReconciliationCapabilityExecutionPolicy(
            policy_id=anchors.policy_id,
            require_authoritative_reconciliation=True,
            current_target_configuration_digest=anchors.target_configuration_digest,
            expected_verifier_id=anchors.verifier_id,
            expected_verifier_policy_id=anchors.verifier_policy_id,
            expected_verifier_policy_hash=anchors.verifier_policy_hash,
            expected_evidence_digest=anchors.evidence_digest,
            expected_trust_policy_id=anchors.verifier_trust_policy_id,
            expected_trust_policy_hash=anchors.verifier_trust_policy_hash,
        ),
    )
