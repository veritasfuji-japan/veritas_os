"""Separate synthetic TLS identities across custody, clock and status.

A separately retained manifest binds public certificate identities to the
exact rehearsal plan. No independent management or runtime attestation.
"""
from hashlib import sha256
import json
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_measured_public_config_v1 as measured
from scripts.validation import trustlog_measured_tls_identity_v1 as private
from veritas_os.audit.custody_tls_access import CustodyClientAccess, CustodyClientIdentity

ROLES = ("custody", "clock", "status")
FIELDS = ("server_ca", "server_leaf", "client_ca", "client_leaf")


@dataclass(frozen=True)
class RoleTLS:
    server_ca: str
    cert_path: Path
    key_path: Path
    access: CustodyClientAccess
    client: CustodyClientIdentity


def _cert(raw):
    digest = measured._leaf(raw)
    certificate = x509.load_pem_x509_certificate(raw)
    spki = certificate.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return {"der_sha256": digest, "spki_sha256": sha256(spki).hexdigest(),
            "pem_sha256": sha256(raw).hexdigest()}


def role_identity(material):
    if (type(material) is not RoleTLS or type(material.access) is not CustodyClientAccess
            or type(material.client) is not CustodyClientIdentity):
        raise preflight.PlanError("provider_role_material_invalid")
    try:
        _, server = private._capture(material.cert_path)
        _, client = private._capture(material.client.cert_path)
        result = {"server_ca": _cert(material.server_ca.encode("ascii")),
                  "server_leaf": _cert(server),
                  "client_ca": _cert(material.access.client_ca_pem.encode("ascii")),
                  "client_leaf": _cert(client)}
    except (OSError, UnicodeError, AttributeError, TypeError):
        raise preflight.PlanError("provider_role_material_unavailable") from None
    if (material.client.server_leaf_sha256 != result["server_leaf"]["der_sha256"]
            or material.access.allowed_client_sha256 != (result["client_leaf"]["der_sha256"],)):
        raise preflight.PlanError("provider_role_peer_pin_mismatch")
    return result


def manifest_bytes(plan_sha256, materials):
    """Build candidate bytes for provisioning; not approval or admission."""
    if type(materials) is not dict or set(materials) != set(ROLES):
        raise preflight.PlanError("provider_role_set_invalid")
    return preflight.canonical_plan({
        "format": "trustlog-provider-identity-separation/v1",
        "plan_sha256": plan_sha256,
        "roles": {role: role_identity(materials[role]) for role in ROLES},
    })


def require_separation(plan_raw, plan_sha256, manifest_raw, expected_manifest_sha256, materials):
    """Refuse reuse or substitution before binding any provider callbacks."""
    preflight.validate_plan(plan_raw, plan_sha256)
    if (not preflight._digest(expected_manifest_sha256)
            or type(manifest_raw) is not bytes or not 0 < len(manifest_raw) <= 16384
            or sha256(manifest_raw).hexdigest() != expected_manifest_sha256):
        raise preflight.PlanError("provider_identity_manifest_pin_mismatch")
    actual = manifest_bytes(plan_sha256, materials)
    if actual != manifest_raw:
        raise preflight.PlanError("provider_identity_manifest_material_mismatch")
    roles = json.loads(actual)["roles"]
    # Separate public keys as well as certificates; reissuing a certificate
    # with an existing key does not create a separate TLS identity.
    for field in ("der_sha256", "spki_sha256"):
        values = [roles[role][name][field] for role in ROLES for name in FIELDS]
        if len(set(values)) != len(values):
            raise preflight.PlanError("provider_identity_reused")
    custody = roles["custody"]
    pins = json.loads(plan_raw)["pins"]
    for name in FIELDS:
        field = "pem_sha256" if name.endswith("_ca") else "der_sha256"
        if custody[name][field] != pins[name + "_sha256"]:
            raise preflight.PlanError("provider_identity_custody_plan_mismatch")
    # Return public identities only, no callbacks or authority seal.
    return roles
