"""Synthetic current issuer/head comparison, no runtime authority."""
from dataclasses import replace
from datetime import datetime, timezone
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.validation import issuer_checkpoint_custody as custody
from scripts.validation.issuer_checkpoint_head import CheckpointHead, sign_checkpoint_head
from scripts.validation.rcec_current_issuer import (
    RCECCurrentIssuerError, RCECCurrentIssuerHold, RCECCurrentIssuerPins,
    rehearse_current_issuer_comparison,
)
from veritas_os.policy.native_issuer_trust_anchor import issuer_key_fingerprints, issuer_trust_digest
from veritas_os.policy.native_issuer_trust_epoch import IssuerTrustEpoch, IssuerTrustTransition, transition_payload
from veritas_os.policy.native_issuer_trust_epoch_store import IssuerHistoryAnchor, IssuerHistoryCheckpoint, issuer_history_digest
from veritas_os.security.hash import canonical_json_dumps, sha256_hex
from veritas_os.tests.test_live_adapter_bind_authorization import _bind_signature_setup


def _raw(value):
    return canonical_json_dumps(value).encode("utf-8")


def _time(seconds):
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def _trust():
    _, trust, _ = _bind_signature_setup()
    verifier = replace(trust.authorization_issuer_signature_verifier, authorization_artifact_version="v2")
    policy = replace(trust.authorization_issuer_verifier_policy, approved_verifiers=[
        replace(trust.authorization_issuer_verifier_policy.approved_verifiers[0],
                verifier_policy_hash=verifier.policy_hash()),
    ])
    return replace(trust, authorization_issuer_signature_verifier=verifier,
                   authorization_issuer_verifier_policy=policy)


def _bundle(rotated=False):
    rotation = Ed25519PrivateKey.generate()
    publisher = Ed25519PrivateKey.generate()
    trust = _trust()
    genesis = IssuerTrustEpoch("fixture-root", 1, issuer_trust_digest(trust),
                               sha256_hex(rotation.public_key().public_bytes_raw()),
                               issuer_key_fingerprints=issuer_key_fingerprints(trust))
    anchor = IssuerHistoryAnchor(genesis, rotation.public_key().public_bytes_raw())
    rows = [[1, None, genesis.trust_digest, "GENESIS", None, list(genesis.issuer_key_fingerprints)]]
    current = genesis
    if rotated:
        trust = _trust()
        current = replace(genesis, epoch=2, trust_digest=issuer_trust_digest(trust),
                          issuer_key_fingerprints=issuer_key_fingerprints(trust))
        transition = IssuerTrustTransition(genesis, current, "ROTATE")
        rows.append([2, genesis.trust_digest, current.trust_digest, "ROTATE",
                     rotation.sign(transition_payload(transition)).hex(), list(current.issuer_key_fingerprints)])
    scope = dict(expected_anchor=anchor, deployment_id="fixture-deployment",
                 custody_public_key=publisher.public_key().public_bytes_raw())
    checkpoint = custody.issue_checkpoint(current, rows, signer=publisher.sign, **scope)
    head = sign_checkpoint_head(CheckpointHead(1, None, sha256_hex(checkpoint), 100, 120),
                                signer=publisher.sign, **scope)
    key_id, key = next(iter(trust.authorization_issuer_signature_verifier.trusted_public_keys.items()))
    pins = RCECCurrentIssuerPins(
        scope["deployment_id"], current, current, anchor,
        IssuerHistoryCheckpoint(current.root_id, current.epoch, issuer_history_digest(anchor, rows)),
        scope["custody_public_key"], 1, sha256_hex(head), sha256_hex(checkpoint),
        key_id, sha256_hex(key), 20,
    )
    return dict(observed_epoch=current, history_bytes=_raw(rows), head_record=head,
                checkpoint_record=checkpoint, trust=trust, acquired_at=_time(105),
                current_lower=_time(104), current_upper=_time(106), pins=pins), publisher


