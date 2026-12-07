"""Opt-in native-v2 issuer trust pin; deployment must supply the pin independently.

No candidate, issuer response, environment default or TOFU establishes trust.
This primitive does not establish independent administration by itself.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, replace
from hmac import compare_digest
import re

from veritas_os.policy.live_adapter_bind_authorization_contracts import (
    ApprovedBindAuthorizationVerifier,
    BindAuthorizationSignerPolicy,
    BindAuthorizationTrustInputs,
    BindAuthorizationVerifierPolicy,
    LiveAdapterBindAuthorizationError,
)
from veritas_os.policy.live_adapter_bind_authorization_signing import (
    TrustedEd25519BindAuthorizationVerifier,
)
from veritas_os.security.hash import sha256_hex, sha256_of_canonical_json


def issuer_trust_digest(trust: BindAuthorizationTrustInputs) -> str:
    """Commit the concrete verifier's keys, identities, roles and both policies."""
    verifier = trust.authorization_issuer_signature_verifier
    if (
        type(verifier) is not TrustedEd25519BindAuthorizationVerifier
        or verifier.purpose != "authorization_issuer"
        or verifier.authorization_artifact_version != "v2"
        or verifier.trust_level != "production"
        or not verifier.trusted_public_keys
        or set(verifier.trusted_public_keys) != set(verifier.trusted_identities)
        or set(verifier.trusted_public_keys) != set(verifier.trusted_roles)
        or any(
            type(key) is not bytes or len(key) != 32
            for key in verifier.trusted_public_keys.values()
        )
    ):
        raise LiveAdapterBindAuthorizationError("ETR_ISSUER_TRUST_INVALID")
    signer = trust.authorization_issuer_signer_policy
    policy = trust.authorization_issuer_verifier_policy
    if (
        type(signer) is not BindAuthorizationSignerPolicy
        or type(policy) is not BindAuthorizationVerifierPolicy
        or signer.purpose != "authorization_issuer"
        or not policy.approved_verifiers
        or any(type(entry) is not ApprovedBindAuthorizationVerifier
               for entry in policy.approved_verifiers)
    ):
        raise LiveAdapterBindAuthorizationError("ETR_ISSUER_TRUST_INVALID")
    return sha256_of_canonical_json({
        "domain": "veritas.native-issuer-trust-anchor/v1",
        "verifier_policy_hash": verifier.policy_hash(),
        "signer_policy_hash": signer.deterministic_hash(),
        "approved_verifiers": [asdict(entry) for entry in policy.approved_verifiers],
    })


def require_pinned_issuer_trust(
    trust: BindAuthorizationTrustInputs, *, expected_digest: str,
) -> BindAuthorizationTrustInputs:
    """Return a detached snapshot only when the independent pin matches.

    The caller must protect the expected digest independently of the supplied
    trust configuration. Passing a digest computed from untrusted input here
    would defeat the boundary.
    """
    if type(expected_digest) is not str or not re.fullmatch(
        r"[0-9a-f]{64}", expected_digest
    ):
        raise LiveAdapterBindAuthorizationError("ETR_ISSUER_PIN_REQUIRED")
    # Do not invoke arbitrary verifier copy hooks. Only the concrete supported
    # backend is accepted on this opt-in path.
    if type(trust.authorization_issuer_signature_verifier) is not (
        TrustedEd25519BindAuthorizationVerifier
    ):
        raise LiveAdapterBindAuthorizationError("ETR_ISSUER_TRUST_INVALID")
    # Validate concrete policy types before copying, not only after hashing.
    issuer_trust_digest(trust)
    snapshot = replace(
        trust,
        authorization_issuer_signature_verifier=deepcopy(
            trust.authorization_issuer_signature_verifier
        ),
        authorization_issuer_signer_policy=deepcopy(
            trust.authorization_issuer_signer_policy
        ),
        authorization_issuer_verifier_policy=deepcopy(
            trust.authorization_issuer_verifier_policy
        ),
    )
    if not compare_digest(issuer_trust_digest(snapshot), expected_digest):
        raise LiveAdapterBindAuthorizationError("ETR_ISSUER_PIN_MISMATCH")
    return snapshot


def recheck_pinned_issuer_trust(
    snapshot: BindAuthorizationTrustInputs, *, expected_digest: str,
) -> BindAuthorizationTrustInputs:
    """Revalidate and detach the snapshot immediately before a trusted use.

    The snapshot contains mutable collections. Callers must use this returned
    copy without exposing it to untrusted code and must not treat a previous
    successful pin check as a permanent authorization.
    """
    return require_pinned_issuer_trust(snapshot, expected_digest=expected_digest)


def issuer_key_fingerprints(trust: BindAuthorizationTrustInputs) -> tuple[str, ...]:
    """Identify concrete issuer keys independently of policy and key aliases."""
    issuer_trust_digest(trust)
    return tuple(sorted({
        sha256_hex(key)
        for key in trust.authorization_issuer_signature_verifier.trusted_public_keys.values()
    }))
