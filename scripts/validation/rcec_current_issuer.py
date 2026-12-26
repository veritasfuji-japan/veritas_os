"""RCEC-06C3B: offline mandatory issuer-history/head comparison, always HOLD.

Reuse the ETR verification-only seams on raw supplied records. No directory
loader, DB, signer, network, runtime activation or permission. Issuance state,
current expected state, head pin, clock bounds and concrete trust are
deployment-owned inputs; this does not establish their independent origin,
actual acquisition, current native signature validity or a revocation fence.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hmac
import json
import re
from typing import NoReturn

from scripts.validation.issuer_checkpoint_custody import _verify_record
from scripts.validation.issuer_checkpoint_head import _verify as _verify_head
from veritas_os.policy.live_adapter_bind_authorization_contracts import BindAuthorizationTrustInputs
from veritas_os.policy.native_issuer_trust_anchor import (
    issuer_key_fingerprints, require_pinned_issuer_trust,
)
from veritas_os.policy.native_issuer_trust_epoch import IssuerTrustEpoch
from veritas_os.policy.native_issuer_trust_epoch_store import (
    IssuerHistoryAnchor, IssuerHistoryCheckpoint, _require_history_integrity,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex

_MAX_HISTORY = 2 * 1024 * 1024
_MAX_EPOCH = 4096
_MAX_RECORD = 4096
_MAX_AGE = 300  # Fixture policy; no deployment SLA.
_UNIX = datetime(1970, 1, 1, tzinfo=timezone.utc)


class RCECCurrentIssuerError(ValueError):
    """Sanitized current issuer comparison refusal."""


@dataclass(frozen=True)
class RCECCurrentIssuerPins:
    deployment_id: str
    issuance_epoch: IssuerTrustEpoch
    expected_current_epoch: IssuerTrustEpoch
    anchor: IssuerHistoryAnchor
    checkpoint: IssuerHistoryCheckpoint
    custody_public_key: bytes
    head_sequence: int
    head_sha256: str
    checkpoint_sha256: str
    issuer_signing_key_id: str
    issuer_signing_key_sha256: str
    max_head_age_seconds: int


@dataclass(frozen=True)
class RCECCurrentIssuerObservation:
    """Diagnostic comparison only; not a verified epoch or a trust object."""
    root_id: str
    epoch: int
    head_sha256: str
    history_digest: str
    disposition: str = "CURRENT_ISSUER_COMPARISON_MATCH_ONLY"


class RCECCurrentIssuerHold(RCECCurrentIssuerError):
    def __init__(self, observation: RCECCurrentIssuerObservation):
        self.observation = observation
        super().__init__("RCEC_CURRENT_ISSUER_MATCH_HOLD")


def _hash(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _id(value):
    return type(value) is str and re.fullmatch(r"[!-~]{1,512}", value) is not None


def _utc(value):
    if type(value) is not datetime or value.utcoffset() != timedelta(0):
        raise ValueError("UTC")
    return value.astimezone(timezone.utc)


def _seconds_us(value):
    delta = _utc(value) - _UNIX
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def _epoch(value):
    if type(value) is not IssuerTrustEpoch:
        raise ValueError("epoch required")
    checked = replace(value)
    if checked.revoked or not checked.issuer_key_fingerprints or checked.epoch > _MAX_EPOCH:
        raise ValueError("active keyed epoch required")
    return checked


def _exact_record(raw, expected):
    if (type(raw) is not bytes or not 0 < len(raw) <= _MAX_RECORD
            or not _hash(expected) or not hmac.compare_digest(sha256_hex(raw), expected)):
        raise ValueError("record pin")


def _history(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX_HISTORY:
        raise ValueError("history bounds")
    rows = json.loads(raw.decode("utf-8"))
    if type(rows) is not list or not 0 < len(rows) <= _MAX_EPOCH:
        raise ValueError("history rows")
    for row in rows:
        if type(row) is not list or len(row) != 6:
            raise ValueError("history row")
        epoch, prior, digest, op, sig, keys = row
        if (type(epoch) is not int or not 1 <= epoch <= _MAX_EPOCH
                or (prior is not None and not _hash(prior)) or not _hash(digest)
                or type(op) is not str or op not in ("GENESIS", "ROTATE", "REVOKE")
                or (sig is not None and (type(sig) is not str
                    or re.fullmatch(r"[0-9a-f]{128}", sig) is None))
                or type(keys) is not list or not 0 < len(keys) <= 64
                or any(not _hash(key) for key in keys)):
            raise ValueError("history row shape")
    if canonical_json_dumps(rows).encode("utf-8") != raw:
        raise ValueError("history canonical encoding")
    return rows


def rehearse_current_issuer_comparison(
    *, observed_epoch: IssuerTrustEpoch, history_bytes: bytes,
    head_record: bytes, checkpoint_record: bytes, trust: BindAuthorizationTrustInputs,
    acquired_at: datetime, current_lower: datetime, current_upper: datetime,
    pins: RCECCurrentIssuerPins,
) -> NoReturn:
    """Require exact active keyed epoch, authenticated history and fresh pinned head.

    The initial policy refuses any epoch/key/trust change since issuance.
    Clock bounds must come from the later full 06C1 transcript; this function
    checks supplied bounds only. The ETR head proves its signed content, not
    that no newer head exists. Independent latest-head administration remains
    required; no writer, signer, fence or reusable proof returned.
    """
    try:
        if type(pins) is not RCECCurrentIssuerPins:
            raise ValueError("pins")
        issued = _epoch(pins.issuance_epoch)
        expected = _epoch(pins.expected_current_epoch)
        observed = _epoch(observed_epoch)
        if issued != expected or observed != expected:
            raise ValueError("epoch mismatch")
        if type(pins.anchor) is not IssuerHistoryAnchor:
            raise ValueError("anchor")
        anchor = IssuerHistoryAnchor(_epoch(pins.anchor.genesis), pins.anchor.rotation_public_key)
        if type(pins.checkpoint) is not IssuerHistoryCheckpoint:
            raise ValueError("checkpoint")
        checkpoint = replace(pins.checkpoint)
        if (anchor.genesis.root_id != expected.root_id
                or checkpoint.root_id != expected.root_id or checkpoint.epoch != expected.epoch):
            raise ValueError("root/checkpoint")
        if (not _id(pins.issuer_signing_key_id) or not _hash(pins.issuer_signing_key_sha256)
                or type(pins.head_sequence) is not int or not 1 <= pins.head_sequence <= 2**63-1
                or type(pins.max_head_age_seconds) is not int
                or not 1 <= pins.max_head_age_seconds <= _MAX_AGE
                or type(pins.custody_public_key) is not bytes or len(pins.custody_public_key) != 32
                or sha256_hex(pins.custody_public_key) in expected.issuer_key_fingerprints
                or expected.rotation_key_digest in expected.issuer_key_fingerprints):
            raise ValueError("pin scope")
    except Exception:
        raise RCECCurrentIssuerError("RCEC_CURRENT_ISSUER_PIN_OR_EPOCH_INVALID") from None

    try:
        if type(trust) is not BindAuthorizationTrustInputs:
            raise ValueError("trust required")
        snapshot = require_pinned_issuer_trust(trust, expected_digest=expected.trust_digest)
        keys = issuer_key_fingerprints(snapshot)
        verifier = snapshot.authorization_issuer_signature_verifier
        if (keys != expected.issuer_key_fingerprints
                or pins.issuer_signing_key_id not in verifier.trusted_public_keys
                or sha256_hex(verifier.trusted_public_keys[pins.issuer_signing_key_id])
                != pins.issuer_signing_key_sha256):
            raise ValueError("key mismatch")
    except Exception:
        raise RCECCurrentIssuerError("RCEC_CURRENT_ISSUER_TRUST_INVALID") from None

    try:
        _exact_record(head_record, pins.head_sha256)
        _exact_record(checkpoint_record, pins.checkpoint_sha256)
        head = _verify_head(head_record, anchor, pins.deployment_id, pins.custody_public_key)
        if head.sequence != pins.head_sequence or head.checkpoint_sha256 != pins.checkpoint_sha256:
            raise ValueError("head binding")
        received = _verify_record(
            checkpoint_record, expected_anchor=anchor,
            deployment_id=pins.deployment_id, custody_public_key=pins.custody_public_key,
        )
        if received != checkpoint:
            raise ValueError("checkpoint binding")
        rows = _history(history_bytes)
        _require_history_integrity(observed, rows, anchor, checkpoint)
    except Exception:
        raise RCECCurrentIssuerError("RCEC_CURRENT_ISSUER_HISTORY_INVALID") from None

    try:
        acquired, lower, upper = map(_seconds_us, (acquired_at, current_lower, current_upper))
        if not (
            0 <= head.issued_at * 1_000_000 <= lower <= acquired <= upper
            < head.expires_at * 1_000_000
            and upper - head.issued_at * 1_000_000 < pins.max_head_age_seconds * 1_000_000
        ):
            raise ValueError("head time")
    except Exception:
        raise RCECCurrentIssuerError("RCEC_CURRENT_ISSUER_HEAD_TIME_INVALID") from None

    raise RCECCurrentIssuerHold(RCECCurrentIssuerObservation(
        observed.root_id, observed.epoch, pins.head_sha256, checkpoint.history_digest,
    ))
