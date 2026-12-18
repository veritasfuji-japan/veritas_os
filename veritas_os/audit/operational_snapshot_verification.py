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

from veritas_os.audit.authenticated_epoch_observation import (
    EpochStatusSource,
    observe_authenticated_epoch,
)
from veritas_os.audit.composed_snapshot_verification import (
    verify_composed_observed_snapshot,
)
from veritas_os.audit.custody_tls_access import CustodyClientIdentity
from veritas_os.audit.durable_head_history import (
    CustodyScope,
    HistoryPin,
    read_pinned_head,
)
from veritas_os.audit.freshness_bound_snapshot import _number, _require_current, _verify_head
from veritas_os.audit.https_pinned_head_observer import HttpsPinnedHeadObserver
from veritas_os.audit.observed_ledger_linkage import HeadObservation
from veritas_os.audit.operational_epoch_observation import (
    OperationalEpochContext,
    read_observed_epoch_records,
)
from veritas_os.audit.trust_epoch_pins import verify_current_trust_epoch
from veritas_os.audit.signed_epoch_status import EpochStatusObservation
from veritas_os.audit.signed_clock_observation import (
    SignedClockPolicy,
    make_clock_interval_observer,
)
from veritas_os.security.hash import sha256_hex

PROFILE = "trustlog-operational-pinned-snapshot-v1"
EPOCH_PROFILE = "trustlog-operational-epoch-bound-snapshot-v1"
STATUS_PROFILE = "trustlog-operational-authenticated-status-v1"
MTLS_PROFILE = "trustlog-operational-authenticated-status-mtls-v1"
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
    epoch_context: OperationalEpochContext | None = None,
    status_source: EpochStatusSource | None = None,
    client_identity: CustodyClientIdentity | None = None,
) -> dict[str, Any]:
    """Check the same externally pinned receipt across three sources twice.

    One bounded operation, no public endpoint or automatic fallback. The
    separately retained history is locally readable and independently
    administered by assumption. Neither it nor the HTTPS peer may supply
    the expected pin. The provider must honor the signed clock contract.
    The explicit epoch context selects a distinct, stronger reference profile;
    legacy callers remain on PROFILE and do not receive epoch verification.
    An explicit status source requires the epoch context and selects a third
    profile. Failed status observations never fall back to another profile.
    Explicit client identity requires the status profile, selects MTLS_PROFILE,
    and checks an exact server certificate pin before every GET.
    The profile identifies configured checks, not proof that the peer
    requested, received, or authorized the client certificate.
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

    if epoch_context is not None and (
        type(epoch_context) is not OperationalEpochContext
        or epoch_context.anchor.deployment_id != custody_scope.deployment_id
        or epoch_context.anchor.ledger_id != custody_scope.ledger_id
        or epoch_context.anchor.root_public_key in {
            custody_scope.public_key, trusted_witness_key, clock_policy.public_key,
        }
        or len(set((*paths, epoch_context.source_path, epoch_context.retained_path))) != 5
    ):
        raise OperationalVerificationError("operational_epoch_configuration_invalid")

    if status_source is not None and (
        type(status_source) is not EpochStatusSource or epoch_context is None
        or status_source.policy.public_key in {
            epoch_context.anchor.root_public_key, custody_scope.public_key,
            trusted_witness_key, clock_policy.public_key,
        }
    ):
        raise OperationalVerificationError("operational_status_configuration_invalid")

    if client_identity is not None and (
        type(client_identity) is not CustodyClientIdentity or status_source is None
        or client_identity.cert_path in (*paths, epoch_context.source_path, epoch_context.retained_path)
        or client_identity.key_path in (*paths, epoch_context.source_path, epoch_context.retained_path)
    ):
        raise OperationalVerificationError("operational_client_identity_invalid")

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
        client_identity=client_identity,
    )
    observations: list[HeadObservation] = []
    epoch_observations: list[tuple[bytes, ...]] = []
    status_observations: list[EpochStatusObservation] = []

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
        # Read both separately retained signed histories at each of the
        # existing start/end boundaries, not from a cached verdict.
        assertion = None
        if status_source is not None:
            assert epoch_context is not None
            epoch_records, assertion = observe_authenticated_epoch(epoch_context, status_source)
        else:
            epoch_records = (
                read_observed_epoch_records(epoch_context)
                if epoch_context is not None else None
            )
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
        if epoch_context is not None:
            assert epoch_records is not None
            verify_current_trust_epoch(
                epoch_records, anchor=epoch_context.anchor,
                custody_scope=custody_scope, expected_history_pin=expected_pin,
                witness_public_key=trusted_witness_key, clock_policy=clock_policy,
                earliest_utc=remote.earliest_utc, latest_utc=upper,
                max_epoch_age_seconds=epoch_context.max_epoch_age_seconds,
                max_clock_uncertainty_seconds=max_clock_uncertainty_seconds,
            )
            if epoch_observations and epoch_records != epoch_observations[0]:
                raise OperationalVerificationError("observed_epoch_changed")
            epoch_observations.append(epoch_records)
        if assertion is not None:
            status_observations.append(assertion)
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
    if epoch_context is not None and len(epoch_observations) != 2:
        raise OperationalVerificationError("two_epoch_observations_required")
    if status_source is not None and (
        len(status_observations) != 2
        or status_observations[0].assertion_sha256 == status_observations[1].assertion_sha256
    ):
        raise OperationalVerificationError("two_fresh_status_observations_required")
    elapsed = check_operation()
    # Return only selected status and evidence identities, not nested reports,
    # raw clock artifacts, plaintext, credentials or environment values.
    report = {
        "profile": (
            MTLS_PROFILE if client_identity is not None
            else STATUS_PROFILE if status_source is not None
            else EPOCH_PROFILE if epoch_context is not None else PROFILE
        ),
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
    if epoch_context is not None:
        report.update({
            "trust_epoch_pin": {
                "epoch": epoch_context.anchor.expected_epoch,
                "sha256": epoch_context.anchor.expected_sha256,
                "genesis_sha256": epoch_context.anchor.genesis_sha256,
                "root_key_sha256": sha256_hex(epoch_context.anchor.root_public_key),
            },
            "exact_epoch_histories_matched_twice": True,
            "epoch_current_at_observed_intervals": True,
            "live_revocation_verified": False,
            "runtime_activation": False,
        })
    if status_source is not None:
        report.update({
            "status_policy_sha256": status_source.policy.identity(),
            "status_assertion_sha256": [item.assertion_sha256 for item in status_observations],
            "fresh_active_status_assertions_matched_twice": True,
            "status_provider_assertion_authenticated": True,
            "continuous_validity_verified": False,
            "remote_service_status_enforcement_verified": False,
        })
    if client_identity is not None:
        report.update({
            "client_certificate_configured": True,
            "mutual_tls_peer_enforcement_verified": False,
            "server_leaf_sha256": client_identity.server_leaf_sha256,
            "server_leaf_pin_matched_twice": True,
            "remote_client_access_enforcement_verified": False,
        })
    return report
