"""Cross-boundary attacks against native v2 issuance, with real verifiers."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import multiprocessing
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.policy import native_bind_authorization as module
from veritas_os.policy.native_remote_issuer_signing import (
    MAX_SIGNING_PAYLOAD, OneShotNativeSigningService, RemoteNativeIssuerSigner,
)
from veritas_os.policy.native_issuer_trust_anchor import (
    issuer_trust_digest, require_pinned_issuer_trust,
    recheck_pinned_issuer_trust,
)
from veritas_os.tests.test_native_bind_authorization import (
    issued as issued_fixture,
    api_risk_source as source_fixture,
    _setup,
    _resign,
)

pytestmark = pytest.mark.slow
issued = issued_fixture
api_risk_source = source_fixture


def test_schema_matches_native_model(issued):
    artifact, *_ = issued
    schema = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "schemas/native-live-adapter-bind-authorization-v2.schema.json"
        ).read_text()
    )
    expected = module.NativeBindAuthorizationArtifact.model_json_schema()
    assert {k: v for k, v in schema.items() if k != "$schema"} == expected
    Draft202012Validator(schema).validate(artifact.model_dump(mode="json"))


def test_complete_rebuilt_not_required_attack_against_original_contract(issued):
    _, original_inputs, _, risk, *_ = issued
    if not risk.required_human_approval:
        pytest.skip("downgrade requires the REQUIRED baseline")
    original = original_inputs["governance_inputs"]
    forged_contract = replace(
        original.action_contract,
        human_approval_rules={"required": False, "minimum_approvals": 0},
    )
    assert forged_contract.id == original.action_contract.id
    assert forged_contract.version == original.action_contract.version
    attacker_artifact, attacker_inputs, *_ = _setup(
        original.expected_source,
        forged_contract,
        original_inputs["source_inputs"].expected_verified_at,
    )
    assert attacker_artifact.human_approval_requirement_status == "NOT_REQUIRED"
    # Even an authenticated issuer cannot turn its embedded, completely rebuilt
    # HARR/satisfaction/final/risk/authorization into the external policy anchor.
    with pytest.raises(ValueError):
        module.verify_native_bind_authorization(
            attacker_artifact,
            **{
                **attacker_inputs,
                "governance_inputs": replace(
                    attacker_inputs["governance_inputs"],
                    action_contract=original.action_contract,
                    expected_source=original.expected_source,
                ),
            },
        )


@pytest.mark.parametrize("target", ["authority", "human", "go"])
def test_corrupt_upstream_signature_cannot_issue(issued, target):
    _, inputs, signer, risk, decision, start, end = issued
    changed = dict(inputs)
    if target == "go":
        decision = deepcopy(decision)
        decision["signature"] = "A" * 88
    else:
        gov = inputs["governance_inputs"]
        field = (
            "signed_authority_evidence_artifact"
            if target == "authority"
            else "signed_human_approval_artifact"
        )
        artifact = deepcopy(getattr(gov, field))
        if artifact is None:
            artifact = {"signature": "A" * 88}
        else:
            artifact["signature"] = "A" * 88
        changed["governance_inputs"] = replace(gov, **{field: artifact})
    with pytest.raises(ValueError):
        module.issue_native_bind_authorization(
            risk, decision, start, end, **changed, authorization_issuer_signer=signer
        )


def test_expired_authorization_before_risk_deadline_rejected(issued):
    artifact, inputs, *_ = issued
    gov = inputs["governance_inputs"]
    # Risk remains valid until +30; authorization expires at +20.
    now = inputs["source_inputs"].expected_verified_at + timedelta(seconds=21)
    with pytest.raises(ValueError, match="NABA_VALIDITY_OUTSIDE_CURRENT_RISK"):
        module.verify_native_bind_authorization(
            artifact,
            **{
                **inputs,
                "governance_inputs": replace(gov, verification_now=now),
            },
        )


def test_absent_issuance_boundary_in_contract_fails_closed(issued):
    _, inputs, *_ = issued
    contract = deepcopy(inputs["governance_inputs"].action_contract)
    del contract.irreversibility["boundary"]
    with pytest.raises(ValueError, match="LABA_RUNTIME_AUTHORITY_NOT_COMMIT"):
        _setup(
            inputs["governance_inputs"].expected_source,
            contract,
            inputs["source_inputs"].expected_verified_at,
        )


@pytest.mark.parametrize(
    "rules",
    [
        {"minimum_approvals": 2},
        {"minimum_approvals": -1},
        {"minimum_approvals": True},
        {"minimum_approvals": "1"},
        {"required": "false"},
        {"required": 1},
        {"required": True, "approver_role": "security-officer"},
    ],
)
def test_unimplemented_or_ambiguous_approval_rules_rejected(rules):
    with pytest.raises(ValueError, match="NABA_UNSUPPORTED_HUMAN_RULES"):
        module._supported_approval_rules(rules)


def test_quorum_contract_cannot_reach_authorization(issued):
    _, inputs, *_ = issued
    contract = replace(
        inputs["governance_inputs"].action_contract,
        human_approval_rules={"required": True, "minimum_approvals": 2},
    )
    # A no-approval source refuses linkage before issuance; a REQUIRED source
    # reaches the v2 rule guard, which refuses a single receipt for quorum.
    expected = (
        "NABA_UNSUPPORTED_HUMAN_RULES"
        if inputs["governance_inputs"].action_contract.human_approval_rules["required"]
        else "PLADHAL_HUMAN_APPROVAL_NOT_REQUIRED"
    )
    with pytest.raises(ValueError, match=expected):
        _setup(
            inputs["governance_inputs"].expected_source,
            contract,
            inputs["source_inputs"].expected_verified_at,
        )


@pytest.mark.parametrize(
    "change,reason",
    [
        ("unknown_key", "LABA_SIGNATURE_INVALID"),
        ("same_id_wrong_signature", "LABA_SIGNATURE_INVALID"),
        ("public_key_only", "LABA_SIGNATURE_INVALID"),
        ("identity_only", "LABA_SIGNER_IDENTITY_UNAPPROVED"),
        ("role_only", "LABA_SIGNER_ROLE_UNAPPROVED"),
        ("verifier_policy_only", "LABA_VERIFIER_POLICY_MISMATCH"),
        ("missing_key", "LABA_SIGNATURE_INVALID"),
    ],
)
def test_issuer_trust_partial_substitution_rejected(issued, change, reason):
    """Actual v2 verifier; original source, governance and approval stay fixed."""
    artifact, inputs, signer, *_ = issued
    trust = inputs["trust_inputs"]
    verifier = trust.authorization_issuer_signature_verifier
    policy = trust.authorization_issuer_verifier_policy
    replacement = replace(signer, private_key=Ed25519PrivateKey.generate())
    assert replacement.private_key.public_key().public_bytes_raw() != (
        signer.private_key.public_key().public_bytes_raw()
    )
    raw = artifact.model_dump(mode="json")
    assert module.verify_native_bind_authorization(raw, **inputs) == artifact

    if change == "unknown_key":
        replacement = replace(replacement, key_id="unregistered-fixture-key")
        raw["authorization_issuer_signer"]["key_id"] = replacement.key_id
        raw = _resign(raw, replacement)
    elif change == "same_id_wrong_signature":
        raw = _resign(raw, replacement)
    elif change == "public_key_only":
        verifier = replace(verifier, trusted_public_keys={
            signer.key_id: replacement.private_key.public_key().public_bytes_raw(),
        })
    elif change == "identity_only":
        verifier = replace(verifier, trusted_identities={
            signer.key_id: "service:unapproved-fixture-issuer",
        })
    elif change == "role_only":
        verifier = replace(verifier, trusted_roles={
            signer.key_id: "unapproved-fixture-role",
        })
    elif change == "verifier_policy_only":
        policy = replace(policy, approved_verifiers=[
            replace(policy.approved_verifiers[0], verifier_policy_hash="0" * 64),
        ])
    else:
        assert change == "missing_key"
        verifier = replace(verifier, trusted_public_keys={})

    modified = replace(
        trust,
        authorization_issuer_signature_verifier=verifier,
        authorization_issuer_verifier_policy=policy,
    )
    with pytest.raises(ValueError, match=reason):
        module.verify_native_bind_authorization(
            raw, **{**inputs, "trust_inputs": modified},
        )
    assert module.verify_native_bind_authorization(artifact, **inputs) == artifact


def test_issuer_trust_coordinated_replacement_characterization(issued):
    """Document the API trust-input assumption, not an authorization bypass.

    The caller supplying deployment trust can replace the issuer key and its
    matching approved verifier hash. A genuine upstream GO remains required.
    No consumption, credential resolution, dispatch or external effect occurs.
    """
    original, inputs, signer, risk, decision, start, end = issued
    trust = inputs["trust_inputs"]
    verifier = trust.authorization_issuer_signature_verifier
    policy = trust.authorization_issuer_verifier_policy
    replacement = replace(signer, private_key=Ed25519PrivateKey.generate())
    public_key = replacement.private_key.public_key().public_bytes_raw()
    assert public_key != verifier.trusted_public_keys[signer.key_id]
    substituted = replace(verifier, trusted_public_keys={signer.key_id: public_key})
    assert substituted.policy_hash() != verifier.policy_hash()
    coordinated = replace(
        trust,
        authorization_issuer_signature_verifier=substituted,
        authorization_issuer_verifier_policy=replace(
            policy, approved_verifiers=[
                replace(policy.approved_verifiers[0],
                        verifier_policy_hash=substituted.policy_hash()),
            ],
        ),
    )
    replaced_inputs = {**inputs, "trust_inputs": coordinated}
    # Positive control and unchanged independent upstream anchors.
    assert module.verify_native_bind_authorization(original, **inputs) == original
    for field in ("source_inputs", "governance_inputs"):
        assert replaced_inputs[field] is inputs[field]
    assert coordinated.authorizer_signature_verifier is trust.authorizer_signature_verifier
    assert coordinated.authorization_issuer_signer_policy is trust.authorization_issuer_signer_policy

    alternative = module.issue_native_bind_authorization(
        risk, decision, start, end, **replaced_inputs,
        authorization_issuer_signer=replacement,
    )
    assert alternative.authorization_id != original.authorization_id
    assert alternative.authorization_issuer_signer == original.authorization_issuer_signer
    assert alternative.execution_intent == original.execution_intent
    assert module.verify_native_bind_authorization(alternative, **replaced_inputs) == alternative
    assert alternative.authorization_consumption_state == "NOT_CONSUMED"
    assert alternative.external_effect_occurred is False
    # The original deployment trust rejects the replacement, and vice versa.
    with pytest.raises(ValueError, match="LABA_SIGNATURE_INVALID"):
        module.verify_native_bind_authorization(alternative, **inputs)
    with pytest.raises(ValueError, match="LABA_SIGNATURE_INVALID"):
        module.verify_native_bind_authorization(original, **replaced_inputs)
    # This acceptance under coordinated replacement is the current trust model,
    # not a security pass. ETR-02 must introduce independently anchored inputs.


def test_independent_issuer_pin_accepts_original_and_rejects_coordinated_change(issued):
    original, inputs, signer, risk, decision, start, end = issued
    trust = inputs["trust_inputs"]
    # Synthetic operator provisioning occurs before the attempted replacement.
    pin = issuer_trust_digest(trust)
    pinned = require_pinned_issuer_trust(trust, expected_digest=pin)
    assert module.verify_native_bind_authorization(
        original, **{**inputs, "trust_inputs": pinned},
    ) == original
    verifier = trust.authorization_issuer_signature_verifier
    replacement = replace(signer, private_key=Ed25519PrivateKey.generate())
    substituted = replace(verifier, trusted_public_keys={
        signer.key_id: replacement.private_key.public_key().public_bytes_raw(),
    })
    policy = trust.authorization_issuer_verifier_policy
    coordinated = replace(
        trust,
        authorization_issuer_signature_verifier=substituted,
        authorization_issuer_verifier_policy=replace(
            policy, approved_verifiers=[
                replace(policy.approved_verifiers[0],
                        verifier_policy_hash=substituted.policy_hash()),
            ],
        ),
    )
    assert issuer_trust_digest(coordinated) != pin
    alternative = module.issue_native_bind_authorization(
        risk, decision, start, end, **{**inputs, "trust_inputs": coordinated},
        authorization_issuer_signer=replacement,
    )
    with pytest.raises(ValueError, match="ETR_ISSUER_PIN_MISMATCH"):
        require_pinned_issuer_trust(coordinated, expected_digest=pin)
    with pytest.raises(ValueError, match="LABA_SIGNATURE_INVALID"):
        module.verify_native_bind_authorization(
            alternative, **{**inputs, "trust_inputs": pinned},
        )
    assert alternative.authorization_consumption_state == "NOT_CONSUMED"


@pytest.mark.parametrize("pin", [None, "", "x" * 64, "A" * 64])
def test_independent_issuer_pin_missing_or_invalid(issued, pin):
    _, inputs, *_ = issued
    with pytest.raises(ValueError, match="ETR_ISSUER_PIN_REQUIRED"):
        require_pinned_issuer_trust(inputs["trust_inputs"], expected_digest=pin)


def test_pinned_issuer_snapshot_is_detached(issued):
    original, inputs, signer, *_ = issued
    trust = inputs["trust_inputs"]
    source = deepcopy(trust.authorization_issuer_signature_verifier)
    mutable = replace(trust, authorization_issuer_signature_verifier=source)
    pin = issuer_trust_digest(trust)
    pinned = require_pinned_issuer_trust(mutable, expected_digest=pin)
    source.trusted_public_keys.clear()
    assert issuer_trust_digest(pinned) == pin
    assert pinned.authorization_issuer_signature_verifier.trusted_public_keys
    assert module.verify_native_bind_authorization(
        original, **{**inputs, "trust_inputs": pinned},
    ) == original
    assert signer.key_id in pinned.authorization_issuer_signature_verifier.trusted_public_keys


@pytest.mark.parametrize("field", [
    "authorization_issuer_signer_policy",
    "authorization_issuer_verifier_policy",
])
def test_issuer_pin_refuses_nonconcrete_policy(issued, field):
    _, inputs, *_ = issued
    trust = inputs["trust_inputs"]
    pin = issuer_trust_digest(trust)
    original_policy = getattr(trust, field)

    class UnexpectedPolicy(type(original_policy)):
        def __deepcopy__(self, memo):
            pytest.fail("unapproved policy must not reach deepcopy")

    unexpected = UnexpectedPolicy(**vars(original_policy))
    changed = replace(trust, **{field: unexpected})
    with pytest.raises(ValueError, match="ETR_ISSUER_TRUST_INVALID"):
        require_pinned_issuer_trust(changed, expected_digest=pin)


def test_issuer_pin_recheck_rejects_snapshot_mutation(issued):
    _, inputs, signer, *_ = issued
    trust = inputs["trust_inputs"]
    pin = issuer_trust_digest(trust)
    snapshot = require_pinned_issuer_trust(trust, expected_digest=pin)
    fresh = recheck_pinned_issuer_trust(snapshot, expected_digest=pin)
    snapshot.authorization_issuer_signature_verifier.trusted_public_keys[
        signer.key_id
    ] = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    with pytest.raises(ValueError, match="ETR_ISSUER_PIN_MISMATCH"):
        recheck_pinned_issuer_trust(snapshot, expected_digest=pin)
    assert issuer_trust_digest(fresh) == pin


def _isolated_signing_worker(provision, requests):
    """Disposable process; only the worker generates and holds its private key."""
    try:
        key = Ed25519PrivateKey.generate()
        provision.send_bytes(key.public_key().public_bytes_raw())
        approved = provision.recv_bytes(32)
        service = OneShotNativeSigningService(key, approved)
        provision.close()
        payload = requests.recv_bytes(MAX_SIGNING_PAYLOAD)
        requests.send_bytes(service.sign(payload))
    finally:
        provision.close()
        requests.close()


def test_native_issuance_with_isolated_signing_process(issued):
    _, inputs, original_signer, risk, decision, start, end = issued
    ctx = multiprocessing.get_context("spawn")
    provision, worker_provision = ctx.Pipe()
    requests, worker_requests = ctx.Pipe()
    process = ctx.Process(
        target=_isolated_signing_worker, args=(worker_provision, worker_requests),
    )
    process.start()
    worker_provision.close()
    worker_requests.close()
    try:
        assert provision.poll(30), "signing worker did not start"
        public_key = provision.recv_bytes(32)
        trust = inputs["trust_inputs"]
        verifier = replace(
            trust.authorization_issuer_signature_verifier,
            trusted_public_keys={original_signer.key_id: public_key},
        )
        policy = trust.authorization_issuer_verifier_policy
        trust = replace(
            trust,
            authorization_issuer_signature_verifier=verifier,
            authorization_issuer_verifier_policy=replace(
                policy, approved_verifiers=[
                    replace(policy.approved_verifiers[0],
                            verifier_policy_hash=verifier.policy_hash()),
                ],
            ),
        )
        # Trusted fixture provisions the key and the exact approved payload
        # before the signing client makes a request. Not a real external root.
        pin = issuer_trust_digest(trust)
        pinned = require_pinned_issuer_trust(trust, expected_digest=pin)

        def request(payload):
            requests.send_bytes(payload)
            if not requests.poll(30):
                raise TimeoutError("isolated signer unavailable")
            return requests.recv_bytes(64)

        signer = RemoteNativeIssuerSigner(
            original_signer.key_id, original_signer.identity,
            original_signer.role, public_key, request,
        )
        gov = inputs["governance_inputs"]
        binding = module._approved_issuer_binding(signer, pinned, gov.verification_now)
        descriptor = module.SignatureSignerDescriptor(
            key_id=signer.key_id, algorithm=signer.algorithm,
            identity=signer.identity, role=signer.role,
        )
        raw = module._unsigned(
            risk, decision, start, end,
            source_inputs=inputs["source_inputs"], governance_inputs=gov,
            trust_inputs=pinned, issuer_signer=descriptor, issuer_binding=binding,
        )
        payload = module.native_bind_authorization_signature_payload(raw).encode()
        provision.send_bytes(sha256(payload).digest())
        provision.close()
        artifact = module.issue_native_bind_authorization(
            risk, decision, start, end, **{**inputs, "trust_inputs": pinned},
            authorization_issuer_signer=signer,
        )
        assert module.verify_native_bind_authorization(
            artifact, **{**inputs, "trust_inputs": pinned},
        ) == artifact
        assert artifact.authorization_consumption_state == "NOT_CONSUMED"
        assert artifact.external_effect_occurred is False
        process.join(10)
        assert process.exitcode == 0
        with pytest.raises(ValueError, match="ETR_REMOTE_SIGNATURE_REJECTED"):
            signer.sign(payload)
    finally:
        provision.close()
        requests.close()
        if process.is_alive():
            process.terminate()
        process.join(10)
        if process.is_alive():
            process.kill()
            process.join(10)
        process.close()


def test_one_shot_signing_service_rejects_unapproved_payload_and_replay():
    key = Ed25519PrivateKey.generate()
    payload = b"synthetic approved exact bytes"
    service = OneShotNativeSigningService(key, sha256(payload).digest())
    with pytest.raises(ValueError, match="ETR_SIGNING_PAYLOAD_UNAPPROVED"):
        service.sign(payload + b"changed")
    with pytest.raises(ValueError, match="ETR_SIGNING_PAYLOAD_INVALID"):
        service.sign(b"x" * (MAX_SIGNING_PAYLOAD + 1))
    key.public_key().verify(service.sign(payload), payload)
    with pytest.raises(ValueError, match="ETR_SIGNING_ALREADY_USED"):
        service.sign(payload)


@pytest.mark.parametrize("failure", ["wrong_key", "malformed", "unavailable"])
def test_remote_native_signer_fails_closed(failure):
    key = Ed25519PrivateKey.generate()

    def request(payload):
        if failure == "unavailable":
            raise TimeoutError("fixture unavailable")
        if failure == "malformed":
            return b"invalid"
        return Ed25519PrivateKey.generate().sign(payload)

    signer = RemoteNativeIssuerSigner(
        "fixture", "fixture", "fixture", key.public_key().public_bytes_raw(), request,
    )
    with pytest.raises(ValueError, match="ETR_REMOTE_SIGNATURE_REJECTED"):
        signer.sign(b"synthetic payload")


def _pinned_keycloak_profile(pin):
    from veritas_os.policy.keycloak_role_grant_binding import (
        KeycloakLabDeployment, KeycloakRoleGrantTarget,
    )
    return KeycloakLabDeployment(
        target=KeycloakRoleGrantTarget(
            origin="https://keycloak.invalid",
            realm_name="veritas-rehearsal-pin",
            realm_id="00000000-0000-4000-8000-000000000001",
            user_id="00000000-0000-4000-8000-000000000002",
            client_id="00000000-0000-4000-8000-000000000003",
            role_id="00000000-0000-4000-8000-000000000004",
            role_name="fixture-role",
        ),
        tls_port=18443, ca_pem="fixture-not-used-for-TLS",
        writer_user="00000000-0000-4000-8000-000000000005",
        writer_client="writer", audit_reader_client="audit",
        mapping_reader_client="mapping", writer_reference_id="fixture-ref",
        writer_scope="keycloak:role-grant", require_proposal_association=True,
        require_issuance_claim=True, issuer_trust_pin=pin,
    )


def test_keycloak_pin_is_part_of_signed_deployment_identity(issued):
    _, inputs, *_ = issued
    pin = issuer_trust_digest(inputs["trust_inputs"])
    deployment = _pinned_keycloak_profile(pin)
    legacy = replace(deployment, issuer_trust_pin=None)
    assert legacy.digest() != deployment.digest()
    assert replace(deployment, issuer_trust_pin="0" * 64).digest() != deployment.digest()
    with pytest.raises(ValueError, match="KGR_LAB_DEPLOYMENT_INVALID"):
        replace(deployment, require_issuance_claim=False)
    with pytest.raises(ValueError, match="KGR_LAB_DEPLOYMENT_INVALID"):
        replace(deployment, issuer_trust_pin="")


@pytest.mark.asyncio
async def test_keycloak_pinned_issuance_rejects_mismatch_before_association(issued, monkeypatch):
    from veritas_os.policy import keycloak_issuance_claim as claims

    _, inputs, signer, risk, decision, start, end = issued
    deployment = _pinned_keycloak_profile("0" * 64)

    async def forbidden(**kwargs):
        pytest.fail("pin mismatch must stop before association or claim")

    monkeypatch.setattr(claims, "require_keycloak_proposal_association", forbidden)
    with pytest.raises(ValueError, match="ETR_ISSUER_PIN_MISMATCH"):
        await claims.issue_associated_keycloak_authorization(
            risk, decision, start, end, event_id="fixture-event",
            attempt_id="00000000-0000-4000-8000-000000000006",
            deployment=deployment, **inputs,
            authorization_issuer_signer=signer,
        )


@pytest.mark.asyncio
async def test_keycloak_pinned_reservation_rejects_mismatch_before_verification(issued, monkeypatch):
    from veritas_os.policy import keycloak_dispatch_reservation as reservation

    artifact, inputs, *_ = issued
    deployment = _pinned_keycloak_profile("0" * 64)

    def forbidden(**kwargs):
        pytest.fail("pin mismatch must stop before authorization verification")

    monkeypatch.setattr(reservation, "_verify_keycloak_dispatch", forbidden)
    with pytest.raises(ValueError, match="ETR_ISSUER_PIN_MISMATCH"):
        await reservation.reserve_keycloak_dispatch(
            target=deployment.target, event_id="fixture-event",
            attempt_id="00000000-0000-4000-8000-000000000006",
            deployment_policy_digest=deployment.digest(), authorization=artifact,
            consumption=None, deployment=deployment, **inputs,
        )
