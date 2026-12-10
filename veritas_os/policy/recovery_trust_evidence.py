"""ETR-06E-3 signed observations for the reference recovery workflow."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.policy.native_issuer_trust_epoch_store import (
    IssuerHistoryAnchor,
    IssuerHistoryCheckpoint,
    RecoveryTrustObservation,
    revalidate_recovery_trust_root,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_of_canonical_json


@dataclass(frozen=True)
class RecoveryEvidenceContext:
    """Expected scope and independently provisioned recovery verification inputs."""

    deployment_id: str
    challenge: bytes
    history_anchor: IssuerHistoryAnchor
    history_checkpoint: IssuerHistoryCheckpoint

    def __post_init__(self) -> None:
        if (
            type(self.deployment_id) is not str
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", self.deployment_id)
            or type(self.challenge) is not bytes
            or len(self.challenge) != 32
            or type(self.history_anchor) is not IssuerHistoryAnchor
            or type(self.history_checkpoint) is not IssuerHistoryCheckpoint
            or self.history_anchor.genesis.root_id != self.history_checkpoint.root_id
        ):
            raise ValueError("ETR_RECOVERY_EVIDENCE_CONTEXT_INVALID")


@dataclass(frozen=True)
class SignedRecoveryTrustEvidence:
    """A signed recovery observation bound to an expected context."""

    observation: RecoveryTrustObservation
    signature: bytes


def _evidence_payload(
    context: RecoveryEvidenceContext, observation: RecoveryTrustObservation,
) -> bytes:
    if (
        type(context) is not RecoveryEvidenceContext
        or type(observation) is not RecoveryTrustObservation
        or observation.status not in ("VERIFIED", "BLOCK", "REFUSED", "UNKNOWN")
        or type(observation.reason) is not str
        or not re.fullmatch(r"ETR_[A-Z0-9_]{1,80}", observation.reason)
        or (
            type(observation.revoked) is not bool
            if observation.status == "VERIFIED"
            else observation.revoked is not None
        )
    ):
        raise ValueError("ETR_RECOVERY_EVIDENCE_INVALID")
    return canonical_json_dumps({
        "domain": "veritas.recovery-trust-evidence/v1",
        "deployment_id": context.deployment_id,
        "challenge": context.challenge.hex(),
        "anchor_digest": sha256_of_canonical_json(asdict(context.history_anchor.genesis)),
        "checkpoint": asdict(context.history_checkpoint),
        "observation": asdict(observation),
    }).encode("utf-8")


def _evidence_verification_key(
    context: RecoveryEvidenceContext, public_key: bytes,
) -> Ed25519PublicKey:
    if (
        type(public_key) is not bytes
        or len(public_key) != 32
        or public_key == context.history_anchor.rotation_public_key
    ):
        raise ValueError("ETR_RECOVERY_EVIDENCE_KEY_INVALID")
    return Ed25519PublicKey.from_public_bytes(public_key)


async def collect_signed_recovery_trust_evidence(
    context: RecoveryEvidenceContext,
    *,
    signer: Callable[[bytes], bytes],
    evidence_public_key: bytes,
) -> SignedRecoveryTrustEvidence:
    """Revalidate the root and ask a dedicated signer to attest the observation."""
    if type(context) is not RecoveryEvidenceContext:
        raise ValueError("ETR_RECOVERY_EVIDENCE_CONTEXT_INVALID")
    key = _evidence_verification_key(context, evidence_public_key)
    observation = await revalidate_recovery_trust_root(
        context.history_checkpoint.root_id,
        history_anchor=context.history_anchor,
        history_checkpoint=context.history_checkpoint,
    )
    payload = _evidence_payload(context, observation)
    signature = signer(payload)
    _verify_signature(key, signature, payload)
    return SignedRecoveryTrustEvidence(observation, signature)


def _verify_signature(key: Ed25519PublicKey, signature: bytes, payload: bytes) -> None:
    if type(signature) is not bytes or len(signature) != 64:
        raise ValueError("ETR_RECOVERY_EVIDENCE_SIGNATURE_INVALID")
    try:
        key.verify(signature, payload)
    except InvalidSignature:
        raise ValueError("ETR_RECOVERY_EVIDENCE_SIGNATURE_INVALID") from None


def verify_signed_recovery_trust_evidence(
    evidence: SignedRecoveryTrustEvidence,
    *,
    expected_context: RecoveryEvidenceContext,
    evidence_public_key: bytes,
) -> RecoveryTrustObservation:
    """Authenticate a recorded observation against independently expected inputs."""
    if type(evidence) is not SignedRecoveryTrustEvidence:
        raise ValueError("ETR_RECOVERY_EVIDENCE_INVALID")
    payload = _evidence_payload(expected_context, evidence.observation)
    key = _evidence_verification_key(expected_context, evidence_public_key)
    _verify_signature(key, evidence.signature, payload)
    return evidence.observation
