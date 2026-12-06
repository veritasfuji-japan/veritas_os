"""Pure ETR-05A contract tests; no persistence or live activation."""
from dataclasses import replace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.policy.native_issuer_trust_epoch import (
    IssuerTrustEpoch,
    IssuerTrustEpochError,
    IssuerTrustTransition,
    transition_payload,
    verify_issuer_trust_transition,
)
from veritas_os.security.hash import sha256_hex


@pytest.fixture
def setup():
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes_raw()
    current = IssuerTrustEpoch("issuer-lab", 1, "a" * 64, sha256_hex(public))
    successor = replace(current, epoch=2, trust_digest="b" * 64)
    transition = IssuerTrustTransition(current, successor, "ROTATE")
    return key, public, current, transition


def test_signed_rotation_and_replay(setup):
    key, public, current, transition = setup
    signature = key.sign(transition_payload(transition))
    next_epoch = verify_issuer_trust_transition(
        current, transition, signature, rotation_public_key=public,
    )
    assert next_epoch == transition.successor
    with pytest.raises(IssuerTrustEpochError, match="^ETR_PREVIOUS_MISMATCH$"):
        verify_issuer_trust_transition(
            next_epoch, transition, signature, rotation_public_key=public,
        )


@pytest.mark.parametrize("change,code", [
    ("rollback", "ETR_SUCCESSOR_MISMATCH"),
    ("skip", "ETR_SUCCESSOR_MISMATCH"),
    ("wrong_previous", "ETR_PREVIOUS_MISMATCH"),
    ("wrong_root", "ETR_SUCCESSOR_MISMATCH"),
    ("replace_authority", "ETR_SUCCESSOR_MISMATCH"),
    ("same_digest", "ETR_ROTATION_INVALID"),
    ("rotate_revoked", "ETR_ROTATION_INVALID"),
    ("revoke_changes_digest", "ETR_REVOCATION_INVALID"),
    ("revoke_not_terminal", "ETR_REVOCATION_INVALID"),
])
def test_even_authorized_signature_cannot_bypass_transition_rules(setup, change, code):
    key, public, current, transition = setup
    successor = transition.successor
    if change == "rollback":
        transition = replace(transition, successor=replace(successor, epoch=1))
    elif change == "skip":
        transition = replace(transition, successor=replace(successor, epoch=3))
    elif change == "wrong_previous":
        transition = replace(transition, previous=replace(current, trust_digest="c" * 64))
    elif change == "wrong_root":
        transition = replace(transition, successor=replace(successor, root_id="other"))
    elif change == "replace_authority":
        transition = replace(transition, successor=replace(successor, rotation_key_digest="c" * 64))
    elif change == "same_digest":
        transition = replace(transition, successor=replace(successor, trust_digest=current.trust_digest))
    elif change == "rotate_revoked":
        transition = replace(transition, successor=replace(successor, revoked=True))
    elif change == "revoke_changes_digest":
        transition = replace(transition, operation="REVOKE", successor=replace(successor, revoked=True))
    else:
        transition = replace(transition, operation="REVOKE", successor=replace(
            successor, trust_digest=current.trust_digest,
        ))
    with pytest.raises(IssuerTrustEpochError, match=f"^{code}$"):
        verify_issuer_trust_transition(
            current, transition, key.sign(transition_payload(transition)),
            rotation_public_key=public,
        )


def test_unauthorized_key_and_signature(setup):
    key, public, current, transition = setup
    other = Ed25519PrivateKey.generate()
    signature = other.sign(transition_payload(transition))
    with pytest.raises(IssuerTrustEpochError, match="^ETR_ROTATION_KEY_MISMATCH$"):
        verify_issuer_trust_transition(
            current, transition, signature, rotation_public_key=other.public_key().public_bytes_raw(),
        )
    with pytest.raises(IssuerTrustEpochError, match="^ETR_TRANSITION_SIGNATURE_INVALID$"):
        verify_issuer_trust_transition(current, transition, signature, rotation_public_key=public)
    signed = key.sign(transition_payload(transition))
    changed = replace(transition, successor=replace(transition.successor, trust_digest="c" * 64))
    with pytest.raises(IssuerTrustEpochError, match="^ETR_TRANSITION_SIGNATURE_INVALID$"):
        verify_issuer_trust_transition(current, changed, signed, rotation_public_key=public)


def test_revocation_is_terminal(setup):
    key, public, current, _ = setup
    revoked = replace(current, epoch=2, revoked=True)
    transition = IssuerTrustTransition(current, revoked, "REVOKE")
    assert verify_issuer_trust_transition(
        current, transition, key.sign(transition_payload(transition)), rotation_public_key=public,
    ) == revoked
    restore = IssuerTrustTransition(revoked, replace(
        revoked, epoch=3, revoked=False, trust_digest="b" * 64,
    ), "ROTATE")
    with pytest.raises(IssuerTrustEpochError, match="^ETR_ROOT_REVOKED$"):
        verify_issuer_trust_transition(
            revoked, restore, key.sign(transition_payload(restore)), rotation_public_key=public,
        )


@pytest.mark.parametrize("changes", [
    {"epoch": True}, {"epoch": 0}, {"epoch": 2**63},
    {"root_id": ""}, {"trust_digest": "A" * 64},
    {"rotation_key_digest": "bad"}, {"revoked": 1},
])
def test_invalid_epoch(setup, changes):
    _, _, current, _ = setup
    with pytest.raises(IssuerTrustEpochError, match="^ETR_EPOCH_INVALID$"):
        replace(current, **changes)
