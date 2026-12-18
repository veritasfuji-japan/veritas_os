"""Opt-in, read-only TrustLog operational verification reference.

Connect existing bounded checks without replacing any live API or granting
authority. All configuration and transport inputs are operator-controlled.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import os
from pathlib import Path
from time import monotonic_ns
from typing import Any

from veritas_os.audit.composed_snapshot_verification import (
    verify_composed_observed_snapshot,
)
from veritas_os.audit.durable_head_history import (
    CustodyScope,
    HistoryPin,
    read_pinned_head,
)
from veritas_os.audit.freshness_bound_snapshot import _number, _require_current, _verify_head
from veritas_os.audit.https_pinned_head_observer import HttpsPinnedHeadObserver
from veritas_os.audit.observed_ledger_linkage import HeadObservation
from veritas_os.audit.signed_clock_observation import (
    SignedClockPolicy,
    make_clock_interval_observer,
)
from veritas_os.security.hash import sha256_hex

PROFILE = "trustlog-operational-pinned-snapshot-v1"
_MIRROR_ENV = (
    "VERITAS_TRUSTLOG_VERIFY_MIRROR_REMOTE",
    "VERITAS_TRUSTLOG_VERIFY_MIRROR_S3_STRICT",
    "VERITAS_TRUSTLOG_VERIFY_MIRROR_S3_REQUIRE_LEGAL_HOLD",
    "VERITAS_TRUSTLOG_S3_SEGMENT_MANIFEST_HMAC_KEY",
)


class OperationalVerificationError(ValueError):
    """An operational reference precondition or observation failed."""


def _mirror_configuration() -> tuple[str | None, ...]:
    # Compare only inside the operation; never serialize secrets.
    return tuple(os.environ.get(name) for name in _MIRROR_ENV)


def verify_operational_snapshot(
    *,
    snapshot_path: Path,
    witness_json_path: Path,
    history_path: Path,
    custody_scope: CustodyScope,
    expected_pin: HistoryPin,
    trusted_witness_key: bytes,
    clock_policy: SignedClockPolicy,
    request_clock_sample: Callable[[str, str], bytes],
    hostname: str,
    port: int,
    ca_pem: str,
    max_snapshot_age_seconds: int,
    max_clock_uncertainty_seconds: int,
    max_operation_elapsed_ms: int,
    require_s3_metadata: bool,
    https_timeout_seconds: float = 5.0,
    s3_client: Any = None,
) -> dict[str, Any]:
    """Check the same externally pinned receipt across three sources twice.

    One bounded operation, no public endpoint or automatic fallback. The
    separately retained history is locally readable and independently
    administered by assumption. Neither it nor the HTTPS peer may supply
    the expected pin. The provider must honor the signed clock contract.
    """
    paths = (snapshot_path, witness_json_path, history_path)
    if (
        type(custody_scope) is not CustodyScope
        or type(expected_pin) is not HistoryPin or expected_pin.sequence == 0
        or type(trusted_witness_key) is not bytes or len(trusted_witness_key) != 32
        or type(clock_policy) is not SignedClockPolicy
        or len({custody_scope.public_key, trusted_witness_key, clock_policy.public_key}) != 3
        or not callable(request_clock_sample)
        or any(not isinstance(path, Path) or not path.is_absolute() for path in paths)
        or len(set(paths)) != 3
        or not _number(max_operation_elapsed_ms, 1, 120_000)
        or not _number(max_snapshot_age_seconds, 1)
        or not _number(max_clock_uncertainty_seconds, 1)
        or clock_policy.max_interval_seconds > max_clock_uncertainty_seconds
        or type(require_s3_metadata) is not bool
    ):
        raise OperationalVerificationError("operational_configuration_invalid")

    started = monotonic_ns()
    mirror_config = _mirror_configuration()

    def check_operation() -> int:
        elapsed = monotonic_ns() - started
        if not 0 <= elapsed <= max_operation_elapsed_ms * 1_000_000:
            raise OperationalVerificationError("operation_elapsed_exceeded")
        if _mirror_configuration() != mirror_config:
            raise OperationalVerificationError("mirror_configuration_changed")
        return elapsed

    clock = make_clock_interval_observer(
        policy=clock_policy, request_sample=request_clock_sample,
    )
    # Non-genesis HistoryPin construction guarantees both digest fields.
    head_digest = expected_pin.receipt_sha256
    assert head_digest is not None
    https = HttpsPinnedHeadObserver(
        hostname=hostname, port=port, ca_pem=ca_pem,
        trusted_custody_key=custody_scope.public_key,
        expected_head_sha256=head_digest, expected_sequence=expected_pin.sequence,
        deployment_id=custody_scope.deployment_id, ledger_id=custody_scope.ledger_id,
        observe_utc_interval=clock,
        max_snapshot_age_seconds=max_snapshot_age_seconds,
        max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
        timeout_seconds=https_timeout_seconds,
    )
    observations: list[HeadObservation] = []

    def observe() -> HeadObservation:
        check_operation()
        before_https = monotonic_ns()
        remote = https()
        # The signed time interval covers the HTTPS observer's clock sample.
        # Conservatively extend its upper bound by the entire HTTPS+history
        # observation duration, not merely the database query duration.
        local = read_pinned_head(
            history_path, scope=custody_scope, expected_head=expected_pin,
            earliest_utc=remote.earliest_utc, latest_utc=remote.latest_utc,
            max_snapshot_age_seconds=max_snapshot_age_seconds,
            max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
        )
        if local != remote.receipt:
            raise OperationalVerificationError("history_https_receipt_mismatch")
        elapsed = monotonic_ns() - before_https
        if elapsed < 0:
            raise OperationalVerificationError("observation_elapsed_negative")
        upper = remote.latest_utc + (elapsed + 999_999_999) // 1_000_000_000
        payload = _verify_head(
            local, trusted_public_key=custody_scope.public_key,
            expected_head_sha256=head_digest, expected_sequence=expected_pin.sequence,
            deployment_id=custody_scope.deployment_id, ledger_id=custody_scope.ledger_id,
        )
        _require_current(
            payload, earliest_utc=remote.earliest_utc, latest_utc=upper,
            max_snapshot_age_seconds=max_snapshot_age_seconds,
            max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
        )
        check_operation()
        observed = replace(remote, latest_utc=upper)
        observations.append(observed)
        return observed

    result = verify_composed_observed_snapshot(
        snapshot_path=snapshot_path, witness_json_path=witness_json_path,
        observe_head=observe, trusted_custody_key=custody_scope.public_key,
        trusted_witness_key=trusted_witness_key,
        expected_head_sha256=head_digest, expected_sequence=expected_pin.sequence,
        deployment_id=custody_scope.deployment_id, ledger_id=custody_scope.ledger_id,
        max_snapshot_age_seconds=max_snapshot_age_seconds,
        max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
        require_s3_metadata=require_s3_metadata, s3_client=s3_client,
    )
    if len(observations) != 2:
        raise OperationalVerificationError("two_observations_required")
    elapsed = check_operation()
    # Return only selected status and evidence identities, not nested reports,
    # raw clock artifacts, plaintext, credentials or environment values.
    return {
        "profile": PROFILE,
        "bounded_snapshot_checks_ok": result["bounded_snapshot_checks_ok"],
        "full_chain_ok": result["full_chain_ok"],
        "witness_chain_ok": result["witness_chain_ok"],
        "witness_signatures_ok": result["witness_signatures_ok"],
        "linkage_ok": result["linkage_ok"],
        "configured_mirror_checks_ok": result["configured_mirror_checks_ok"],
        "remote_s3_metadata_coverage": result["remote_s3_metadata_coverage"],
        "history_pin": {
            "sequence": expected_pin.sequence,
            "receipt_sha256": head_digest,
            "transition_sha256": expected_pin.transition_sha256,
        },
        "clock_policy_sha256": clock_policy.identity(),
        "custody_key_sha256": sha256_hex(custody_scope.public_key),
        "witness_key_sha256": sha256_hex(trusted_witness_key),
        "signed_history_and_https_matched_twice": True,
        "challenge_bound_clock_intervals_used": True,
        "observation_intervals": [
            [item.earliest_utc, item.latest_utc] for item in observations
        ],
        "elapsed_ns": elapsed,
        "source_completeness_verified": False,
        "atomic_snapshot_verified": False,
        "independent_clock_authenticated": False,
        "live_freshness_verified": False,
        "independent_administration_verified": False,
        "mirror_content_verified": False,
        "execution_authority": False,
    }
