"""Bounded signed UTC observations for the opt-in TrustLog verifier.

The provider transport is a deployment-owned callback. No runtime clock,
network provider, execution permission or provider enrollment is introduced.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import re
from threading import Lock
from time import monotonic_ns
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.audit.freshness_bound_snapshot import _bytes, _digest, _identifier, _number, _parse
from veritas_os.governance.external_clock_evidence import (
    ApprovedExternalClockProvider,
    ExternalClockEvidence,
    ExternalClockProviderVerificationResult,
    ExternalClockTrustPolicy,
    managed_external_clock_challenge,
    validate_verified_external_clock_evidence,
    verify_external_clock_artifact_to_evidence,
)
from veritas_os.security.hash import sha256_hex

CLOCK_DOMAIN = "veritas.trustlog.signed-utc-sample/v1"
MAX_CLOCK_ARTIFACT_BYTES = 4096
_VERIFIER_ID = "trustlog-pinned-ed25519-clock-v1"
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
_SIGNATURE = re.compile(r"[0-9a-f]{128}")
_FIELDS = frozenset({
    "domain", "provider_id", "source_clock_id", "challenge_id",
    "challenge_nonce_hash", "utc_time", "uncertainty_ms",
})
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class ClockObservationError(ValueError):
    """No usable signed UTC interval can be returned."""


def _utc_microseconds(value: Any) -> int:
    if type(value) is not str or not _UTC.fullmatch(value):
        raise ClockObservationError("clock_utc_invalid")
    try:
        delta = datetime.fromisoformat(value[:-1] + "+00:00") - _EPOCH
    except ValueError as exc:
        raise ClockObservationError("clock_utc_invalid") from exc
    result = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
    if result < 0:
        raise ClockObservationError("clock_utc_invalid")
    return result


@dataclass(frozen=True)
class SignedClockPolicy:
    """Pinned provider identity and independent uncertainty/elapsed limits."""

    provider_id: str
    source_clock_id: str
    public_key: bytes
    max_uncertainty_ms: int
    max_elapsed_ms: int
    max_interval_seconds: int

    def __post_init__(self) -> None:
        if (
            not _identifier(self.provider_id) or not _identifier(self.source_clock_id)
            or type(self.public_key) is not bytes or len(self.public_key) != 32
            or not _number(self.max_uncertainty_ms, 0, 10_000)
            or not _number(self.max_elapsed_ms, 1, 10_000)
            or not _number(self.max_interval_seconds, 1, 60)
        ):
            raise ClockObservationError("clock_policy_invalid")

    def identity(self) -> str:
        """Content identity of the independently configured verifier policy."""
        return sha256_hex(_bytes({
            "domain": CLOCK_DOMAIN, "provider_id": self.provider_id,
            "source_clock_id": self.source_clock_id, "public_key": self.public_key.hex(),
            "max_uncertainty_ms": self.max_uncertainty_ms,
            "max_elapsed_ms": self.max_elapsed_ms,
            "max_interval_seconds": self.max_interval_seconds,
        }))


@dataclass(frozen=True)
class _PinnedVerifier:
    policy: SignedClockPolicy

    def verify(self, artifact: dict[str, Any]) -> ExternalClockProviderVerificationResult:
        """Authenticate native sample before normalizing it to existing evidence."""
        try:
            if type(artifact) is not dict or set(artifact) != {"payload", "signature"}:
                raise ClockObservationError("clock_artifact_invalid")
            payload, signature = artifact["payload"], artifact["signature"]
            if (
                type(payload) is not dict or set(payload) != _FIELDS
                or payload["domain"] != CLOCK_DOMAIN
                or payload["provider_id"] != self.policy.provider_id
                or payload["source_clock_id"] != self.policy.source_clock_id
                or not _identifier(payload["challenge_id"])
                or not _digest(payload["challenge_nonce_hash"])
                or not _number(payload["uncertainty_ms"], 0, self.policy.max_uncertainty_ms)
                or type(signature) is not str or not _SIGNATURE.fullmatch(signature)
            ):
                raise ClockObservationError("clock_artifact_invalid")
            _utc_microseconds(payload["utc_time"])
            Ed25519PublicKey.from_public_bytes(self.policy.public_key).verify(
                bytes.fromhex(signature), _bytes(payload),
            )
            digest = sha256_hex(_bytes(artifact))
        except (InvalidSignature, ValueError, TypeError, KeyError, OverflowError, RecursionError):
            return ExternalClockProviderVerificationResult(
                verified=False, reason="pinned_clock_artifact_invalid",
            )
        evidence = ExternalClockEvidence(
            evidence_id=digest, provider_id=self.policy.provider_id,
            artifact_id=digest, artifact_type="signed_utc_sample",
            artifact_version="v1", payload_hash=digest,
            challenge_id=payload["challenge_id"],
            challenge_nonce_hash=payload["challenge_nonce_hash"],
            utc_time=payload["utc_time"], uncertainty_ms=payload["uncertainty_ms"],
            source_clock_id=self.policy.source_clock_id,
            provenance={"scope": "pinned_provider_assertion_only"},
        )
        return ExternalClockProviderVerificationResult(
            verified=True, evidence=evidence, verifier_id=_VERIFIER_ID,
            verifier_trust_level="deployment-pinned",
            verifier_policy_id=CLOCK_DOMAIN, verifier_policy_hash=self.policy.identity(),
            key_id=sha256_hex(self.policy.public_key), algorithm="Ed25519",
            semantic_consistent=True, reason="pinned_clock_signature_verified",
        )


def make_clock_interval_observer(
    *,
    policy: SignedClockPolicy,
    request_sample: Callable[[str, str], bytes],
) -> Callable[[], tuple[int, int]]:
    """Create a two-attempt observer for one bounded TrustLog verification.

    Each attempt generates a fresh challenge and obtains a canonical signed
    sample. The provider must sample UTC after receiving the challenge and
    before signing the response. The local monotonic clock must measure
    elapsed time conservatively (no suspend or unbounded rate error).
    The callback may block; elapsed limits refuse late results, not impose
    a hard transport deadline. Do not reuse this observer across operations.
    """
    if type(policy) is not SignedClockPolicy or not callable(request_sample):
        raise ClockObservationError("clock_configuration_invalid")
    verifier = _PinnedVerifier(policy)
    trust = ExternalClockTrustPolicy(
        policy_id=policy.identity(),
        approved_providers=[ApprovedExternalClockProvider(
            provider_id=policy.provider_id, verifier_id=_VERIFIER_ID,
            verifier_trust_level="deployment-pinned",
            verifier_policy_id=CLOCK_DOMAIN, verifier_policy_hash=policy.identity(),
            require_signature_identity=True,
        )],
        max_uncertainty_ms=policy.max_uncertainty_ms,
        max_monotonic_rtt_ms=float(policy.max_elapsed_ms),
    )
    lock = Lock()
    attempts = 0

    def observe() -> tuple[int, int]:
        nonlocal attempts
        with lock:
            if attempts >= 2:
                raise ClockObservationError("clock_observer_exhausted")
            attempts += 1

        started = monotonic_ns()
        with managed_external_clock_challenge(
            monotonic_now=lambda: started / 1_000_000_000,
        ) as (challenge, nonce):
            try:
                raw = request_sample(challenge.challenge_id, nonce)
            except Exception:  # noqa: BLE001 -- no fallback to local time
                raise ClockObservationError("clock_provider_unavailable") from None
            if type(raw) is not bytes or not 0 < len(raw) <= MAX_CLOCK_ARTIFACT_BYTES:
                raise ClockObservationError("clock_artifact_invalid")
            try:
                artifact = _parse(raw)
                if type(artifact) is not dict or _bytes(artifact) != raw:
                    raise ClockObservationError("clock_artifact_invalid")
            except (ValueError, TypeError, OverflowError, RecursionError) as exc:
                raise ClockObservationError("clock_artifact_invalid") from exc

            proof = verify_external_clock_artifact_to_evidence(
                artifact, challenge=challenge, provider_verifier=verifier,
                trust_policy=trust, monotonic_now=lambda: monotonic_ns() / 1_000_000_000,
            )
            if validate_verified_external_clock_evidence(proof, trust_policy=trust):
                raise ClockObservationError("clock_proof_invalid")
            if (
                proof.key_id != sha256_hex(policy.public_key)
                or proof.algorithm != "Ed25519"
                or proof.evidence.payload_hash != sha256_hex(raw)
            ):
                raise ClockObservationError("clock_proof_binding_invalid")

            sample = _utc_microseconds(proof.evidence.utc_time)
            uncertainty = proof.evidence.uncertainty_ms * 1000
            elapsed_ns = monotonic_ns() - started
            if not 0 <= elapsed_ns <= policy.max_elapsed_ms * 1_000_000:
                raise ClockObservationError("clock_elapsed_exceeded")
            # Round outwards, never towards the supplied UTC sample. The entire
            # challenge-to-check duration is a conservative bound on sample age.
            earliest = (sample - uncertainty) // 1_000_000
            latest = (sample + uncertainty + (elapsed_ns + 999) // 1000 + 999_999) // 1_000_000
            if (
                not _number(earliest) or not _number(latest)
                or not 0 <= latest - earliest <= policy.max_interval_seconds
            ):
                raise ClockObservationError("clock_interval_excessive")
            return earliest, latest

    return observe
