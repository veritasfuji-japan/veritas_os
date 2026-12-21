"""Bind synthetic rehearsal public configuration to external plan pins.

This is an admission boundary, not runtime attestation. TLS leaf pins use
single-certificate DER, CA pins use exact ASCII PEM, and policy pins use
existing canonical identity methods. No endpoint discovery or authority.
"""
from contextlib import contextmanager
import json
from hashlib import sha256
from pathlib import Path
import os
import hmac
import re
import base64
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
import ssl
from tempfile import TemporaryDirectory
from dataclasses import replace

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_cross_host_local_measurement_v1 as local
from scripts.validation import trustlog_measured_role_inputs_v1 as inputs
from scripts.validation import trustlog_measured_tls_identity_v1 as private
from veritas_os.audit.authenticated_epoch_observation import EpochStatusSource
from veritas_os.audit.custody_tls_access import CustodyClientAccess, CustodyClientIdentity
from veritas_os.audit.durable_head_history import CustodyScope, HistoryPin
from veritas_os.audit.operational_epoch_observation import OperationalEpochContext
from veritas_os.audit.signed_clock_observation import SignedClockPolicy
from veritas_os.audit.trust_epoch_pins import TrustEpochAnchor


def _digest(raw):
    return sha256(raw).hexdigest()


def _require(actual, expected, name):
    if actual != expected:
        raise preflight.PlanError("public_config_mismatch:" + name)


def _leaf(raw):
    try:
        text = raw.decode("ascii")
        match = re.fullmatch(
            r"-----BEGIN CERTIFICATE-----\r?\n([A-Za-z0-9+/=\r\n]+)"
            r"-----END CERTIFICATE-----\r?\n?", text)
        if match is None:
            raise ValueError("single certificate required")
        der = base64.b64decode("".join(match[1].splitlines()), validate=True)
        if x509.load_der_x509_certificate(der).public_bytes(Encoding.DER) != der:
            raise ValueError("certificate encoding mismatch")
        return _digest(der)
    except (ValueError, UnicodeError):
        raise preflight.PlanError("public_config_certificate_invalid") from None


def _ca(value):
    if type(value) is not str or not 0 < len(value) <= 65536:
        raise preflight.PlanError("public_config_ca_invalid")
    try:
        return _digest(value.encode("ascii"))
    except UnicodeError:
        raise preflight.PlanError("public_config_ca_invalid") from None


def require_configuration(plan_raw, expected_sha256, role, configuration):
    """Check actual immutable configuration objects, without opening sockets."""
    preflight.validate_plan(plan_raw, expected_sha256)
    plan = json.loads(plan_raw)
    if role not in ("verifier", "custody") or type(configuration) is not dict:
        raise preflight.PlanError("public_config_shape_invalid")
    args = dict(configuration)
    scope = args.get("custody_scope" if role == "verifier" else "scope")
    pin = args.get("expected_pin" if role == "verifier" else "expected_head")
    epoch = args.get("epoch_context")
    clock = args.get("clock_policy")
    status = args.get("status_source")
    witness = args.get("trusted_witness_key")
    if (type(scope) is not CustodyScope or type(pin) is not HistoryPin
            or type(epoch) is not OperationalEpochContext
            or type(epoch.anchor) is not TrustEpochAnchor
            or type(clock) is not SignedClockPolicy
            or type(status) is not EpochStatusSource
            or type(witness) is not bytes or len(witness) != 32):
        raise preflight.PlanError("public_config_shape_invalid")
    anchor = epoch.anchor
    for name, key in (("root", anchor.root_public_key), ("custody", scope.public_key),
                      ("witness", witness), ("clock", clock.public_key),
                      ("status", status.policy.public_key)):
        _require(_digest(key), plan["key_sha256"][name], name)
    for obj in (scope, anchor):
        for name in ("deployment_id", "ledger_id"):
            _require(getattr(obj, name), plan[name], name)
    _require(pin.sequence, plan["sequence"], "sequence")
    _require(anchor.expected_epoch, plan["epoch"], "epoch")
    pins = plan["pins"]
    for name, value in (
        ("receipt_sha256", pin.receipt_sha256),
        ("transition_sha256", pin.transition_sha256),
        ("genesis_sha256", anchor.genesis_sha256),
        ("epoch_sha256", anchor.expected_sha256),
        ("clock_policy_sha256", clock.identity()),
        ("status_policy_sha256", status.policy.identity()),
    ):
        _require(value, pins[name], name)
    if role == "verifier":
        identity = args.get("client_identity")
        if type(identity) is not CustodyClientIdentity:
            raise preflight.PlanError("public_config_shape_invalid")
        _require(identity.server_leaf_sha256, pins["server_leaf_sha256"], "server_leaf_sha256")
        _require(_ca(args.get("ca_pem")), pins["server_ca_sha256"], "server_ca_sha256")
        # Only the operator-configured loopback tunnel is supported here.
        _require(args.get("hostname"), "localhost", "hostname")
    else:
        access = args.get("client_access")
        if type(access) is not CustodyClientAccess:
            raise preflight.PlanError("public_config_shape_invalid")
        _require(access.allowed_client_sha256, (pins["client_leaf_sha256"],), "client_leaf_sha256")
        _require(_ca(access.client_ca_pem), pins["client_ca_sha256"], "client_ca_sha256")
    return args


