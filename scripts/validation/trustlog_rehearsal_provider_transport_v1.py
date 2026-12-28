"""Synthetic rehearsal provider client: explicit loopback TLS, no authority.

The operator provisions the authenticated tunnel and provider endpoint.
Transport returns untrusted artifact bytes; existing signature observers
must verify them. No remote provisioning, listener, retry or cached result.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import socket
import ssl
from threading import Lock
from time import monotonic

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_cross_host_local_measurement_v1 as local
from scripts.validation import trustlog_measured_tls_identity_v1 as measured_tls
from scripts.validation import trustlog_provider_identity_separation_v1 as separation
from veritas_os.audit.custody_transport_deadline import ConnectionDeadline
from veritas_os.audit.signed_clock_observation import SignedClockPolicy
from veritas_os.audit.signed_epoch_status import EpochStatusPolicy

MAX_ARTIFACT = 4096
MAX_REQUEST = 1024
AGREED_REQUEST = "trustlog-rehearsal-provider-request/v2"
CALLER_REQUEST = "trustlog-rehearsal-provider-request/v3"
AGREEMENT_RECEIPT = "trustlog-rehearsal-provider-manifest-receipt/v1"
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_CHALLENGE = re.compile(r"[A-Za-z0-9._:/-]{1,128}")
_NONCE = re.compile(r"[a-f0-9]{64}")


class ProviderTransportError(ValueError):
    """No usable provider transport result."""


@dataclass(frozen=True)
class Endpoint:
    """Separately provisioned provider transport pins, not custody TLS pins."""

    kind: str
    hostname: str
    port: int
    ca_pem: str
    ca_sha256: str
    leaf_sha256: str
    client_cert: Path
    client_key: Path
    timeout_ms: int

    def __post_init__(self):
        if (
            self.kind not in ("clock", "status")
            or type(self.hostname) is not str or not 0 < len(self.hostname) <= 253
            or any(not _LABEL.fullmatch(x) for x in self.hostname.split("."))
            or type(self.port) is not int or not 1 <= self.port <= 65535
            or type(self.ca_pem) is not str or not 0 < len(self.ca_pem) <= 65536
            or not self.ca_pem.isascii()
            or not preflight._digest(self.ca_sha256)
            or sha256(self.ca_pem.encode("ascii")).hexdigest() != self.ca_sha256
            or not preflight._digest(self.leaf_sha256)
            or not isinstance(self.client_cert, Path) or not self.client_cert.is_absolute()
            or not isinstance(self.client_key, Path) or not self.client_key.is_absolute()
            or self.client_cert == self.client_key
            or type(self.timeout_ms) is not int or not 1 <= self.timeout_ms <= 10000
        ):
            raise ProviderTransportError("provider_endpoint_invalid")


def endpoint_identity(endpoint, plan_sha256):
    """Hash public transport configuration plus the exact plan identity.

    The operator retains this digest independently before use. Local
    certificate/key paths are trusted provisioning inputs, not peer data.
    """
    if type(endpoint) is not Endpoint or not preflight._digest(plan_sha256):
        raise ProviderTransportError("provider_endpoint_invalid")
    try:
        fd = local._directory(endpoint.client_cert.parent)
        try:
            cert_digest, _, _ = local._read_at(
                fd, endpoint.client_cert.name, local.MAX_PUBLIC_BYTES)
        finally:
            os.close(fd)
    except (OSError, preflight.PlanError):
        raise ProviderTransportError("provider_client_certificate_unavailable") from None
    return _endpoint_identity(endpoint, plan_sha256, cert_digest)


def _endpoint_identity(endpoint, plan_sha256, cert_digest):
    return sha256(preflight.canonical_plan({
        "format": "trustlog-rehearsal-provider-endpoint/v1",
        "plan_sha256": plan_sha256, "kind": endpoint.kind,
        "hostname": endpoint.hostname, "loopback_port": endpoint.port,
        "ca_sha256": endpoint.ca_sha256, "leaf_sha256": endpoint.leaf_sha256,
        "client_certificate_pem_sha256": cert_digest,
        "timeout_ms": endpoint.timeout_ms,
    })).hexdigest()


def _require_endpoint(endpoint, plan_sha256, expected_endpoint_sha256, manifest_role=None):
    if not preflight._digest(expected_endpoint_sha256):
        raise ProviderTransportError("provider_external_endpoint_pin_required")
    if manifest_role is not None and (
        endpoint.ca_sha256 != manifest_role["server_ca"]["pem_sha256"]
        or endpoint.leaf_sha256 != manifest_role["server_leaf"]["der_sha256"]
        or _endpoint_identity(endpoint, plan_sha256, manifest_role["client_leaf"]["pem_sha256"])
        != expected_endpoint_sha256
    ):
        raise ProviderTransportError("provider_manifest_endpoint_mismatch")
    if endpoint_identity(endpoint, plan_sha256) != expected_endpoint_sha256:
        raise ProviderTransportError("provider_endpoint_pin_mismatch")
    if manifest_role is not None:
        try:
            separation.require_pem_identity(endpoint.ca_pem.encode("ascii"), manifest_role["server_ca"])
            _, captured = measured_tls._capture(endpoint.client_cert)
            separation.require_pem_identity(captured, manifest_role["client_leaf"])
        except (OSError, ValueError):
            raise ProviderTransportError("provider_manifest_local_identity_mismatch") from None


def _read_exact(connection, deadline, size):
    data = bytearray()
    while len(data) < size:
        deadline.arm(connection)
        chunk = connection.recv(size - len(data))
        deadline.remaining()
        if not chunk:
            raise ProviderTransportError("provider_frame_incomplete")
        data.extend(chunk)
    return bytes(data)


def _frame(data):
    return len(data).to_bytes(4, "big") + data


def _request(endpoint, data, plan_sha256, expected_endpoint_sha256, manifest_role=None,
             response_validator=None):
    deadline = ConnectionDeadline(monotonic(), endpoint.timeout_ms / 1000)
    _require_endpoint(endpoint, plan_sha256, expected_endpoint_sha256, manifest_role)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.hostname_checks_common_name = False
    context.load_verify_locations(cadata=endpoint.ca_pem)
    # No ambient root, DNS lookup, proxy, public address or automatic retry.
    # Certificate/key provisioning is trusted local operator configuration.
    def require_captured(digest):
        if manifest_role is not None and digest != manifest_role["client_leaf"]["pem_sha256"]:
            raise ProviderTransportError("provider_manifest_client_certificate_mismatch")
        if _endpoint_identity(endpoint, plan_sha256, digest) != expected_endpoint_sha256:
            raise ProviderTransportError("provider_endpoint_pin_mismatch")

    measured_tls.load_measured_identity(
        context, endpoint.client_cert, endpoint.client_key, require_captured)
    _require_endpoint(endpoint, plan_sha256, expected_endpoint_sha256, manifest_role)
    deadline.remaining()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
        deadline.arm(raw)
        raw.connect(("127.0.0.1", endpoint.port))
        deadline.arm(raw)
        with context.wrap_socket(raw, server_hostname=endpoint.hostname) as conn:
            deadline.remaining()
            leaf = conn.getpeercert(binary_form=True)
            if not leaf or sha256(leaf).hexdigest() != endpoint.leaf_sha256:
                raise ProviderTransportError("provider_peer_pin_mismatch")
            if manifest_role is not None:
                try:
                    separation.require_peer_identity(leaf, manifest_role["server_leaf"])
                except preflight.PlanError:
                    raise ProviderTransportError("provider_manifest_peer_identity_mismatch") from None
            deadline.arm(conn)
            conn.sendall(_frame(data))
            deadline.remaining()
            size = int.from_bytes(_read_exact(conn, deadline, 4), "big")
            if not 0 < size <= MAX_ARTIFACT:
                raise ProviderTransportError("provider_frame_size_invalid")
            artifact = _read_exact(conn, deadline, size)
            deadline.remaining()
            if response_validator is not None:
                artifact = response_validator(artifact)
                deadline.remaining()
            # One frame per connection. No claim about bytes sent after it.
            return artifact


def agreement_receipt(request, manifest_sha256, artifact):
    """Domain-separated receipt binds the exact request and original artifact bytes."""
    return {"format": AGREEMENT_RECEIPT, "manifest_sha256": manifest_sha256,
            "request_sha256": sha256(request).hexdigest(),
            "artifact_sha256": sha256(artifact).hexdigest()}


def _unwrap_agreed_response(raw, request, manifest_sha256, policy):
    """Verify signed receipt before returning unchanged native artifact bytes."""
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_ARTIFACT:
            raise ValueError("size")
        preflight._check_json_depth(raw)
        obj = json.loads(raw, object_pairs_hook=preflight._unique,
                         parse_constant=preflight._constant)
        if (not preflight._shape(obj, ("receipt", "signature", "artifact"))
                or preflight.canonical_plan(obj) != raw
                or type(obj["artifact"]) is not str
                or type(obj["signature"]) is not str
                or not re.fullmatch(r"[0-9a-f]{128}", obj["signature"])):
            raise ValueError("shape")
        artifact = obj["artifact"].encode("ascii")
        if not 0 < len(artifact) <= MAX_ARTIFACT:
            raise ValueError("artifact size")
        expected = agreement_receipt(request, manifest_sha256, artifact)
        if obj["receipt"] != expected:
            raise ValueError("receipt")
        Ed25519PublicKey.from_public_bytes(policy.public_key).verify(
            bytes.fromhex(obj["signature"]), preflight.canonical_plan(expected))
        return artifact
    except (InvalidSignature, ValueError, TypeError, UnicodeError, RecursionError):
        raise ProviderTransportError("provider_manifest_receipt_invalid") from None


def bind_provider(plan_raw, expected_sha256, policy, endpoint, *, expected_endpoint_sha256):
    """Legacy synthetic reference profile; does not claim manifest admission."""
    return _bind_provider(plan_raw, expected_sha256, policy, endpoint,
                          expected_endpoint_sha256=expected_endpoint_sha256)


def bind_manifest_provider(plan_raw, expected_sha256, policy, endpoint, *,
                           manifest_raw, expected_manifest_sha256, expected_endpoint_sha256):
    """Manifest-bound synthetic profile; no fallback to the legacy entrypoint."""
    roles = separation.validate_manifest(plan_raw, expected_sha256, manifest_raw,
                                         expected_manifest_sha256)
    if type(endpoint) is not Endpoint:
        raise ProviderTransportError("provider_endpoint_invalid")
    return _bind_provider(plan_raw, expected_sha256, policy, endpoint,
                          expected_endpoint_sha256=expected_endpoint_sha256,
                          manifest_role=roles[endpoint.kind])


def bind_agreed_manifest_provider(plan_raw, expected_sha256, policy, endpoint, *,
                                  manifest_raw, expected_manifest_sha256, expected_endpoint_sha256):
    """Explicit bilateral v2 profile. No retry or fallback to v1."""
    roles = separation.validate_manifest(plan_raw, expected_sha256, manifest_raw,
                                         expected_manifest_sha256)
    if type(endpoint) is not Endpoint:
        raise ProviderTransportError("provider_endpoint_invalid")
    return _bind_provider(plan_raw, expected_sha256, policy, endpoint,
                          expected_endpoint_sha256=expected_endpoint_sha256,
                          manifest_role=roles[endpoint.kind],
                          manifest_sha256=expected_manifest_sha256)


def bind_caller_manifest_provider(plan_raw, expected_sha256, policy, endpoint, *,
                                  manifest_raw, expected_manifest_sha256,
                                  expected_endpoint_sha256, caller):
    """Explicit v3 profile; selected caller credential is fixed by manifest."""
    roles = separation.validate_caller_manifest(plan_raw, expected_sha256, manifest_raw,
                                                expected_manifest_sha256)
    if type(endpoint) is not Endpoint:
        raise ProviderTransportError("provider_endpoint_invalid")
    return _bind_provider(plan_raw, expected_sha256, policy, endpoint,
                          expected_endpoint_sha256=expected_endpoint_sha256,
                          manifest_role=separation.caller_role(roles[endpoint.kind], caller),
                          manifest_sha256=expected_manifest_sha256, caller=caller)


def _bind_provider(plan_raw, expected_sha256, policy, endpoint, *,
                   expected_endpoint_sha256, manifest_role=None, manifest_sha256=None,
                   caller=None):
    """Bind actual immutable policy to frozen plan, return bounded callback.

    The separate externally retained endpoint digest binds provider TLS
    configuration to the exact v1 plan; v1 custody pins are unchanged. This does not consume a measurement report
    as authority or prove that a remote peer requires client authentication.
    """
    preflight.validate_plan(plan_raw, expected_sha256)
    plan = json.loads(plan_raw)
    if type(endpoint) is not Endpoint:
        raise ProviderTransportError("provider_endpoint_invalid")
    kind = endpoint.kind
    expected_type = SignedClockPolicy if kind == "clock" else EpochStatusPolicy
    if (
        type(policy) is not expected_type
        or sha256(policy.public_key).hexdigest() != plan["key_sha256"][kind]
        or policy.identity() != plan["pins"][kind + "_policy_sha256"]
        or endpoint.timeout_ms > policy.max_elapsed_ms
    ):
        raise ProviderTransportError("provider_policy_binding_mismatch")

    _require_endpoint(endpoint, expected_sha256, expected_endpoint_sha256, manifest_role)
    lock = Lock()
    used = set()

    def request(challenge, nonce):
        if (
            type(challenge) is not str or not _CHALLENGE.fullmatch(challenge)
            or type(nonce) is not str or not _NONCE.fullmatch(nonce)
        ):
            raise ProviderTransportError("provider_challenge_invalid")
        with lock:
            if len(used) >= 2:
                raise ProviderTransportError("provider_attempt_budget_exhausted")
            if any(challenge == c or nonce == n for c, n in used):
                raise ProviderTransportError("provider_challenge_reused")
            used.add((challenge, nonce))
        message = {
            "format": "trustlog-rehearsal-provider-request/v1",
            "kind": kind, "session_id": plan["session_id"],
            "plan_sha256": expected_sha256, "policy_sha256": policy.identity(),
            "challenge": challenge, "nonce": nonce,
        }
        if manifest_sha256 is not None:
            message.update(format=AGREED_REQUEST, manifest_sha256=manifest_sha256)
        if caller is not None:
            message.update(format=CALLER_REQUEST, caller=caller,
                           client_leaf_sha256=manifest_role["client_leaf"]["der_sha256"])
        data = preflight.canonical_plan(message)
        if len(data) > MAX_REQUEST:
            raise ProviderTransportError("provider_request_size_invalid")
        try:
            if manifest_sha256 is None:
                return _request(endpoint, data, expected_sha256, expected_endpoint_sha256, manifest_role)
            def verify_response(artifact):
                return _unwrap_agreed_response(artifact, data, manifest_sha256, policy)
            return _request(endpoint, data, expected_sha256, expected_endpoint_sha256,
                            manifest_role, response_validator=verify_response)
        except (OSError, ValueError) as exc:
            if isinstance(exc, ProviderTransportError):
                raise
            raise ProviderTransportError("provider_transport_unavailable") from None

    return request
