"""Offline issuance and custody of independently pinned issuer checkpoints."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.validation import issuer_checkpoint_custody as custody
from scripts.validation.issuer_checkpoint_head import (
    CheckpointHead,
    load_current_checkpoint,
    publish_checkpoint_head,
    sign_checkpoint_head,
)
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


@pytest.fixture
def installed_checkpoint_head(tmp_path, checkpoint_inputs):
    current, rows, scope, sign = checkpoint_inputs
    root = scope["expected_anchor"].genesis
    checkpoint_digests = [
        custody.publish_checkpoint(tmp_path, custody.issue_checkpoint(epoch, history, signer=sign, **scope), **scope)
        for epoch, history in ((root, rows[:1]), (current, rows))
    ]
    first = CheckpointHead(1, None, checkpoint_digests[0], 100, 120)
    record = sign_checkpoint_head(first, signer=sign, **scope)
    pin = publish_checkpoint_head(
        tmp_path, record, expected_previous_head_sha256=None, history=rows[:1],
        now=100, max_age_seconds=20, **scope,
    )
    return pin, checkpoint_digests, rows, scope, sign


def test_checkpoint_head_accepts_ordered_extension(tmp_path, installed_checkpoint_head):
    pin, checkpoints, rows, scope, sign = installed_checkpoint_head
    second = CheckpointHead(2, pin, checkpoints[1], 121, 150)
    record = sign_checkpoint_head(second, signer=sign, **scope)
    next_pin = publish_checkpoint_head(
        tmp_path, record, expected_previous_head_sha256=pin, history=rows,
        now=121, max_age_seconds=20, **scope,
    )
    actual = load_current_checkpoint(
        tmp_path, expected_sequence=2, expected_head_sha256=next_pin,
        now=121, max_age_seconds=20, **scope,
    )
    assert actual.epoch == 2
    assert actual.history_digest == issuer_history_digest(scope["expected_anchor"], rows)
    with pytest.raises(ValueError, match="DIGEST_MISMATCH"):
        load_current_checkpoint(
            tmp_path, expected_sequence=2, expected_head_sha256=pin,
            now=121, max_age_seconds=20, **scope,
        )
    older = sign_checkpoint_head(CheckpointHead(3, next_pin, checkpoints[0], 122, 150), signer=sign, **scope)
    with pytest.raises(ValueError, match="HEAD_ROLLBACK"):
        publish_checkpoint_head(
            tmp_path, older, expected_previous_head_sha256=next_pin, history=rows[:1],
            now=122, max_age_seconds=20, **scope,
        )


@pytest.mark.parametrize(("now", "max_age"), [(99, 20), (120, 25), (110, 10), (100, 0), (True, 20)])
def test_checkpoint_head_rejects_stale_or_uncertain_clock(tmp_path, installed_checkpoint_head, now, max_age):
    pin, _, _, scope, _ = installed_checkpoint_head
    with pytest.raises(ValueError, match="HEAD_NOT_CURRENT"):
        load_current_checkpoint(
            tmp_path, expected_sequence=1, expected_head_sha256=pin,
            now=now, max_age_seconds=max_age, **scope,
        )


@pytest.mark.parametrize(("fault", "reason"), [
    ("wrong_predecessor", "PREDECESSOR_MISMATCH"),
    ("missing_predecessor", None),
    ("earlier_issuance", "HEAD_ROLLBACK"),
    ("mismatched_history", "HISTORY_CONFLICT"),
    ("wrong_deployment", "HEAD_INVALID"),
], ids=["wrong_predecessor", "missing_predecessor", "earlier_issuance", "mismatched_history", "wrong_deployment"])
def test_checkpoint_head_rejects_untrusted_successor(tmp_path, installed_checkpoint_head, fault, reason):
    pin, checkpoints, rows, scope, sign = installed_checkpoint_head
    head = CheckpointHead(2, pin, checkpoints[1], 105, 145)
    expected_pin = pin
    if fault == "wrong_predecessor":
        expected_pin = "0" * 64
    elif fault == "missing_predecessor":
        head = replace(head, sequence=3)
    elif fault == "earlier_issuance":
        head = replace(head, issued_at=99)
    elif fault == "mismatched_history":
        rows[0][2] = "0" * 64
    record = sign_checkpoint_head(head, signer=sign, **scope)
    if fault == "wrong_deployment":
        scope["deployment_id"] = "different"
    error = FileNotFoundError if reason is None else ValueError
    with pytest.raises(error, match=reason):
        publish_checkpoint_head(
            tmp_path, record, expected_previous_head_sha256=expected_pin, history=rows,
            now=105, max_age_seconds=20, **scope,
        )


def test_checkpoint_head_concurrent_renewals_have_one_winner(tmp_path, installed_checkpoint_head):
    pin, checkpoints, rows, scope, sign = installed_checkpoint_head
    records = [
        sign_checkpoint_head(CheckpointHead(2, pin, checkpoints[0], 105, expires), signer=sign, **scope)
        for expires in (130, 140)
    ]

    def publish(record):
        try:
            return publish_checkpoint_head(
                tmp_path, record, expected_previous_head_sha256=pin, history=rows[:1],
                now=105, max_age_seconds=20, **scope,
            )
        except ValueError as error:
            assert str(error) == "ETR_CHECKPOINT_CUSTODY_OBJECT_CONFLICT"
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        digests = list(workers.map(publish, records))
    assert digests.count(None) == 1
    winner = next(digest for digest in digests if digest is not None)
    assert load_current_checkpoint(
        tmp_path, expected_sequence=2, expected_head_sha256=winner,
        now=105, max_age_seconds=20, **scope,
    ).epoch == 1


@pytest.mark.parametrize("extend_fork", [False, True])
def test_checkpoint_head_rejects_valid_signed_fork(tmp_path, extend_fork):
    rotation = Ed25519PrivateKey.generate()
    public_key = rotation.public_key().public_bytes_raw()
    publisher = Ed25519PrivateKey.generate()
    root = IssuerTrustEpoch("fixture-root", 1, "a" * 64, sha256_hex(public_key))
    anchor = IssuerHistoryAnchor(root, public_key)
    scope = {"expected_anchor": anchor, "deployment_id": "checkout",
             "custody_public_key": publisher.public_key().public_bytes_raw()}
    genesis_row = [1, None, root.trust_digest, "GENESIS", None, []]

    def transition_row(previous, successor):
        signature = rotation.sign(transition_payload(IssuerTrustTransition(previous, successor, "ROTATE")))
        return [successor.epoch, previous.trust_digest, successor.trust_digest, "ROTATE", signature.hex(), []]

    current = replace(root, epoch=2, trust_digest="b" * 64)
    history = [genesis_row, transition_row(root, current)]
    first_checkpoint = custody.issue_checkpoint(current, history, signer=publisher.sign, **scope)
    first_digest = custody.publish_checkpoint(tmp_path, first_checkpoint, **scope)
    first_record = sign_checkpoint_head(CheckpointHead(1, None, first_digest, 100, 120), signer=publisher.sign, **scope)
    pin = publish_checkpoint_head(
        tmp_path, first_record, expected_previous_head_sha256=None, history=history,
        now=100, max_age_seconds=20, **scope,
    )

    fork = replace(root, epoch=2, trust_digest="c" * 64)
    fork_history = [genesis_row, transition_row(root, fork)]
    if extend_fork:
        tip = replace(fork, epoch=3, trust_digest="d" * 64)
        fork_history.append(transition_row(fork, tip))
        fork = tip
    fork_checkpoint = custody.issue_checkpoint(fork, fork_history, signer=publisher.sign, **scope)
    fork_digest = custody.publish_checkpoint(tmp_path, fork_checkpoint, **scope)
    fork_head = sign_checkpoint_head(CheckpointHead(2, pin, fork_digest, 105, 125), signer=publisher.sign, **scope)
    with pytest.raises(ValueError, match="HEAD_HISTORY_CONFLICT"):
        publish_checkpoint_head(
            tmp_path, fork_head, expected_previous_head_sha256=pin, history=fork_history,
            now=105, max_age_seconds=20, **scope,
        )
