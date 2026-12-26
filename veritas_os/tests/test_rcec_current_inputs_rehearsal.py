"""Synthetic cross-component native rehearsal; no live trust or effect."""
from dataclasses import asdict, replace
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.validation import issuer_checkpoint_custody as custody
from scripts.validation.issuer_checkpoint_head import CheckpointHead, sign_checkpoint_head
from scripts.validation.rcec_current_issuer import RCECCurrentIssuerPins
from scripts.validation.rcec_current_inputs_rehearsal import (
    RCECAuthorityInput, RCECApprovalInput, RCECIssuerInput,
    RCECCombinedHold, RCECCurrentInputsError, _OneUseCurrentChecker,
    rehearse_current_inputs,
)
from veritas_os.policy.native_issuer_trust_anchor import issuer_key_fingerprints, issuer_trust_digest
from veritas_os.policy.native_issuer_trust_epoch import IssuerTrustEpoch
from veritas_os.policy.native_issuer_trust_epoch_store import (
    IssuerHistoryAnchor, IssuerHistoryCheckpoint, issuer_history_digest,
)
from veritas_os.policy.rcec_current_authority_status import (
    RCECCurrentAuthorityPin, RCECCurrentAuthorityQuery,
)
from veritas_os.security.hash import sha256_hex
from veritas_os.tests.test_rcec_current_approval_withdrawal import (
    bundle, canonical, sign, no_write, consumable, issued, api_risk_source,
)

pytestmark = pytest.mark.slow
AUTHORITY_DOMAIN = b"veritas.rcec-current-authority-revocation/v1\x00"


def combined(consumable):
    artifact, opts, _, _ = bundle(consumable)
    trust = opts["trust_inputs"]
    now = opts["acquired"].wall_time
    op = opts["operation_pin"]
    rotation = Ed25519PrivateKey.generate()
    publisher = Ed25519PrivateKey.generate()
    rotation_pub = rotation.public_key().public_bytes_raw()
    custody_pub = publisher.public_key().public_bytes_raw()
    epoch = IssuerTrustEpoch("combined-fixture-root", 1, issuer_trust_digest(trust),
                             sha256_hex(rotation_pub),
                             issuer_key_fingerprints=issuer_key_fingerprints(trust))
    anchor = IssuerHistoryAnchor(epoch, rotation_pub)
    rows = [[1, None, epoch.trust_digest, "GENESIS", None, list(epoch.issuer_key_fingerprints)]]
    scope = dict(expected_anchor=anchor, deployment_id=op.deployment_id, custody_public_key=custody_pub)
    checkpoint = custody.issue_checkpoint(epoch, rows, signer=publisher.sign, **scope)
    seconds = int(now.timestamp())
    head = sign_checkpoint_head(
        CheckpointHead(1, None, sha256_hex(checkpoint), seconds-2, seconds+10),
        signer=publisher.sign, **scope,
    )
    key_id = artifact.authorization_issuer_signer.key_id
    native_key = trust.authorization_issuer_signature_verifier.trusted_public_keys[key_id]
    issuer = RCECIssuerInput(RCECCurrentIssuerPins(
        op.deployment_id, epoch, epoch, anchor,
        IssuerHistoryCheckpoint(epoch.root_id, epoch.epoch, issuer_history_digest(anchor, rows)),
        custody_pub, 1, sha256_hex(head), sha256_hex(checkpoint), key_id, sha256_hex(native_key), 30,
    ), epoch, canonical(rows), head, checkpoint)

    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes_raw()
    raw_artifact = canonical(artifact.signed_authority_evidence_artifact)
    material = b"synthetic current authority status material"
    native_policy = opts["current_governance_inputs"].authority_revocation_policy
    query = RCECCurrentAuthorityQuery(
        deployment_id=op.deployment_id, authorization_id=artifact.authorization_id,
        authorization_sha256=artifact.authorization_hash,
        execution_intent_id=artifact.execution_intent_id, execution_intent_hash=artifact.execution_intent_hash,
        bind_context_hash=artifact.bind_context_hash, idempotency_key=artifact.idempotency_key,
        route_id=op.route_id, profile_id=op.profile_id, policy_epoch=op.policy_epoch,
        subject_id=artifact.signed_authority_evidence_artifact["claims"]["authority_evidence_id"],
        authority_artifact_sha256=sha256_hex(raw_artifact),
        request_id="combined-authority-request", challenge="c"*64,
        source_identity=native_policy.allowed_source_identities[0], source_version="fixture-v1",
        source_policy_sha256="d"*64, source_epoch=1, source_key_sha256=sha256_hex(pub),
        source_material_sha256=sha256_hex(material), as_of=now.isoformat(),
    )
    payload = {"format_version": "veritas.rcec-current-authority-revocation/v1",
               "phase": "CURRENT_PRE_EFFECT", "key_purpose": "CURRENT_AUTHORITY_REVOCATION",
               "query": asdict(query),
               "status": {"state": "NOT_REVOKED", "reason": "synthetic fixture",
                          "observed_at": now.isoformat(),
                          "valid_from": (now-timedelta(seconds=1)).isoformat(),
                          "valid_until": (now+timedelta(seconds=2)).isoformat()}}
    authority = RCECAuthorityInput(RCECCurrentAuthorityPin(query, pub, 30),
                                  sign(payload, key, AUTHORITY_DOMAIN), material, raw_artifact)
    approval = RCECApprovalInput(*(opts.pop(k) for k in (
        "source_pin", "raw_status", "source_material", "signed_receipt_bytes",
    )))
    return artifact, dict(opts, issuer=issuer, authority=authority, approval=approval), key, payload