@pytest.mark.parametrize("rotated", [False, True])
def test_active_keyed_history_and_exact_head_always_hold(rotated):
    args, _ = _bundle(rotated)
    with pytest.raises(RCECCurrentIssuerHold, match="^RCEC_CURRENT_ISSUER_MATCH_HOLD$") as caught:
        rehearse_current_issuer_comparison(**args)
    observation = caught.value.observation
    assert observation.epoch == args["observed_epoch"].epoch
    assert observation.history_digest == args["pins"].checkpoint.history_digest
    assert observation.disposition == "CURRENT_ISSUER_COMPARISON_MATCH_ONLY"
    assert not hasattr(observation, "trust")


@pytest.mark.parametrize("mode", ["missing", "wrong_root", "revoked", "empty_keys", "old_epoch",
                                  "changed_digest", "changed_keys", "new_epoch"])
def test_observed_epoch_required(mode):
    args, _ = _bundle(True)
    observed = args["observed_epoch"]
    changes = {
        "wrong_root": {"root_id": "other"}, "revoked": {"revoked": True},
        "empty_keys": {"issuer_key_fingerprints": ()}, "old_epoch": {"epoch": 1},
        "changed_digest": {"trust_digest": "f"*64}, "changed_keys": {"issuer_key_fingerprints": ("f"*64,)},
        "new_epoch": {"epoch": 3},
    }
    args["observed_epoch"] = None if mode == "missing" else replace(observed, **changes[mode])
    with pytest.raises(RCECCurrentIssuerError, match="^RCEC_CURRENT_ISSUER_PIN_OR_EPOCH_INVALID$"):
        rehearse_current_issuer_comparison(**args)


@pytest.mark.parametrize("field,value", [
    ("issuance_epoch", None), ("expected_current_epoch", None), ("anchor", None), ("checkpoint", None),
    ("head_sequence", True), ("head_sequence", 0), ("issuer_signing_key_id", ""),
    ("issuer_signing_key_sha256", "bad"), ("max_head_age_seconds", True),
    ("max_head_age_seconds", 0), ("max_head_age_seconds", 301), ("custody_public_key", b""),
])
def test_independent_pins_mandatory(field, value):
    args, _ = _bundle()
    args["pins"] = replace(args["pins"], **{field: value})
    with pytest.raises(RCECCurrentIssuerError, match="^RCEC_CURRENT_ISSUER_PIN_OR_EPOCH_INVALID$"):
        rehearse_current_issuer_comparison(**args)


def test_valid_rotation_since_issuance_refused_even_with_current_signed_history():
    args, _ = _bundle(True)
    args["pins"] = replace(args["pins"], issuance_epoch=args["pins"].anchor.genesis)
    with pytest.raises(RCECCurrentIssuerError, match="^RCEC_CURRENT_ISSUER_PIN_OR_EPOCH_INVALID$"):
        rehearse_current_issuer_comparison(**args)


@pytest.mark.parametrize("mode", ["missing", "different_trust", "empty_verifier_keys", "wrong_key_id", "wrong_fingerprint"])
def test_current_trust_and_specific_signing_key_required(mode):
    args, _ = _bundle()
    if mode == "missing":
        args["trust"] = None
    elif mode == "different_trust":
        args["trust"] = _trust()
    elif mode == "empty_verifier_keys":
        args["trust"].authorization_issuer_signature_verifier.trusted_public_keys.clear()
    elif mode == "wrong_key_id":
        args["pins"] = replace(args["pins"], issuer_signing_key_id="other")
    else:
        args["pins"] = replace(args["pins"], issuer_signing_key_sha256="f"*64)
    with pytest.raises(RCECCurrentIssuerError, match="^RCEC_CURRENT_ISSUER_TRUST_INVALID$"):
        rehearse_current_issuer_comparison(**args)


@pytest.mark.parametrize("mode", ["missing_head", "missing_checkpoint", "head_pin", "checkpoint_pin",
                                  "sequence", "checkpoint_history", "wrong_deployment", "wrong_custodian",
                                  "invalid_head_signature", "invalid_checkpoint_signature", "signed_replacement"])
