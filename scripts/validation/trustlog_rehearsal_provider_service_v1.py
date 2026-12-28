"""Synthetic loopback provider service; not an independent trust authority.

Explicit operator-owned signing keys and observation callbacks. No production
listener, automatic enrollment, or execution authorization.
"""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import ssl
from threading import Lock
from time import monotonic

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.validation import trustlog_cross_host_preflight_v1 as plan_contract
from scripts.validation import trustlog_cross_host_local_measurement_v1 as local
from scripts.validation import trustlog_rehearsal_provider_transport_v1 as wire
from scripts.validation import trustlog_measured_tls_identity_v1 as measured_tls
from scripts.validation import trustlog_provider_identity_separation_v1 as separation
from veritas_os.audit.custody_tls_access import CustodyClientAccess
from veritas_os.audit.custody_transport_deadline import ConnectionDeadline
from veritas_os.audit.freshness_bound_snapshot import _bytes
from veritas_os.audit.signed_clock_observation import (
    CLOCK_DOMAIN, SignedClockPolicy, _utc_microseconds,
)
from veritas_os.audit.signed_epoch_status import STATUS_DOMAIN, EpochStatusPolicy


class ProviderServiceError(ValueError):
    """The request or service configuration cannot be accepted."""


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ProviderServiceError("provider_request_duplicate_field")
        result[key] = value
    return result


def _parse_request(raw, plan, pin, kind, policy, manifest_sha256=None, authenticated_peer=None):
    if type(raw) is not bytes or not 0 < len(raw) <= wire.MAX_REQUEST:
        raise ProviderServiceError("provider_request_size_invalid")
    try:
        obj = json.loads(raw.decode("ascii"), object_pairs_hook=_unique)
        fields = {"format", "kind", "session_id", "plan_sha256",
                  "policy_sha256", "challenge", "nonce"}
        if manifest_sha256 is not None:
            fields.add("manifest_sha256")
        if authenticated_peer is not None:
            fields.update(("caller", "client_leaf_sha256"))
        if type(obj) is not dict or set(obj) != fields or any(type(v) is not str for v in obj.values()):
            raise ProviderServiceError("provider_request_shape_invalid")
        if plan_contract.canonical_plan(obj) != raw:
            raise ProviderServiceError("provider_request_noncanonical")
    except (UnicodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, ProviderServiceError):
            raise
        raise ProviderServiceError("provider_request_invalid") from None
    if (
        obj["format"] != (wire.CALLER_REQUEST if authenticated_peer is not None else
                          wire.AGREED_REQUEST if manifest_sha256 is not None else
                          "trustlog-rehearsal-provider-request/v1")
        or (authenticated_peer is not None and
            (obj["caller"], obj["client_leaf_sha256"]) != authenticated_peer)
        or (manifest_sha256 is not None and obj["manifest_sha256"] != manifest_sha256)
        or obj["kind"] != kind or obj["session_id"] != plan["session_id"]
        or obj["plan_sha256"] != pin or obj["policy_sha256"] != policy.identity()
        or not wire._CHALLENGE.fullmatch(obj["challenge"])
        or not wire._NONCE.fullmatch(obj["nonce"])
    ):
        raise ProviderServiceError("provider_request_binding_mismatch")
    return obj


