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
CALLERS = ("custody", "verifier")
CALLER_FORMAT = "trustlog-provider-identity-separation/v2"


def caller_leaf(role, caller):
    if type(caller) is not str or caller not in CALLERS:
        raise preflight.PlanError("provider_manifest_caller_invalid")
    return role["client_leaf" if caller == "custody" else "verifier_client_leaf"]


def caller_role(role, caller):
    return {**{name: role[name] for name in FIELDS}, "client_leaf": caller_leaf(role, caller)}


def caller_pins(role):
    return tuple(caller_leaf(role, caller)["der_sha256"] for caller in CALLERS)


def authenticate_caller(raw, role):
    if type(raw) is not bytes or not 0 < len(raw) <= 65536:
        raise preflight.PlanError("provider_manifest_caller_invalid")
    digest = sha256(raw).hexdigest()
    for caller in CALLERS:
        expected = caller_leaf(role, caller)
        if digest == expected["der_sha256"]:
            require_peer_identity(raw, expected)
            return caller, digest
    raise preflight.PlanError("provider_manifest_caller_invalid")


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


def require_pem_identity(raw, expected):
    """Recompute all public identities from one bounded actual PEM certificate."""
    if (type(raw) is not bytes or not 0 < len(raw) <= 65536
            or _cert(raw) != expected):
        raise preflight.PlanError("provider_manifest_pem_identity_mismatch")


def require_peer_identity(raw, expected):
    """Verify DER and SPKI on the peer's actual certificate before application data."""
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 65536:
            raise ValueError("certificate")
        certificate = x509.load_der_x509_certificate(raw)
        if certificate.public_bytes(Encoding.DER) != raw:
            raise ValueError("encoding")
        spki = certificate.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        if (sha256(raw).hexdigest() != expected["der_sha256"]
                or sha256(spki).hexdigest() != expected["spki_sha256"]):
            raise ValueError("identity")
    except (ValueError, TypeError):
        raise preflight.PlanError("provider_manifest_peer_identity_mismatch") from None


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


def _require_manifest_pin(manifest_raw, expected_manifest_sha256):
    if (not preflight._digest(expected_manifest_sha256)
            or type(manifest_raw) is not bytes or not 0 < len(manifest_raw) <= 16384
            or sha256(manifest_raw).hexdigest() != expected_manifest_sha256):
        raise preflight.PlanError("provider_identity_manifest_pin_mismatch")


def validate_manifest(plan_raw, plan_sha256, manifest_raw, expected_manifest_sha256):
    """Validate the retained public manifest without access to other roles' files.

    No authority seal. The runtime consumer must compare its own actual
    material against the returned role, including at certificate load.
    """
    return _validate_manifest(plan_raw, plan_sha256, manifest_raw, expected_manifest_sha256,
                              caller_profile=False)


def validate_caller_manifest(plan_raw, plan_sha256, manifest_raw, expected_manifest_sha256):
    """Explicit v2 identity manifest: custody/verifier leaves per provider."""
    return _validate_manifest(plan_raw, plan_sha256, manifest_raw, expected_manifest_sha256,
                              caller_profile=True)


def _validate_manifest(plan_raw, plan_sha256, manifest_raw, expected_manifest_sha256, *, caller_profile):
    # validate_plan returns a diagnostic report, not the validated plan.
    # Parse the same immutable bytes only after the full pinned validation.
    preflight.validate_plan(plan_raw, plan_sha256)
    plan = json.loads(plan_raw)
    _require_manifest_pin(manifest_raw, expected_manifest_sha256)
    preflight._check_json_depth(manifest_raw)
    try:
        document = json.loads(manifest_raw, object_pairs_hook=preflight._unique,
                              parse_constant=preflight._constant)
        if (not preflight._shape(document, ("format", "plan_sha256", "roles"))
                or document["format"] != (CALLER_FORMAT if caller_profile
                                          else "trustlog-provider-identity-separation/v1")
                or document["plan_sha256"] != plan_sha256
                or preflight.canonical_plan(document) != manifest_raw):
            raise ValueError("manifest")
        roles = document["roles"]
        if not preflight._shape(roles, ROLES):
            raise ValueError("roles")
        for role in ROLES:
            fields = FIELDS + ("verifier_client_leaf",) if caller_profile and role != "custody" else FIELDS
            if not preflight._shape(roles[role], fields):
                raise ValueError("fields")
            for identity in roles[role].values():
                if (not preflight._shape(identity, ("der_sha256", "spki_sha256", "pem_sha256"))
                        or not all(preflight._digest(value) for value in identity.values())):
                    raise ValueError("digest")
    except (UnicodeError, ValueError, RecursionError):
        raise preflight.PlanError("provider_identity_manifest_invalid") from None
    # Separate public keys as well as certificates; reissuing a certificate
    # with an existing key does not create a separate TLS identity.
    for field in ("der_sha256", "spki_sha256"):
        values = [identity[field] for role in ROLES for identity in roles[role].values()]
        if len(set(values)) != len(values):
            raise preflight.PlanError("provider_identity_reused")
    custody = roles["custody"]
    pins = plan["pins"]
    for name in FIELDS:
        field = "pem_sha256" if name.endswith("_ca") else "der_sha256"
        if custody[name][field] != pins[name + "_sha256"]:
            raise preflight.PlanError("provider_identity_custody_plan_mismatch")
    # Return public identities only, no callbacks or authority seal.
    return roles


def require_separation(plan_raw, plan_sha256, manifest_raw, expected_manifest_sha256, materials):
    """Refuse reuse or substitution before binding any provider callbacks."""
    preflight.validate_plan(plan_raw, plan_sha256)
    _require_manifest_pin(manifest_raw, expected_manifest_sha256)
    actual = manifest_bytes(plan_sha256, materials)
    if actual != manifest_raw:
        raise preflight.PlanError("provider_identity_manifest_material_mismatch")
    return validate_manifest(plan_raw, plan_sha256, manifest_raw, expected_manifest_sha256)