def test_exact_authenticated_head_and_checkpoint_required(mode):
    args, publisher = _bundle()
    p = args["pins"]
    if mode == "missing_head":
        args["head_record"] = None
    elif mode == "missing_checkpoint":
        args["checkpoint_record"] = None
    elif mode == "head_pin":
        args["pins"] = replace(p, head_sha256="f"*64)
    elif mode == "checkpoint_pin":
        args["pins"] = replace(p, checkpoint_sha256="f"*64)
    elif mode == "sequence":
        args["pins"] = replace(p, head_sequence=2)
    elif mode == "checkpoint_history":
        args["pins"] = replace(p, checkpoint=replace(p.checkpoint, history_digest="f"*64))
    elif mode == "wrong_deployment":
        args["pins"] = replace(p, deployment_id="other")
    elif mode == "wrong_custodian":
        args["pins"] = replace(p, custody_public_key=Ed25519PrivateKey.generate().public_key().public_bytes_raw())
    elif mode == "signed_replacement":
        args["head_record"] = sign_checkpoint_head(
            CheckpointHead(1, None, p.checkpoint_sha256, 101, 120),
            expected_anchor=p.anchor, deployment_id=p.deployment_id,
            custody_public_key=p.custody_public_key, signer=publisher.sign,
        )
    else:
        role = "head" if mode == "invalid_head_signature" else "checkpoint"
        record = json.loads(args[role + "_record"])
        record["signature"] = "0"*128
        args[role + "_record"] = _raw(record)
        args["pins"] = replace(p, **{role + "_sha256": sha256_hex(args[role + "_record"])})
    with pytest.raises(RCECCurrentIssuerError, match="^RCEC_CURRENT_ISSUER_HISTORY_INVALID$"):
        rehearse_current_issuer_comparison(**args)


@pytest.mark.parametrize("mode", ["missing", "truncated", "bad_signature", "bad_genesis", "empty_keys",
                                  "reordered", "noncanonical", "boolean_epoch", "extra_column", "oversize"])
def test_original_history_required(mode):
    args, _ = _bundle(True)
    rows = json.loads(args["history_bytes"])
    if mode == "missing":
        args["history_bytes"] = None
    elif mode == "noncanonical":
        args["history_bytes"] += b" "
    elif mode == "oversize":
        args["history_bytes"] = b"x" * (2*1024*1024+1)
    else:
        if mode == "truncated":
            rows.pop()
        elif mode == "bad_signature":
            rows[1][4] = "0"*128
        elif mode == "bad_genesis":
            rows[0][2] = "f"*64
        elif mode == "empty_keys":
            rows[0][5] = []
        elif mode == "reordered":
            rows.reverse()
        elif mode == "boolean_epoch":
            rows[0][0] = True
        else:
            rows[0].append("extra")
        args["history_bytes"] = _raw(rows)
    with pytest.raises(RCECCurrentIssuerError, match="^RCEC_CURRENT_ISSUER_HISTORY_INVALID$"):
        rehearse_current_issuer_comparison(**args)


@pytest.mark.parametrize("lower,acquired,upper,age", [
    (99, 105, 106, 20), (104, 105, 120, 30), (104, 105, 110, 10),
    (106, 105, 107, 20), (104, 108, 107, 20), (104, 105, 106, 5),
])
def test_freshness_covers_conservative_completion_bound(lower, acquired, upper, age):
    args, _ = _bundle()
    args.update(current_lower=_time(lower), acquired_at=_time(acquired), current_upper=_time(upper))
    args["pins"] = replace(args["pins"], max_head_age_seconds=age)
    with pytest.raises(RCECCurrentIssuerError, match="^RCEC_CURRENT_ISSUER_HEAD_TIME_INVALID$"):
        rehearse_current_issuer_comparison(**args)


def test_naive_clock_refused():
    args, _ = _bundle()
    args["acquired_at"] = args["acquired_at"].replace(tzinfo=None)
    with pytest.raises(RCECCurrentIssuerError, match="^RCEC_CURRENT_ISSUER_HEAD_TIME_INVALID$"):
        rehearse_current_issuer_comparison(**args)
