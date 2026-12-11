"""ETR-06F offline issuance and directory custody for issuer checkpoints."""
from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veritas_os.policy.native_issuer_trust_epoch import IssuerTrustEpoch
from veritas_os.policy.native_issuer_trust_epoch_store import (
    IssuerHistoryAnchor,
    IssuerHistoryCheckpoint,
    _require_history_integrity,
    issuer_history_digest,
)
from veritas_os.security.hash import canonical_json_dumps, sha256_hex

_DOMAIN = "veritas.issuer-checkpoint-custody/v1"
_MAX_RECORD_BYTES = 4096


def _scope(deployment_id: str, anchor: IssuerHistoryAnchor, public_key: bytes) -> Ed25519PublicKey:
    if (
        type(deployment_id) is not str
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", deployment_id)
        or type(anchor) is not IssuerHistoryAnchor
        or type(public_key) is not bytes
        or len(public_key) != 32
        or public_key == anchor.rotation_public_key
    ):
        raise ValueError("ETR_CHECKPOINT_CUSTODY_SCOPE_INVALID")
    return Ed25519PublicKey.from_public_bytes(public_key)


def _payload(
    deployment_id: str, anchor: IssuerHistoryAnchor, checkpoint: IssuerHistoryCheckpoint,
) -> dict:
    return {
        "domain": _DOMAIN,
        "deployment_id": deployment_id,
        "anchor_sha256": sha256_hex(canonical_json_dumps(asdict(anchor.genesis))),
        "checkpoint": asdict(checkpoint),
    }


def issue_checkpoint(
    current: IssuerTrustEpoch,
    history: list,
    *,
    expected_anchor: IssuerHistoryAnchor,
    deployment_id: str,
    signer: Callable[[bytes], bytes],
    custody_public_key: bytes,
) -> bytes:
    """Sign a checkpoint from an independently supplied, authorized history export."""
    key = _scope(deployment_id, expected_anchor, custody_public_key)
    if type(current) is not IssuerTrustEpoch:
        raise ValueError("ETR_CHECKPOINT_CUSTODY_ROOT_INVALID")
    rows = deepcopy(history)
    _require_history_integrity(current, rows, expected_anchor)
    checkpoint = IssuerHistoryCheckpoint(
        current.root_id, current.epoch, issuer_history_digest(expected_anchor, rows),
    )
    payload = _payload(deployment_id, expected_anchor, checkpoint)
    message = canonical_json_dumps(payload).encode()
    signature = signer(message)
    if type(signature) is not bytes or len(signature) != 64:
        raise ValueError("ETR_CHECKPOINT_CUSTODY_SIGNATURE_INVALID")
    try:
        key.verify(signature, message)
    except InvalidSignature:
        raise ValueError("ETR_CHECKPOINT_CUSTODY_SIGNATURE_INVALID") from None
    return canonical_json_dumps({"payload": payload, "signature": signature.hex()}).encode()


def _verify_record(
    record: bytes, *, expected_anchor: IssuerHistoryAnchor,
    deployment_id: str, custody_public_key: bytes,
) -> IssuerHistoryCheckpoint:
    key = _scope(deployment_id, expected_anchor, custody_public_key)
    if type(record) is not bytes or not 0 < len(record) <= _MAX_RECORD_BYTES:
        raise ValueError("ETR_CHECKPOINT_CUSTODY_RECORD_INVALID")
    try:
        envelope = json.loads(record.decode("utf-8"))
        checkpoint = IssuerHistoryCheckpoint(**envelope["payload"]["checkpoint"])
        signature = bytes.fromhex(envelope["signature"])
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("ETR_CHECKPOINT_CUSTODY_RECORD_INVALID") from None
    payload = _payload(deployment_id, expected_anchor, checkpoint)
    if (
        checkpoint.root_id != expected_anchor.genesis.root_id
        or len(signature) != 64
        or record != canonical_json_dumps({"payload": payload, "signature": signature.hex()}).encode()
    ):
        raise ValueError("ETR_CHECKPOINT_CUSTODY_RECORD_INVALID")
    try:
        key.verify(signature, canonical_json_dumps(payload).encode())
    except InvalidSignature:
        raise ValueError("ETR_CHECKPOINT_CUSTODY_SIGNATURE_INVALID") from None
    return checkpoint


def _read_record(path: Path) -> bytes:
    with path.open("rb") as stream:
        return stream.read(_MAX_RECORD_BYTES + 1)


def publish_checkpoint(
    directory: Path, record: bytes, *, expected_anchor: IssuerHistoryAnchor,
    deployment_id: str, custody_public_key: bytes,
) -> str:
    """Add an authenticated immutable-by-API object to a trusted custody directory."""
    _verify_record(
        record, expected_anchor=expected_anchor,
        deployment_id=deployment_id, custody_public_key=custody_public_key,
    )
    digest = sha256_hex(record)
    _install_record(directory, directory / f"{digest}.json", record)
    return digest


def _install_record(directory: Path, target: Path, record: bytes) -> None:
    """Install a complete record once and sync its directory."""
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=directory, prefix=".issuer-checkpoint-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(record)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, target)
        except FileExistsError:
            if _read_record(target) != record:
                raise ValueError("ETR_CHECKPOINT_CUSTODY_OBJECT_CONFLICT") from None
    finally:
        if temporary is not None:
            temporary.unlink()
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def load_checkpoint(
    directory: Path, *, expected_record_sha256: str, expected_anchor: IssuerHistoryAnchor,
    deployment_id: str, custody_public_key: bytes,
) -> IssuerHistoryCheckpoint:
    """Load exactly the independently pinned object and verify its scope and signature."""
    if (
        type(expected_record_sha256) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", expected_record_sha256)
    ):
        raise ValueError("ETR_CHECKPOINT_CUSTODY_PIN_REQUIRED")
    record = _read_record(directory / f"{expected_record_sha256}.json")
    if sha256_hex(record) != expected_record_sha256:
        raise ValueError("ETR_CHECKPOINT_CUSTODY_DIGEST_MISMATCH")
    return _verify_record(
        record, expected_anchor=expected_anchor,
        deployment_id=deployment_id, custody_public_key=custody_public_key,
    )