def _build_handler(plan_raw, expected_sha256, policy, signer, observe, max_observations,
                   manifest_sha256=None, caller_bound=False):
    plan_contract.validate_plan(plan_raw, expected_sha256)
    plan = json.loads(plan_raw)
    kind = "clock" if type(policy) is SignedClockPolicy else "status"
    if (
        type(policy) not in (SignedClockPolicy, EpochStatusPolicy)
        or not isinstance(signer, Ed25519PrivateKey)
        or not callable(observe)
        or type(max_observations) is not int or not 1 <= max_observations <= 16
        or signer.public_key().public_bytes_raw() != policy.public_key
        or sha256(policy.public_key).hexdigest() != plan["key_sha256"][kind]
        or policy.identity() != plan["pins"][kind + "_policy_sha256"]
    ):
        raise ProviderServiceError("provider_service_binding_mismatch")
    lock = Lock()
    used = set()

    def handle(raw, deadline, authenticated_peer=None):
        if caller_bound:
            if authenticated_peer is None:
                raise ProviderServiceError("provider_authenticated_caller_required")
            obj = _parse_request(raw, plan, expected_sha256, kind, policy,
                                 manifest_sha256, authenticated_peer)
        else:
            if authenticated_peer is not None:
                raise ProviderServiceError("provider_unexpected_caller")
            # Keep historical parser paths intact for reference controls.
            obj = (_parse_request(raw, plan, expected_sha256, kind, policy)
                   if manifest_sha256 is None else
                   _parse_request(raw, plan, expected_sha256, kind, policy, manifest_sha256))
        deadline.remaining()
        c, n = obj["challenge"], obj["nonce"]
        with lock:
            if any(c == old_c or n == old_n for old_c, old_n in used):
                raise ProviderServiceError("provider_request_reused")
            if len(used) >= max_observations:
                raise ProviderServiceError("provider_observation_budget_exhausted")
            # Consume before observation/signing, including failures.
            used.add((c, n))
        deadline.remaining()
        observed = observe()
        deadline.remaining()
        payload = {
            "provider_id": policy.provider_id, "challenge_id": c,
            "challenge_nonce_hash": sha256(n.encode("ascii")).hexdigest(),
        }
        if kind == "clock":
            if type(observed) is not tuple or len(observed) != 2:
                raise ProviderServiceError("provider_clock_observation_invalid")
            utc, uncertainty = observed
            _utc_microseconds(utc)
            if type(uncertainty) is not int or not 0 <= uncertainty <= policy.max_uncertainty_ms:
                raise ProviderServiceError("provider_clock_observation_invalid")
            payload.update(domain=CLOCK_DOMAIN, source_clock_id=policy.source_clock_id,
                           utc_time=utc, uncertainty_ms=uncertainty)
        else:
            # The operator callback reads its own state AFTER admission.
            # Never construct current epoch/status from request parameters.
            fields = {"deployment_id", "ledger_id", "root_key_sha256",
                      "genesis_sha256", "epoch", "epoch_sha256", "status"}
            if type(observed) is not dict or set(observed) != fields:
                raise ProviderServiceError("provider_status_observation_invalid")
            state = dict(observed)
            if (
                state["deployment_id"] != plan["deployment_id"]
                or state["ledger_id"] != plan["ledger_id"]
                or state["root_key_sha256"] != plan["key_sha256"]["root"]
                or state["genesis_sha256"] != plan["pins"]["genesis_sha256"]
                or type(state["epoch"]) is not int or not 1 <= state["epoch"] <= 128
                or not plan_contract._digest(state["epoch_sha256"])
                or state["status"] not in ("ACTIVE", "REVOKED", "UNKNOWN")
                or type(state["status"]) is not str
            ):
                raise ProviderServiceError("provider_status_observation_invalid")
            payload.update(state, domain=STATUS_DOMAIN, policy_sha256=policy.identity())
        artifact = _bytes({"payload": payload, "signature": signer.sign(_bytes(payload)).hex()})
        deadline.remaining()
        if not 0 < len(artifact) <= wire.MAX_ARTIFACT:
            raise ProviderServiceError("provider_artifact_size_invalid")
        if manifest_sha256 is not None:
            receipt = wire.agreement_receipt(raw, manifest_sha256, artifact)
            artifact = plan_contract.canonical_plan({
                "receipt": receipt, "signature": signer.sign(plan_contract.canonical_plan(receipt)).hex(),
                "artifact": artifact.decode("ascii")})
        deadline.remaining()
        if not 0 < len(artifact) <= wire.MAX_ARTIFACT:
            raise ProviderServiceError("provider_artifact_size_invalid")
        return artifact

    return handle


