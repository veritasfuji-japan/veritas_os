"""Minimal native v2 issuer signature check for the disposable provider fixture."""

from base64 import b64decode
from binascii import Error as Base64Error
from datetime import datetime
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


def verify_provider_signature(
    artifact_json: str, public_key: bytes, expected_id: str, expected_hash: str,
    expected_endpoint: str, expected_reference: str, provider_now: str,
) -> str:
    """Verify signed bytes, pinned operation and validity at the mutation boundary."""
    try:
        artifact = json.loads(artifact_json)
        signature = b64decode(artifact.pop("authorization_signature"), altchars=b"-_", validate=True)
        payload = json.dumps(
            {"domain": "VERITAS:live-adapter-bind-authorization:v2:", "artifact": artifact},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, payload)
    except (InvalidSignature, ValueError, TypeError, KeyError, AttributeError, Base64Error):
        return "INVALID_SIGNATURE"

    try:
        intent = artifact["execution_intent"]
        references = [
            value for value in intent["evidence_refs"]
            if isinstance(value, str) and value.startswith("keycloak-client-role-grant:v1:sha256:")
        ]
        if (
            artifact["format_version"] != "native-live-adapter-bind-authorization/v2"
            or artifact["artifact_version"] != "v2"
            or artifact["artifact_type"] != "live_adapter_bind_authorization"
            or artifact["authorization_id"] != expected_id
            or artifact["authorization_hash"] != expected_hash
            or artifact["single_use"] is not True
            or intent["intended_action"] != "keycloak.client-role.grant.v1"
            or intent["target_resource"] != expected_endpoint
            or references != [expected_reference]
        ):
            return "BINDING_MISMATCH"
        start = datetime.fromisoformat(artifact["valid_from"])
        end = datetime.fromisoformat(artifact["valid_until"])
        if not start <= datetime.fromisoformat(provider_now) < end:
            return "OUTSIDE_WINDOW"
    except (ValueError, TypeError, KeyError):
        return "BINDING_MISMATCH"
    return "VERIFIED"