def test_combined_native_rehearsal_always_holds(consumable, no_write):
    artifact, opts, _, _ = combined(consumable)
    before = artifact.model_dump_json()
    calls = []

    class ForbiddenCurrentFallback:
        def check(self, *args, **kwargs):
            calls.append("fallback")
            raise AssertionError("current fallback forbidden")

    opts["current_governance_inputs"] = replace(
        opts["current_governance_inputs"], authority_revocation_checker=ForbiddenCurrentFallback(),
    )
    with pytest.raises(RCECCombinedHold) as caught:
        rehearse_current_inputs(artifact, **opts)
    observation = caught.value.observation
    assert observation.disposition == "HOLD"
    assert observation.authorization_hash == artifact.authorization_hash
    assert observation.issuer_head_sha256 == opts["issuer"].pins.head_sha256
    assert observation.authority_response_sha256 == sha256_hex(opts["authority"].raw_status)
    assert observation.approval_requirement == artifact.human_approval_requirement_status
    raw = opts["approval"].raw_status
    assert observation.approval_response_sha256 == (sha256_hex(raw) if raw else None)
    assert not calls
    assert before == artifact.model_dump_json()


@pytest.mark.parametrize("mode", ["wrong_operation", "wrong_subject", "wrong_signer_id", "wrong_epoch",
                                  "wrong_head", "invalid_signature", "revoked", "unknown",
                                  "future", "missing_approval", "bad_material", "expired", "clock_budget"])
def test_refuses_mixed_or_invalid_inputs(consumable, no_write, mode):
    artifact, opts, key, payload = combined(consumable)
    issuer, authority = opts["issuer"], opts["authority"]
    if mode == "wrong_operation":
        opts["operation_pin"] = replace(opts["operation_pin"], route_id="other")
    elif mode == "wrong_subject":
        opts["authority"] = replace(authority, pin=replace(authority.pin, query=replace(
            authority.pin.query, subject_id="other")))
    elif mode == "wrong_signer_id":
        opts["issuer"] = replace(issuer, pins=replace(issuer.pins, issuer_signing_key_id="other"))
    elif mode == "wrong_epoch":
        opts["issuer"] = replace(issuer, observed_epoch=replace(issuer.observed_epoch, revoked=True))
    elif mode == "wrong_head":
        opts["issuer"] = replace(issuer, head_record=b"other")
    elif mode == "invalid_signature":
        opts["authority"] = replace(authority, raw_status=sign(payload, Ed25519PrivateKey.generate(), AUTHORITY_DOMAIN))
    elif mode in ("revoked", "unknown", "future", "expired"):
        now = opts["acquired"].wall_time
        if mode in ("revoked", "unknown"):
            payload["status"]["state"] = mode.upper()
        elif mode == "future":
            payload["status"]["observed_at"] = (now+timedelta(microseconds=1)).isoformat()
        else:
            payload["status"]["valid_until"] = now.isoformat()
        opts["authority"] = replace(authority, raw_status=sign(payload, key, AUTHORITY_DOMAIN))
    elif mode == "missing_approval":
        approval = opts["approval"]
        opts["approval"] = replace(approval, raw_status=None if approval.raw_status else b"unexpected")
    elif mode == "bad_material":
        opts["authority"] = replace(authority, source_material=b"other")
    else:
        opts["operation_budget_us"] = 1
    with pytest.raises(RCECCurrentInputsError) as caught:
        rehearse_current_inputs(artifact, **opts)
    assert not isinstance(caught.value, RCECCombinedHold)


def test_current_adapter_rejects_wrong_subject_time_and_second_use():
    from datetime import datetime, timezone
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    marker = object()
    checker = _OneUseCurrentChecker("subject", now, marker)
    assert checker.check("subject", now=now) is marker
    with pytest.raises(RCECCurrentInputsError):
        checker.check("subject", now=now)
    for subject, time in (("other", now), ("subject", now+timedelta(seconds=1))):
        checker = _OneUseCurrentChecker("subject", now, marker)
        with pytest.raises(RCECCurrentInputsError):
            checker.check(subject, now=time)
        assert checker.matched is False
        with pytest.raises(RCECCurrentInputsError):
            checker.check("subject", now=now)