@contextmanager
def bound_configuration(plan_raw, expected_sha256, role, configuration):
    """Stage the checked local TLS certificate and matching key for use.

    Hold private copies throughout the existing operation; no original TLS
    path is reopened by that operation. Exact key matching is checked by
    OpenSSL. Private key bytes are never hashed for evidence or emitted.
    """
    args = require_configuration(plan_raw, expected_sha256, role, configuration)
    pins = json.loads(plan_raw)["pins"]
    if role == "verifier":
        identity = args["client_identity"]
        cert_path, key_path = identity.cert_path, identity.key_path
        leaf_name = "client_leaf_sha256"
    else:
        cert_path, key_path = args.get("cert_path"), args.get("tls_key_path")
        leaf_name = "server_leaf_sha256"
    try:
        cert_id, cert = private._capture(cert_path)
        key_id, key = private._capture(key_path)
        if cert_id[:2] == key_id[:2]:
            raise preflight.PlanError("public_config_tls_alias")
        _require(_leaf(cert), pins[leaf_name], leaf_name)
        with TemporaryDirectory(prefix="veritas-role-tls-") as folder:
            base = Path(folder)
            private._require_private(base, directory=True)
            cert_copy, key_copy = base / "cert.pem", base / "key.pem"
            for path, raw in ((cert_copy, cert), (key_copy, key)):
                private._write_private(path, raw)
                private._require_private(path)
            identities = {path: local._identity(path.lstat())
                          for path in (cert_copy, key_copy)}
            base_identity = (base.stat().st_dev, base.stat().st_ino)

            def recheck():
                private._require_private(base, directory=True)
                info = base.lstat()
                if (info.st_dev, info.st_ino) != base_identity:
                    raise preflight.PlanError("public_config_tls_staged_changed")
                for path, expected in ((cert_copy, cert), (key_copy, key)):
                    private._require_private(path)
                    actual_identity, actual = private._capture(path)
                    if (actual_identity != identities[path]
                            or not hmac.compare_digest(actual, expected)):
                        raise preflight.PlanError("public_config_tls_staged_changed")

            recheck()
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT if role == "verifier"
                                     else ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(cert_copy, key_copy, password=lambda: b"")
            if role == "verifier":
                args["client_identity"] = replace(identity, cert_path=cert_copy, key_path=key_copy)
            else:
                args.update(cert_path=cert_copy, tls_key_path=key_copy)
            recheck()
            try:
                yield args
            finally:
                recheck()
        try:
            base.lstat()
        except FileNotFoundError:
            pass
        else:
            raise preflight.PlanError("public_config_cleanup_incomplete")
    except OSError:
        raise preflight.PlanError("public_config_tls_unavailable") from None


def verify_bound_configuration(plan_raw, expected_sha256, repo, directory, configuration):
    with bound_configuration(plan_raw, expected_sha256, "verifier", configuration) as args:
        result = inputs.verify_measured_inputs(plan_raw, expected_sha256, repo, directory, args)
    return result


@contextmanager
def open_bound_custody(plan_raw, expected_sha256, repo, directory, configuration):
    with bound_configuration(plan_raw, expected_sha256, "custody", configuration) as args:
        with inputs.open_measured_custody(plan_raw, expected_sha256, repo, directory, args) as server:
            yield server