class ProviderService:
    """Serial, finite connection budget; operator owns serving lifecycle."""

    def __init__(self, listener, context, access, handle, timeout_ms, max_connections,
                 manifest_role=None, caller_bound=False):
        self._listener = listener
        self._context = context
        self._access = access
        self._handle = handle
        self._timeout_ms = timeout_ms
        self._max_connections = max_connections
        self._manifest_role = manifest_role
        self._caller_bound = caller_bound
        self._connections = 0
        self._lock = Lock()

    @property
    def port(self):
        return self._listener.getsockname()[1]

    def serve_one(self):
        # One owner at a time, no unbounded worker queue or background thread.
        with self._lock:
            if self._connections >= self._max_connections:
                raise ProviderServiceError("provider_connection_budget_exhausted")
            try:
                raw, _ = self._listener.accept()
            except OSError:
                return "NO_CONNECTION"
            self._connections += 1
            deadline = ConnectionDeadline(monotonic(), self._timeout_ms / 1000)
            sending = False
            try:
                with raw:
                    deadline.arm(raw)
                    with self._context.wrap_socket(raw, server_side=True) as conn:
                        deadline.remaining()
                        self._access.require_peer(conn)
                        authenticated_peer = None
                        if self._caller_bound:
                            authenticated_peer = separation.authenticate_caller(
                                conn.getpeercert(binary_form=True), self._manifest_role)
                        elif self._manifest_role is not None:
                            separation.require_peer_identity(
                                conn.getpeercert(binary_form=True), self._manifest_role["client_leaf"])
                        deadline.remaining()
                        length = int.from_bytes(wire._read_exact(conn, deadline, 4), "big")
                        if not 0 < length <= wire.MAX_REQUEST:
                            raise ProviderServiceError("provider_request_size_invalid")
                        request = wire._read_exact(conn, deadline, length)
                        artifact = (self._handle(request, deadline, authenticated_peer)
                                    if self._caller_bound else self._handle(request, deadline))
                        deadline.arm(conn)
                        sending = True
                        conn.sendall(wire._frame(artifact))
                        deadline.remaining()
                return "ARTIFACT_SENT"
            except Exception:  # noqa: BLE001 -- no raw request or exception disclosure
                return "DELIVERY_UNKNOWN" if sending else "REFUSED"


def _server_cert_digest(cert_path):
    fd = local._directory(cert_path.parent)
    try:
        digest, _, _ = local._read_at(fd, cert_path.name, local.MAX_PUBLIC_BYTES)
        return digest
    finally:
        os.close(fd)


def service_identity(*, expected_sha256, policy, access, cert_path, port,
                     timeout_ms, max_observations, max_connections):
    """Public configuration digest retained outside the service before launch."""
    return _service_identity(expected_sha256=expected_sha256, policy=policy,
        access=access, cert_digest=_server_cert_digest(cert_path), port=port,
        timeout_ms=timeout_ms, max_observations=max_observations,
        max_connections=max_connections)


def _service_identity(*, expected_sha256, policy, access, cert_digest, port,
                      timeout_ms, max_observations, max_connections):
    return sha256(plan_contract.canonical_plan({
        "format": "trustlog-rehearsal-provider-service-config/v1",
        "plan_sha256": expected_sha256,
        "kind": "clock" if type(policy) is SignedClockPolicy else "status",
        "policy_sha256": policy.identity(),
        "signer_key_sha256": sha256(policy.public_key).hexdigest(),
        "server_certificate_pem_sha256": cert_digest,
        "client_ca_sha256": sha256(access.client_ca_pem.encode("ascii")).hexdigest(),
        "allowed_client_sha256": sorted(access.allowed_client_sha256),
        "loopback_port": port, "timeout_ms": timeout_ms,
        "max_observations": max_observations, "max_connections": max_connections,
    })).hexdigest()


def _claim_session(directory, plan, kind, pin, config_pin):
    """Burn one session/role before listening, even if startup later fails.

    Local POSIX exclusive create plus file and directory fsync. A retained,
    operator-controlled directory is required; this is not rollback-proof
    custody. No unlink or automatic recovery on partial writes.
    """
    name = sha256(plan_contract.canonical_plan({
        "session_id": plan["session_id"], "kind": kind,
    })).hexdigest() + ".used"
    payload = plan_contract.canonical_plan({
        "format": "trustlog-rehearsal-provider-session-used/v1",
        "session_id": plan["session_id"], "kind": kind,
        "plan_sha256": pin, "service_sha256": config_pin,
    })
    try:
        fd = local._directory(directory)
        try:
            with os.fdopen(os.open(
                name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600, dir_fd=fd,
            ), "wb") as record:
                record.write(payload)
                record.flush()
                os.fsync(record.fileno())
            os.fsync(fd)
        finally:
            os.close(fd)
    except FileExistsError:
        raise ProviderServiceError("provider_session_already_used") from None
    except OSError:
        raise ProviderServiceError("provider_session_claim_unavailable") from None


