"""Bind the approved Keycloak request separately from replay identity."""

from dataclasses import replace
import json
from uuid import UUID

import pytest

from veritas_os.policy.keycloak_role_grant_binding import (
    KeycloakLabDeployment,
    KeycloakRoleGrantBindingError,
    require_supported_revocation_order,
    KeycloakRoleGrantTarget,
    build_keycloak_role_grant_binding,
    verify_keycloak_role_grant_binding,
)
from veritas_os.security.hash import sha256_hex, sha256_of_canonical_json

TARGET = KeycloakRoleGrantTarget(
    origin="https://keycloak.example.invalid",
    realm_name="veritas-test",
    realm_id=str(UUID(int=1)),
    user_id=str(UUID(int=2)),
    client_id=str(UUID(int=3)),
    role_id=str(UUID(int=4)),
    role_name="report-viewer",
)
INPUTS = {
    "target": TARGET,
    "event_id": "assignment-42",
    "attempt_id": str(UUID(int=5)),
    "deployment_policy_digest": "a" * 64,
}


def test_binding_maps_to_exact_role_request():
    result = build_keycloak_role_grant_binding(**INPUTS)
    assert result.endpoint_url == (
        f"{TARGET.origin}/admin/realms/veritas-test/users/{TARGET.user_id}"
        f"/role-mappings/clients/{TARGET.client_id}"
    )
    assert json.loads(result.body) == [{
        "id": TARGET.role_id,
        "name": "report-viewer",
        "description": f"veritas-keycloak-attempt:{INPUTS['attempt_id']}",
    }]
    assert result.body_digest == sha256_hex(result.body)
    assert result.business_event_key == sha256_of_canonical_json({
        "namespace": "veritas.keycloak-client-role-grant.business-event/v1",
        "event_id": "assignment-42",
        "origin": TARGET.origin,
        "realm_id": TARGET.realm_id,
        "user_id": TARGET.user_id,
        "client_id": TARGET.client_id,
        "role_id": TARGET.role_id,
    })
    assert verify_keycloak_role_grant_binding(
        **INPUTS, approved_reference=result.reference,
    ) == result


def test_replacement_attempt_cannot_change_business_event_key():
    first = build_keycloak_role_grant_binding(**INPUTS)
    replacement = INPUTS | {"attempt_id": str(UUID(int=6)), "deployment_policy_digest": "b" * 64}
    second = build_keycloak_role_grant_binding(**replacement)
    assert second.business_event_key == first.business_event_key
    assert second.body_digest != first.body_digest
    assert second.reference != first.reference


@pytest.mark.parametrize("updates", [
    {"event_id": "assignment-43"},
    {"attempt_id": str(UUID(int=6))},
    {"deployment_policy_digest": "b" * 64},
    {"target": replace(TARGET, realm_name="other-realm")},
    {"target": replace(TARGET, realm_id=str(UUID(int=7)))},
    {"target": replace(TARGET, user_id=str(UUID(int=7)))},
    {"target": replace(TARGET, client_id=str(UUID(int=7)))},
    {"target": replace(TARGET, role_id=str(UUID(int=7)))},
    {"target": replace(TARGET, role_name="other-role")},
    {"target": replace(TARGET, origin="https://other.example.invalid")},
])
def test_approved_reference_cannot_be_rebound(updates):
    original = build_keycloak_role_grant_binding(**INPUTS)
    with pytest.raises(KeycloakRoleGrantBindingError, match="KGR_REFERENCE_MISMATCH"):
        verify_keycloak_role_grant_binding(
            **(INPUTS | updates), approved_reference=original.reference,
        )


@pytest.mark.parametrize("target", [
    replace(TARGET, origin="http://keycloak.example.invalid"),
    replace(TARGET, origin="https://keycloak.example.invalid:443"),
    replace(TARGET, origin="https://keycloak.example.invalid/path"),
    replace(TARGET, origin="https://user@keycloak.example.invalid"),
    replace(TARGET, realm_name="realm/other"),
    replace(TARGET, realm_name="realm%2fother"),
    replace(TARGET, user_id=TARGET.user_id.replace("-", "")),
])
def test_rejects_ambiguous_targets(target):
    with pytest.raises(KeycloakRoleGrantBindingError, match="KGR_TARGET_INVALID"):
        build_keycloak_role_grant_binding(**(INPUTS | {"target": target}))


@pytest.mark.parametrize("updates", [
    {"event_id": ""},
    {"event_id": " foo"},
    {"attempt_id": "not-uuid"},
    {"deployment_policy_digest": "NOT_A_DIGEST"},
])
def test_rejects_invalid_intent_fields(updates):
    with pytest.raises(KeycloakRoleGrantBindingError, match="KGR_INTENT_INVALID"):
        build_keycloak_role_grant_binding(**(INPUTS | updates))


def _lab_deployment():
    return KeycloakLabDeployment(
        replace(TARGET, realm_name="veritas-rehearsal-strict"),
        18443, "fixture-ca", str(UUID(int=7)),
        "writer", "audit-reader", "mapping-reader", "ref", "scope",
        require_proposal_association=True, require_issuance_claim=True,
    )


