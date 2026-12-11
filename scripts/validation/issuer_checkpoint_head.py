"""ETR-06G signed checkpoint-head publication with an external head pin."""
from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re

from cryptography.exceptions import InvalidSignature

from scripts.validation.issuer_checkpoint_custody import (
    _MAX_RECORD_BYTES,
    _install_record,
    _read_record,
    _scope,
    load_checkpoint,
)
from veritas_os.policy.native_issuer_trust_epoch_store import (
    IssuerHistoryAnchor,
    IssuerHistoryCheckpoint,
    issuer_history_digest,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex

_DOMAIN = "veritas.issuer-checkpoint-head/v1"
_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class CheckpointHead:
    """Signed pointer fields for one successive publication."""

    sequence: int
    previous_head_sha256: str | None
    checkpoint_sha256: str
    issued_at: int
    expires_at: int

    def __post_init__(self) -> None:
        if (
            type(self.sequence) is not int or not 1 <= self.sequence <= 2**63 - 1
            or (
                self.previous_head_sha256 is not None if self.sequence == 1
                else not _is_digest(self.previous_head_sha256)
            )
            or not _is_digest(self.checkpoint_sha256)
            or type(self.issued_at) is not int or type(self.expires_at) is not int
            or not 0 <= self.issued_at < self.expires_at <= 2**63 - 1
        ):
            raise ValueError("ETR_CHECKPOINT_HEAD_INVALID")


def _is_digest(value: object) -> bool:
    return type(value) is str and bool(_SHA256.fullmatch(value))


def _payload(head: CheckpointHead, deployment_id: str, anchor: IssuerHistoryAnchor) -> dict:
    return {
        "domain": _DOMAIN,
        "deployment_id": deployment_id,
        "anchor_sha256": sha256_hex(canonical_json_dumps(asdict(anchor.genesis))),
        "head": asdict(head),
    }


def sign_checkpoint_head(
    head: CheckpointHead,
    *,
    expected_anchor: IssuerHistoryAnchor,
    deployment_id: str,
    custody_public_key: bytes,
    signer: Callable[[bytes], bytes],
) -> bytes:
    """Build a head statement and check the returned signature against the custody pin."""
    _scope(deployment_id, expected_anchor, custody_public_key)
    if type(head) is not CheckpointHead:
        raise ValueError("ETR_CHECKPOINT_HEAD_INVALID")
    payload = _payload(head, deployment_id, expected_anchor)
    signature = signer(canonical_json_dumps(payload).encode())
    if type(signature) is not bytes or len(signature) != 64:
        raise ValueError("ETR_CHECKPOINT_HEAD_SIGNATURE_INVALID")
    record = canonical_json_dumps({"payload": payload, "signature": signature.hex()}).encode()
    _verify(record, expected_anchor, deployment_id, custody_public_key)
    return record


def _verify(
    record: bytes, anchor: IssuerHistoryAnchor, deployment_id: str, public_key: bytes,
) -> CheckpointHead:
    key = _scope(deployment_id, anchor, public_key)
    if type(record) is not bytes or not 0 < len(record) <= _MAX_RECORD_BYTES:
        raise ValueError("ETR_CHECKPOINT_HEAD_INVALID")
    try:
        envelope = json.loads(record.decode("utf-8"))
        head = CheckpointHead(**envelope["payload"]["head"])
        signature = bytes.fromhex(envelope["signature"])
    except (TypeError, KeyError, ValueError, RecursionError):
        raise ValueError("ETR_CHECKPOINT_HEAD_INVALID") from None
    payload = _payload(head, deployment_id, anchor)
    if (
        len(signature) != 64
        or record != canonical_json_dumps({"payload": payload, "signature": signature.hex()}).encode()
    ):
        raise ValueError("ETR_CHECKPOINT_HEAD_INVALID")
    try:
        key.verify(signature, canonical_json_dumps(payload).encode())
    except InvalidSignature:
        raise ValueError("ETR_CHECKPOINT_HEAD_SIGNATURE_INVALID") from None
    return head


def _require_fresh(head: CheckpointHead, now: int, max_age_seconds: int) -> None:
    if (
        type(now) is not int or type(max_age_seconds) is not int or max_age_seconds <= 0
        or not head.issued_at <= now < head.expires_at
        or now - head.issued_at >= max_age_seconds
    ):
        raise ValueError("ETR_CHECKPOINT_HEAD_NOT_CURRENT")


def _head_path(directory: Path, deployment_id: str, anchor: IssuerHistoryAnchor, sequence: int) -> Path:
    scope = sha256_hex(canonical_json_dumps([deployment_id, anchor.genesis.root_id]))
    return directory / f"issuer-head-{scope}-{sequence}.json"


def _load_head(
    directory: Path, sequence: int, digest: str, *,
    expected_anchor: IssuerHistoryAnchor, deployment_id: str, custody_public_key: bytes,
) -> CheckpointHead:
    _scope(deployment_id, expected_anchor, custody_public_key)
    if type(sequence) is not int or not 1 <= sequence <= 2**63 - 1 or not _is_digest(digest):
        raise ValueError("ETR_CHECKPOINT_HEAD_PIN_REQUIRED")
    record = _read_record(_head_path(directory, deployment_id, expected_anchor, sequence))
    if sha256_hex(record) != digest:
        raise ValueError("ETR_CHECKPOINT_HEAD_DIGEST_MISMATCH")
    head = _verify(record, expected_anchor, deployment_id, custody_public_key)
    if head.sequence != sequence:
        raise ValueError("ETR_CHECKPOINT_HEAD_SEQUENCE_MISMATCH")
    return head


def publish_checkpoint_head(
    directory: Path, record: bytes, *,
    expected_anchor: IssuerHistoryAnchor, deployment_id: str, custody_public_key: bytes,
    expected_previous_head_sha256: str | None, history: list,
    now: int, max_age_seconds: int,
) -> str:
    """Install exactly one successor to the externally pinned predecessor."""
    scope = {
        "expected_anchor": expected_anchor, "deployment_id": deployment_id,
        "custody_public_key": custody_public_key,
    }
    head = _verify(record, expected_anchor, deployment_id, custody_public_key)
    _require_fresh(head, now, max_age_seconds)
    if head.previous_head_sha256 != expected_previous_head_sha256:
        raise ValueError("ETR_CHECKPOINT_HEAD_PREDECESSOR_MISMATCH")
    current = load_checkpoint(directory, expected_record_sha256=head.checkpoint_sha256, **scope)
    if head.sequence > 1:
        previous = _load_head(directory, head.sequence - 1, head.previous_head_sha256, **scope)
        baseline = load_checkpoint(directory, expected_record_sha256=previous.checkpoint_sha256, **scope)
        if head.issued_at <= previous.issued_at or current.epoch < baseline.epoch:
            raise ValueError("ETR_CHECKPOINT_HEAD_ROLLBACK")
        if current.epoch == baseline.epoch:
            if current != baseline:
                raise ValueError("ETR_CHECKPOINT_HEAD_HISTORY_CONFLICT")
        else:
            rows = deepcopy(history)
            if (
                type(rows) is not list or len(rows) != current.epoch
                or issuer_history_digest(expected_anchor, rows) != current.history_digest
                or issuer_history_digest(expected_anchor, rows[:baseline.epoch]) != baseline.history_digest
            ):
                raise ValueError("ETR_CHECKPOINT_HEAD_HISTORY_CONFLICT")
    _install_record(directory, _head_path(directory, deployment_id, expected_anchor, head.sequence), record)
    return sha256_hex(record)


def load_current_checkpoint(
    directory: Path, *,
    expected_sequence: int, expected_head_sha256: str,
    expected_anchor: IssuerHistoryAnchor, deployment_id: str, custody_public_key: bytes,
    now: int, max_age_seconds: int,
) -> IssuerHistoryCheckpoint:
    """Resolve a current, independently pinned head without granting authority."""
    scope = {
        "expected_anchor": expected_anchor, "deployment_id": deployment_id,
        "custody_public_key": custody_public_key,
    }
    head = _load_head(directory, expected_sequence, expected_head_sha256, **scope)
    _require_fresh(head, now, max_age_seconds)
    return load_checkpoint(directory, expected_record_sha256=head.checkpoint_sha256, **scope)