def open_provider_service(
    *, plan_raw, expected_sha256, policy, signer, observe,
    access, cert_path, key_path, port=0, timeout_ms=2000,
    max_observations=4, max_connections=16,
    expected_service_sha256, session_directory,
):
    """Legacy synthetic reference profile; no manifest admission claim."""
    return _open_provider_service(
        plan_raw=plan_raw, expected_sha256=expected_sha256, policy=policy,
        signer=signer, observe=observe, access=access, cert_path=cert_path,
        key_path=key_path, port=port, timeout_ms=timeout_ms,
        max_observations=max_observations, max_connections=max_connections,
        expected_service_sha256=expected_service_sha256, session_directory=session_directory)


def open_manifest_provider_service(
    *, plan_raw, expected_sha256, policy, signer, observe,
    access, cert_path, key_path, port=0, timeout_ms=2000,
    max_observations=4, max_connections=16,
    expected_service_sha256, session_directory,
    manifest_raw, expected_manifest_sha256,
):
    """Manifest-bound synthetic service; validate before any session claim."""
    roles = separation.validate_manifest(plan_raw, expected_sha256, manifest_raw,
                                         expected_manifest_sha256)
    if type(policy) not in (SignedClockPolicy, EpochStatusPolicy):
        raise ProviderServiceError("provider_service_binding_mismatch")
    kind = "clock" if type(policy) is SignedClockPolicy else "status"
    return _open_provider_service(
        plan_raw=plan_raw, expected_sha256=expected_sha256, policy=policy,
        signer=signer, observe=observe, access=access, cert_path=cert_path,
        key_path=key_path, port=port, timeout_ms=timeout_ms,
        max_observations=max_observations, max_connections=max_connections,
        expected_service_sha256=expected_service_sha256, session_directory=session_directory,
        manifest_role=roles[kind])


def open_agreed_manifest_provider_service(
    *, plan_raw, expected_sha256, policy, signer, observe,
    access, cert_path, key_path, port=0, timeout_ms=2000,
    max_observations=4, max_connections=16,
    expected_service_sha256, session_directory,
    manifest_raw, expected_manifest_sha256,
):
    """Explicit bilateral v2 service, with its own independently supplied manifest pin."""
    roles = separation.validate_manifest(plan_raw, expected_sha256, manifest_raw,
                                         expected_manifest_sha256)
    if type(policy) not in (SignedClockPolicy, EpochStatusPolicy):
        raise ProviderServiceError("provider_service_binding_mismatch")
    kind = "clock" if type(policy) is SignedClockPolicy else "status"
    return _open_provider_service(
        plan_raw=plan_raw, expected_sha256=expected_sha256, policy=policy,
        signer=signer, observe=observe, access=access, cert_path=cert_path,
        key_path=key_path, port=port, timeout_ms=timeout_ms,
        max_observations=max_observations, max_connections=max_connections,
        expected_service_sha256=expected_service_sha256, session_directory=session_directory,
        manifest_role=roles[kind], manifest_sha256=expected_manifest_sha256)


def open_caller_manifest_provider_service(
    *, plan_raw, expected_sha256, policy, signer, observe,
    access, cert_path, key_path, port=0, timeout_ms=2000,
    max_observations=4, max_connections=16,
    expected_service_sha256, session_directory,
    manifest_raw, expected_manifest_sha256,
):
    """Explicit v3 service; derive caller from authenticated certificate."""
    roles = separation.validate_caller_manifest(plan_raw, expected_sha256, manifest_raw,
                                                expected_manifest_sha256)
    if type(policy) not in (SignedClockPolicy, EpochStatusPolicy):
        raise ProviderServiceError("provider_service_binding_mismatch")
    kind = "clock" if type(policy) is SignedClockPolicy else "status"
    return _open_provider_service(
        plan_raw=plan_raw, expected_sha256=expected_sha256, policy=policy,
        signer=signer, observe=observe, access=access, cert_path=cert_path,
        key_path=key_path, port=port, timeout_ms=timeout_ms,
        max_observations=max_observations, max_connections=max_connections,
        expected_service_sha256=expected_service_sha256, session_directory=session_directory,
        manifest_role=roles[kind], manifest_sha256=expected_manifest_sha256, caller_bound=True)