def test_strict_requirement_bound_without_changing_legacy_digest():
    from dataclasses import asdict

    lab = _lab_deployment()
    old = asdict(lab)
    del old["require_strict_revocation_order"]
    del old["issuer_trust_pin"]
    del old["issuer_trust_root_id"]
    del old["issuer_trust_epoch"]
    old["ca_pem"] = sha256_hex(lab.ca_pem.encode("ascii"))
    assert lab.digest() == sha256_of_canonical_json({"profile": "keycloak-loopback-lab/v1", **old})
    strict = replace(lab, require_strict_revocation_order=True)
    assert strict.digest() != lab.digest()
    params = INPUTS | {"target": lab.target, "deployment_policy_digest": strict.digest()}
    approved = build_keycloak_role_grant_binding(**params)
    with pytest.raises(KeycloakRoleGrantBindingError, match="KGR_REFERENCE_MISMATCH"):
        verify_keycloak_role_grant_binding(
            **(params | {"deployment_policy_digest": lab.digest()}),
            approved_reference=approved.reference,
        )
    require_supported_revocation_order(lab)
    with pytest.raises(KeycloakRoleGrantBindingError, match="KGR_STRICT_REVOCATION_ORDER_UNAVAILABLE"):
        require_supported_revocation_order(strict)


@pytest.mark.parametrize("value", [None, 0, 1, "false", "true"])
def test_strict_requirement_is_exact_bool(value):
    with pytest.raises(KeycloakRoleGrantBindingError, match="KGR_LAB_DEPLOYMENT_INVALID"):
        replace(_lab_deployment(), require_strict_revocation_order=value)


@pytest.mark.asyncio
async def test_strict_profile_rejected_before_database_or_transport(monkeypatch):
    from veritas_os.policy import keycloak_current_issuer_epoch as epoch
    from veritas_os.policy import keycloak_issuance_claim as issuer
    from veritas_os.policy import keycloak_lab_executor as executor
    from veritas_os.policy import keycloak_proposal_association as association
    from veritas_os.policy import keycloak_dispatch_reservation as dispatch
    from veritas_os.policy.keycloak_proposal_ipc import ProposalIPCReceipt
    from veritas_os.storage import db
    from uuid import uuid4

    strict = replace(_lab_deployment(), require_strict_revocation_order=True)
    calls = []

    async def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("strict profile reached protected dependency")

    monkeypatch.setattr(db, "get_pool", forbidden)
    monkeypatch.setattr(executor.asyncio, "open_connection", forbidden)
    error = "KGR_STRICT_REVOCATION_ORDER_UNAVAILABLE"
    with pytest.raises(KeycloakRoleGrantBindingError, match=error):
        await epoch.require_current_issuer_epoch(strict)
    with pytest.raises(KeycloakRoleGrantBindingError, match=error):
        async with epoch.current_issuer_epoch_fence(strict):
            pytest.fail("strict fence yielded")
    with pytest.raises(KeycloakRoleGrantBindingError, match=error):
        await association.associate_keycloak_proposal(
            receipt=ProposalIPCReceipt("PROPOSAL_ONLY", str(uuid4())),
            event_id="strict-event", deployment=strict,
        )
    with pytest.raises(KeycloakRoleGrantBindingError, match=error):
        await issuer.issue_associated_keycloak_authorization(
            None, None, "", "", event_id="strict-event", attempt_id=str(uuid4()),
            deployment=strict, source_inputs=None, governance_inputs=None,
            trust_inputs=None, authorization_issuer_signer=None,
        )
    with pytest.raises(KeycloakRoleGrantBindingError, match=error):
        executor.KeycloakLabExecutor(
            strict, trusted_clock=None, load_current_inputs=None, resolve_writer=forbidden,
        )
    with pytest.raises(KeycloakRoleGrantBindingError, match=error):
        await dispatch.reserve_keycloak_dispatch(
            target=strict.target, event_id="strict-event", attempt_id=str(uuid4()),
            deployment_policy_digest=strict.digest(), authorization=None,
            source_inputs=None, governance_inputs=None, trust_inputs=None,
            consumption=None, deployment=strict,
        )
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("entrypoint", ["reserve_keycloak_dispatch", "reserve_and_commit_keycloak_dispatch"])
async def test_strict_pinned_profile_denied_before_reservation_inputs(monkeypatch, entrypoint):
    from veritas_os.policy import keycloak_dispatch_reservation as dispatch
    from veritas_os.storage import db

    deployment = replace(
        _lab_deployment(),
        require_proposal_association=True,
        require_issuance_claim=True,
        issuer_trust_pin="a" * 64,
        issuer_trust_root_id="fixture-issuer-root",
        issuer_trust_epoch=1,
        require_strict_revocation_order=True,
    )

    def forbidden(*args, **kwargs):
        pytest.fail("unsupported provider profile reached authorization or storage checks")

    monkeypatch.setattr(dispatch, "require_pinned_issuer_trust", forbidden)
    monkeypatch.setattr(dispatch, "require_current_issuer_epoch", forbidden)
    monkeypatch.setattr(dispatch, "_verify_keycloak_dispatch", forbidden)
    monkeypatch.setattr(db, "get_pool", forbidden)

    with pytest.raises(KeycloakRoleGrantBindingError, match="^KGR_STRICT_REVOCATION_ORDER_UNAVAILABLE$"):
        await getattr(dispatch, entrypoint)(
            target=deployment.target, event_id="strict-event", attempt_id=INPUTS["attempt_id"],
            deployment_policy_digest=deployment.digest(), authorization=None,
            source_inputs=None, governance_inputs=None, trust_inputs=None,
            consumption=None, deployment=deployment,
        )
