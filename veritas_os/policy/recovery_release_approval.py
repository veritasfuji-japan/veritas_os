"""ETR-06E-4 verification contract for explicit recovery-release approval."""
from __future__ import annotations

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.policy.recovery_trust_evidence import (
    RecoveryEvidenceContext,
    SignedRecoveryTrustEvidence,
    verify_signed_recovery_trust_evidence,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex


def recovery_release_approval_payload(
    evidence: SignedRecoveryTrustEvidence,
    *,
    expected_context: RecoveryEvidenceContext,
    evidence_public_key: bytes,
    approver_public_key: bytes,
    issued_at: int,
    expires_at: int,
) -> bytes:
    """Build the explicit release statement for an independently held approver key."""
    observation = verify_signed_recovery_trust_evidence(
        evidence, expected_context=expected_context, evidence_public_key=evidence_public_key,
    )
    if observation.status != "VERIFIED" or observation.revoked is not False:
        raise ValueError("ETR_RECOVERY_RELEASE_EVIDENCE_INELIGIBLE")
    if (
        type(approver_public_key) is not bytes
        or len(approver_public_key) != 32
        or approver_public_key in (
            evidence_public_key,
            expected_context.history_anchor.rotation_public_key,
        )
    ):
        raise ValueError("ETR_RECOVERY_RELEASE_APPROVER_KEY_INVALID")
    if (
        type(issued_at) is not int
        or type(expires_at) is not int
        or not 0 <= issued_at < expires_at <= 2**63 - 1
    ):
        raise ValueError("ETR_RECOVERY_RELEASE_WINDOW_INVALID")

    return canonical_json_dumps({
        "domain": "veritas.recovery-release-approval/v1",
        "decision": "APPROVE_RECOVERY_RELEASE",
        "deployment_id": expected_context.deployment_id,
        "root_id": expected_context.history_checkpoint.root_id,
        "challenge": expected_context.challenge.hex(),
        "evidence_signature_sha256": sha256_hex(evidence.signature),
        "evidence_key_sha256": sha256_hex(evidence_public_key),
        "approver_key_sha256": sha256_hex(approver_public_key),
        "issued_at": issued_at,
        "expires_at": expires_at,
    }).encode("utf-8")


def verify_recovery_release_approval(
    evidence: SignedRecoveryTrustEvidence,
    approval_signature: bytes,
    *,
    expected_context: RecoveryEvidenceContext,
    evidence_public_key: bytes,
    approver_public_key: bytes,
    issued_at: int,
    expires_at: int,
    now: int,
) -> None:
    """Validate a detached approval using trusted pins and caller-supplied UTC seconds."""
    payload = recovery_release_approval_payload(
        evidence,
        expected_context=expected_context,
        evidence_public_key=evidence_public_key,
        approver_public_key=approver_public_key,
        issued_at=issued_at,
        expires_at=expires_at,
    )
    if type(now) is not int or not issued_at <= now < expires_at:
        raise ValueError("ETR_RECOVERY_RELEASE_APPROVAL_NOT_CURRENT")
    if type(approval_signature) is not bytes or len(approval_signature) != 64:
        raise ValueError("ETR_RECOVERY_RELEASE_SIGNATURE_INVALID")
    try:
        Ed25519PublicKey.from_public_bytes(approver_public_key).verify(approval_signature, payload)
    except InvalidSignature:
        raise ValueError("ETR_RECOVERY_RELEASE_SIGNATURE_INVALID") from None
