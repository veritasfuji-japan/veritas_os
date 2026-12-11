"""Sign and verify a disposable Keycloak receipt without database access here."""

import json
import os
from pathlib import Path
from typing import NamedTuple

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


class ReceiptContext(NamedTuple):
    """The exact fixture operation and run expected by the offline reviewer."""

    tested_sha: str
    operation_id: str
    user_id: str
    role_id: str
    authorization_id: str
    authorization_hash: str


def receipt_statement(context: ReceiptContext) -> bytes:
    """Encode the exact verified observation in the fixture signature domain."""
    return json.dumps({
        "domain": "veritas.keycloak-fixture-effect-receipt/v3",
        "committed_role_mappings": 1,
        "committed_effect_receipts": 1,
        "committed_native_consumptions": 1,
        **context._asdict(),
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")


def verify_receipt(
    statement: bytes, signature: bytes, pinned_public_key: bytes, expected: ReceiptContext,
) -> None:
    """Require a trusted signature and an exact match for the expected context."""
    Ed25519PublicKey.from_public_bytes(pinned_public_key).verify(signature, statement)
    if statement != receipt_statement(expected):
        raise ValueError("signed fixture receipt does not match the expected context")


def main() -> None:
    """Verify the exported files and exercise tampering and pin substitution checks."""
    directory = Path(os.environ["ETR07_CUSTODY_DIR"])
    expected = ReceiptContext(**json.loads((directory / "expected.json").read_text(encoding="utf-8")))
    pinned_key = (directory / "public-key.bin").read_bytes()
    statement = (directory / "receipt.json").read_bytes()
    signature = (directory / "receipt.sig").read_bytes()
    verify_receipt(statement, signature, pinned_key, expected)
    for candidate, key in (
        (statement + b" ", pinned_key),
        (statement, Ed25519PrivateKey.generate().public_key().public_bytes_raw()),
    ):
        try:
            verify_receipt(candidate, signature, key, expected)
        except InvalidSignature:
            continue
        raise AssertionError("offline verifier accepted tampering or a substituted key")

    for context in (
        expected._replace(operation_id="00000000-0000-0000-0000-000000000000"),
        expected._replace(authorization_hash="0" * 64),
    ):
        try:
            verify_receipt(statement, signature, pinned_key, context)
        except ValueError:
            continue
        raise AssertionError("offline verifier accepted a mismatched operation or authorization")

    (directory / "offline-verification.json").write_text(json.dumps({
        "verified": True,
        "tampering_rejected": True,
        "substituted_key_rejected": True,
        "mismatched_operation_rejected": True,
        "mismatched_authorization_rejected": True,
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
