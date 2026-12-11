"""Issue and verify Native Bind Authorization for the disposable provider rehearsal."""

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from veritas_os.policy.keycloak_dispatch_reservation import _verify_keycloak_dispatch
from veritas_os.policy.keycloak_role_grant_binding import (
    ACTION,
    KeycloakRoleGrantBinding,
    KeycloakRoleGrantBindingError,
    KeycloakRoleGrantTarget,
    build_keycloak_role_grant_binding,
)
from veritas_os.policy.native_bind_authorization import NativeBindAuthorizationArtifact
from veritas_os.security.hash import sha256_of_canonical_json
from veritas_os.tests.test_sandbox_action_binding import contract
from veritas_os.tests.test_sandbox_action_binding_integration import issue_for_action


def verify_fixture_grant(
    directory: Path, target: KeycloakRoleGrantTarget,
) -> tuple[NativeBindAuthorizationArtifact, KeycloakRoleGrantBinding, bytes]:
    """Verify the exact request and exercise a target substitution before transport."""
    request = {
        "target": target,
        "event_id": str(uuid4()),
        "attempt_id": str(uuid4()),
        "deployment_policy_digest": sha256_of_canonical_json({
            "profile": "disposable-keycloak-provider-rehearsal/v1",
            "origin": target.origin,
            "realm_id": target.realm_id,
        }),
    }
    binding = build_keycloak_role_grant_binding(**request)
    grant, inputs = issue_for_action(
        directory,
        {
            "intended_action": ACTION,
            "target_system": "synthetic-keycloak",
            "target_resource": binding.endpoint_url,
            "evidence_refs": [binding.reference],
            "required_human_approval": True,
        },
        replace(
            contract(), id=ACTION, action_class=ACTION,
            human_approval_rules={"required": True, "minimum_approvals": 1},
        ),
        endpoint_overrides={"endpoint_host": "keycloak.example.invalid", "endpoint_path_prefix": "/admin"},
        credential_overrides={},
    )
    substituted = {**request, "target": replace(target, user_id=str(uuid4()))}
    try:
        _verify_keycloak_dispatch(authorization=grant, **substituted, **inputs)
    except KeycloakRoleGrantBindingError as exc:
        if str(exc) != "KGR_REFERENCE_MISMATCH":
            raise
    else:
        raise AssertionError("native binding accepted a substituted user")

    verified, verified_binding = _verify_keycloak_dispatch(authorization=grant, **request, **inputs)
    issuer = inputs["trust_inputs"].authorization_issuer_signature_verifier
    pinned_key = issuer.trusted_public_keys[verified.authorization_issuer_signer.key_id]
    return verified, verified_binding, pinned_key
