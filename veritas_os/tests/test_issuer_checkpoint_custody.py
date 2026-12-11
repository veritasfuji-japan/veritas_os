"""Offline issuance and custody of independently pinned issuer checkpoints."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.validation import issuer_checkpoint_custody as custody
from veritas_os.policy.native_issuer_trust_epoch import (
    IssuerTrustEpoch,
    IssuerTrustTransition,
    transition_payload,
)
from veritas_os.policy.native_issuer_trust_epoch_store import (
    IssuerHistoryAnchor,
    IssuerHistoryCheckpoint,
    _require_history_integrity,
    issuer_history_digest,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex


@pytest.fixture
def checkpoint_inputs():
    rotation = Ed25519PrivateKey.generate()
    rotation_public = rotation.public_key().public_bytes_raw()
    publisher = Ed25519PrivateKey.generate()
    root = IssuerTrustEpoch("fixture-root", 1, "a" * 64, sha256_hex(rotation_public))
    updated = replace(root, epoch=2, trust_digest="b" * 64)
    transition = IssuerTrustTransition(root, updated, "ROTATE")
    signature = rotation.sign(transition_payload(transition))
    rows = [[1, None, root.trust_digest, "GENESIS", None, []],
            [2, root.trust_digest, updated.trust_digest, "ROTATE", signature.hex(), []]]
    scope = {
        "expected_anchor": IssuerHistoryAnchor(root, rotation_public),
        "deployment_id": "checkout",
        "custody_public_key": publisher.public_key().public_bytes_raw(),
    }
    return updated, rows, scope, publisher.sign


def test_checkpoint_custody_offline_round_trip_and_exact_pin(tmp_path, checkpoint_inputs):
    current, rows, scope, sign = checkpoint_inputs
    record = custody.issue_checkpoint(current, rows, signer=sign, **scope)
    digest = custody.publish_checkpoint(tmp_path, record, **scope)
    actual = custody.load_checkpoint(tmp_path, expected_record_sha256=digest, **scope)
    assert actual == IssuerHistoryCheckpoint(
        current.root_id, current.epoch, issuer_history_digest(scope["expected_anchor"], rows),
    )
    _require_history_integrity(current, rows, scope["expected_anchor"], actual)
    root = scope["expected_anchor"].genesis
    with pytest.raises(ValueError, match="ETR_CHECKPOINT_ROLLBACK"):
        _require_history_integrity(root, rows[:1], scope["expected_anchor"], actual)
    older = custody.issue_checkpoint(root, rows[:1], signer=sign, **scope)
    custody.publish_checkpoint(tmp_path, older, **scope)
    (tmp_path / f"{digest}.json").write_bytes(older)
    with pytest.raises(ValueError, match="DIGEST_MISMATCH"):
        custody.load_checkpoint(tmp_path, expected_record_sha256=digest, **scope)


@pytest.mark.parametrize("fault", ["history_signature", "wrong_signer", "rotation_key"])
def test_checkpoint_custody_rejects_untrusted_issuance(checkpoint_inputs, fault):
    current, rows, scope, sign = checkpoint_inputs
    if fault == "history_signature":
        rows[1][4] = "0" * 128
    elif fault == "wrong_signer":
        sign = Ed25519PrivateKey.generate().sign
    else:
        scope["custody_public_key"] = scope["expected_anchor"].rotation_public_key
    with pytest.raises(ValueError, match="SIGNATURE_INVALID|SCOPE_INVALID"):
        custody.issue_checkpoint(current, rows, signer=sign, **scope)


@pytest.mark.parametrize("fault", ["deployment", "anchor", "signer", "tampered_checkpoint"])
def test_checkpoint_custody_rejects_untrusted_publication(tmp_path, checkpoint_inputs, fault):
    current, rows, scope, sign = checkpoint_inputs
    record = custody.issue_checkpoint(current, rows, signer=sign, **scope)
    if fault == "deployment":
        scope["deployment_id"] = "other-checkout"
    elif fault == "anchor":
        anchor = scope["expected_anchor"]
        scope["expected_anchor"] = replace(anchor, genesis=replace(anchor.genesis, trust_digest="c" * 64))
    elif fault == "signer":
        scope["custody_public_key"] = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    else:
        envelope = json.loads(record)
        envelope["payload"]["checkpoint"]["epoch"] += 1
        record = canonical_json_dumps(envelope).encode()
    with pytest.raises(ValueError, match="SIGNATURE_INVALID|RECORD_INVALID"):
        custody.publish_checkpoint(tmp_path, record, **scope)
    assert list(tmp_path.iterdir()) == []


def test_checkpoint_custody_concurrent_publish_and_no_overwrite(tmp_path, checkpoint_inputs):
    current, rows, scope, sign = checkpoint_inputs
    record = custody.issue_checkpoint(current, rows, signer=sign, **scope)
    with ThreadPoolExecutor(max_workers=4) as workers:
        digests = list(workers.map(lambda _: custody.publish_checkpoint(tmp_path, record, **scope), range(8)))
    assert set(digests) == {sha256_hex(record)}
    (target,) = tmp_path.iterdir()
    assert target.read_bytes() == record
    target.write_bytes(b"conflicting")
    with pytest.raises(ValueError, match="OBJECT_CONFLICT"):
        custody.publish_checkpoint(tmp_path, record, **scope)
    assert target.read_bytes() == b"conflicting"


def test_checkpoint_custody_failed_install_exposes_no_partial_object(tmp_path, monkeypatch, checkpoint_inputs):
    current, rows, scope, sign = checkpoint_inputs
    record = custody.issue_checkpoint(current, rows, signer=sign, **scope)

    def unavailable(*args):
        raise OSError("custody volume offline")

    monkeypatch.setattr(custody.os, "link", unavailable)
    with pytest.raises(OSError, match="volume offline"):
        custody.publish_checkpoint(tmp_path, record, **scope)
    assert list(tmp_path.iterdir()) == []


def test_checkpoint_custody_requires_an_independent_pin(tmp_path, checkpoint_inputs):
    _, _, scope, _ = checkpoint_inputs
    with pytest.raises(ValueError, match="PIN_REQUIRED"):
        custody.load_checkpoint(tmp_path, expected_record_sha256="../other", **scope)
    with pytest.raises(FileNotFoundError):
        custody.load_checkpoint(tmp_path, expected_record_sha256="a" * 64, **scope)