@contextmanager
def _open_provider_service(
    *, plan_raw, expected_sha256, policy, signer, observe,
    access, cert_path, key_path, port=0, timeout_ms=2000,
    max_observations=4, max_connections=16,
    expected_service_sha256, session_directory,
    manifest_role=None, manifest_sha256=None, caller_bound=False,
):
    """Open an explicitly provisioned synthetic service on IPv4 loopback.

    Callback and local key paths must be trusted. Blocking callbacks cannot
    be forcibly cancelled; late outputs are refused. A durable local startup
    marker refuses the same session/role on restart in the retained directory.
    """
    if (
        type(access) is not CustodyClientAccess
        or not isinstance(session_directory, Path) or not session_directory.is_absolute()
        or not plan_contract._digest(expected_service_sha256)
        or not access.client_ca_pem.isascii()
        or any(not plan_contract._digest(p) for p in access.allowed_client_sha256)
        or not isinstance(cert_path, Path) or not cert_path.is_absolute()
        or not isinstance(key_path, Path) or not key_path.is_absolute()
        or cert_path == key_path
        or type(port) is not int or not 0 <= port <= 65535
        or type(timeout_ms) is not int or not 100 <= timeout_ms <= 10000
        or type(max_connections) is not int or not 1 <= max_connections <= 64
        or type(max_observations) is not int or not 1 <= max_observations <= max_connections
    ):
        raise ProviderServiceError("provider_service_configuration_invalid")
    handle = _build_handler(
        plan_raw, expected_sha256, policy, signer, observe, max_observations, manifest_sha256,
        caller_bound=caller_bound)
    def require_config():
        if manifest_role is not None and (
            sha256(access.client_ca_pem.encode("ascii")).hexdigest()
            != manifest_role["client_ca"]["pem_sha256"]
            or access.allowed_client_sha256 != (separation.caller_pins(manifest_role) if caller_bound
                                                else (manifest_role["client_leaf"]["der_sha256"],))
            or _service_identity(expected_sha256=expected_sha256, policy=policy,
                access=access, cert_digest=manifest_role["server_leaf"]["pem_sha256"],
                port=port, timeout_ms=timeout_ms, max_observations=max_observations,
                max_connections=max_connections) != expected_service_sha256
        ):
            raise ProviderServiceError("provider_manifest_service_mismatch")
        actual = service_identity(expected_sha256=expected_sha256, policy=policy,
            access=access, cert_path=cert_path, port=port, timeout_ms=timeout_ms,
            max_observations=max_observations, max_connections=max_connections)
        if actual != expected_service_sha256:
            raise ProviderServiceError("provider_service_pin_mismatch")
        if manifest_role is not None:
            try:
                separation.require_pem_identity(access.client_ca_pem.encode("ascii"),
                                                manifest_role["client_ca"])
                _, captured = measured_tls._capture(cert_path)
                separation.require_pem_identity(captured, manifest_role["server_leaf"])
            except (OSError, ValueError):
                raise ProviderServiceError("provider_manifest_local_identity_mismatch") from None
    require_config()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    def require_captured(digest):
        if manifest_role is not None and digest != manifest_role["server_leaf"]["pem_sha256"]:
            raise ProviderServiceError("provider_manifest_server_certificate_mismatch")
        actual = _service_identity(expected_sha256=expected_sha256, policy=policy,
            access=access, cert_digest=digest, port=port, timeout_ms=timeout_ms,
            max_observations=max_observations, max_connections=max_connections)
        if actual != expected_service_sha256:
            raise ProviderServiceError("provider_service_pin_mismatch")

    measured_tls.load_measured_identity(context, cert_path, key_path, require_captured)
    access.configure(context)
    require_config()
    _claim_session(session_directory, json.loads(plan_raw),
        "clock" if type(policy) is SignedClockPolicy else "status",
        expected_sha256, expected_service_sha256)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", port))
        listener.listen(4)
        listener.settimeout(timeout_ms / 1000)
        yield ProviderService(listener, context, access, handle, timeout_ms, max_connections,
                              manifest_role, caller_bound)
