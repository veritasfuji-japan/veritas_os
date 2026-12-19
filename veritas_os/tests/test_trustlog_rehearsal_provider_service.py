"""Actual loopback provider service and strict request-admission counterexamples."""
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import json
import ssl
import socket
from threading import Thread

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_rehearsal_provider_transport_v1 as wire
from scripts.validation import trustlog_rehearsal_provider_service_v1 as service
from veritas_os.audit.signed_clock_observation import SignedClockPolicy, make_clock_interval_observer
from veritas_os.audit.signed_epoch_status import EpochStatusPolicy, _verify_assertion
from veritas_os.audit.trust_epoch_pins import TrustEpochAnchor
from veritas_os.audit.custody_transport_deadline import ConnectionDeadline
from time import monotonic
from veritas_os.tests.test_trustlog_cross_host_preflight import plan  # noqa: F401
from veritas_os.tests.test_https_pinned_head_observer import tls_material  # noqa: F401
from veritas_os.tests.test_custody_mtls_access import identities  # noqa: F401


def setup(plan, kind):
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes_raw()
    policy = (SignedClockPolicy("clock.test", "utc.test", public, 100, 5000, 8)
              if kind == "clock" else EpochStatusPolicy("status.test", public, 5000))
    plan["key_sha256"][kind] = sha256(public).hexdigest()
    plan["pins"][kind + "_policy_sha256"] = policy.identity()
    raw = preflight.canonical_plan(plan)
    return raw, sha256(raw).hexdigest(), policy, signer


def request(plan, pin, policy, kind, c="one", n="a" * 64):
    return preflight.canonical_plan({
        "format": "trustlog-rehearsal-provider-request/v1", "kind": kind,
        "session_id": plan["session_id"], "plan_sha256": pin,
        "policy_sha256": policy.identity(), "challenge": c, "nonce": n,
    })


def state(plan, status="ACTIVE"):
    return {"deployment_id": plan["deployment_id"], "ledger_id": plan["ledger_id"],
            "root_key_sha256": plan["key_sha256"]["root"],
            "genesis_sha256": plan["pins"]["genesis_sha256"], "epoch": plan["epoch"],
            "epoch_sha256": plan["pins"]["epoch_sha256"], "status": status}


def deadline():
    return ConnectionDeadline(monotonic(), 5)


@contextmanager
def running(raw, pin, policy, signer, observe, tls_material, identities, *, count=1, budget=4):
    ca, cert, key = tls_material
    access, approved, _, _ = identities
    with service.open_provider_service(
        plan_raw=raw, expected_sha256=pin, policy=policy, signer=signer,
        observe=observe, access=access, cert_path=cert, key_path=key,
        timeout_ms=3000, max_observations=budget,
    ) as server:
        results = []
        thread = Thread(target=lambda: results.extend(server.serve_one() for _ in range(count)),
                        daemon=True)
        thread.start()
        try:
            kind = "clock" if type(policy) is SignedClockPolicy else "status"
            endpoint = wire.Endpoint(kind, "localhost", server.port, ca,
                sha256(ca.encode("ascii")).hexdigest(), approved.server_leaf_sha256,
                approved.cert_path, approved.key_path, 2500)
            yield endpoint, results
        finally:
            thread.join(timeout=5)
            assert not thread.is_alive()


def bind(raw, pin, policy, endpoint):
    return wire.bind_provider(raw, pin, policy, endpoint,
        expected_endpoint_sha256=wire.endpoint_identity(endpoint, pin))


def test_real_clock_provider(plan, tls_material, identities):
    raw, pin, policy, signer = setup(plan, "clock")
    calls = []
    def observe():
        calls.append(True)
        return "2026-01-01T00:00:00.000Z", 50
    with running(raw, pin, policy, signer, observe, tls_material, identities, count=2) as (ep, results):
        assert calls == []
        clock = make_clock_interval_observer(policy=policy, request_sample=bind(raw, pin, policy, ep))
        assert clock()[0] > 0
        assert clock()[0] > 0
    assert calls == [True, True]
    assert results == ["ARTIFACT_SENT", "ARTIFACT_SENT"]


def test_real_status_provider_observes_changed_state(plan, tls_material, identities):
    raw, pin, policy, signer = setup(plan, "status")
    values = iter(["ACTIVE", "REVOKED"])
    def observe():
        return state(plan, next(values))
    # Build the independent anchor using an actual root key and freeze again.
    root = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    plan["key_sha256"]["root"] = sha256(root).hexdigest()
    raw = preflight.canonical_plan(plan)
    pin = sha256(raw).hexdigest()
    anchor = TrustEpochAnchor(plan["deployment_id"], plan["ledger_id"], root,
        plan["pins"]["genesis_sha256"], plan["epoch"], plan["pins"]["epoch_sha256"])
    with running(raw, pin, policy, signer, observe, tls_material, identities, count=2) as (ep, results):
        cb = bind(raw, pin, policy, ep)
        first = cb("one", "a" * 64)
        assert _verify_assertion(first, policy=policy, anchor=anchor,
            challenge="one", nonce="a" * 64)["status"] == "ACTIVE"
        second = cb("two", "b" * 64)
        with pytest.raises(ValueError, match="not_active"):
            _verify_assertion(second, policy=policy, anchor=anchor,
                challenge="two", nonce="b" * 64)
    assert results == ["ARTIFACT_SENT", "ARTIFACT_SENT"]


@pytest.mark.parametrize("field", ["format", "kind", "session_id", "plan_sha256",
                                  "policy_sha256", "challenge", "nonce", "extra"])
def test_request_binding_refusal(plan, field):
    raw, pin, policy, signer = setup(plan, "clock")
    calls = []
    handle = service._build_handler(raw, pin, policy, signer,
        lambda: calls.append(True), 4)
    obj = json.loads(request(plan, pin, policy, "clock"))
    obj[field] = "invalid" if field != "challenge" else "!"
    with pytest.raises(service.ProviderServiceError):
        handle(preflight.canonical_plan(obj), deadline())
    assert not calls


@pytest.mark.parametrize("fault", ["duplicate", "noncanonical", "oversize", "nonascii", "wrong_type"])
def test_strict_request_shape(plan, fault):
    raw, pin, policy, signer = setup(plan, "clock")
    valid = request(plan, pin, policy, "clock")
    invalid = {
        "duplicate": valid[:-1] + b',"nonce":"other"}',
        "noncanonical": b" " + valid,
        "oversize": b"x" * 1025, "nonascii": b"\xff",
        "wrong_type": b"[]",
    }[fault]
    handle = service._build_handler(raw, pin, policy, signer, lambda: pytest.fail("observed"), 4)
    with pytest.raises(service.ProviderServiceError):
        handle(invalid, deadline())


def test_replay_and_failure_consume_budget(plan):
    raw, pin, policy, signer = setup(plan, "clock")
    calls = []
    def observe():
        calls.append(True)
        raise OSError("unavailable")
    handle = service._build_handler(raw, pin, policy, signer, observe, 1)
    with pytest.raises(OSError):
        handle(request(plan, pin, policy, "clock"), deadline())
    for c, n in [("one", "b" * 64), ("two", "a" * 64)]:
        with pytest.raises(service.ProviderServiceError, match="request_reused"):
            handle(request(plan, pin, policy, "clock", c, n), deadline())
    with pytest.raises(service.ProviderServiceError, match="budget_exhausted"):
        handle(request(plan, pin, policy, "clock", "two", "b" * 64), deadline())
    assert calls == [True]


@pytest.mark.parametrize("fault", ["wrong_key", "wrong_policy", "wrong_plan"])
def test_service_configuration_refusal(plan, fault):
    raw, pin, policy, signer = setup(plan, "clock")
    if fault == "wrong_key":
        signer = Ed25519PrivateKey.generate()
    elif fault == "wrong_policy":
        policy = replace(policy, max_elapsed_ms=4999)
    else:
        pin = "a" * 64
    with pytest.raises(ValueError):
        service._build_handler(raw, pin, policy, signer, lambda: None, 4)


@pytest.mark.parametrize("fault", ["wrong_scope", "wrong_root", "bool_epoch", "unknown_field"])
def test_invalid_status_observation(plan, fault):
    raw, pin, policy, signer = setup(plan, "status")
    observed = state(plan)
    key, value = {"wrong_scope": ("ledger_id", "other"), "wrong_root": ("root_key_sha256", "a" * 64),
                  "bool_epoch": ("epoch", True), "unknown_field": ("other", "x")}[fault]
    observed[key] = value
    handle = service._build_handler(raw, pin, policy, signer, lambda: observed, 4)
    with pytest.raises(service.ProviderServiceError, match="observation_invalid"):
        handle(request(plan, pin, policy, "status"), deadline())


@pytest.mark.parametrize("kind", ["unlisted", "untrusted"])
def test_actual_tls_peer_refusal(plan, tls_material, identities, kind):
    raw, pin, policy, signer = setup(plan, "clock")
    with running(raw, pin, policy, signer, lambda: pytest.fail("observed"),
                 tls_material, identities) as (ep, results):
        bad = identities[2 if kind == "unlisted" else 3]
        ep = replace(ep, client_cert=bad.cert_path, client_key=bad.key_path)
        with pytest.raises(wire.ProviderTransportError):
            bind(raw, pin, policy, ep)("one", "a" * 64)
    assert results == ["REFUSED"]


def test_actual_tls_replay_from_new_client_callback(plan, tls_material, identities):
    raw, pin, policy, signer = setup(plan, "clock")
    calls = []
    def observe():
        calls.append(True)
        return "2026-01-01T00:00:00Z", 50
    with running(raw, pin, policy, signer, observe, tls_material, identities, count=2) as (ep, results):
        assert bind(raw, pin, policy, ep)("one", "a" * 64)
        with pytest.raises(wire.ProviderTransportError):
            bind(raw, pin, policy, ep)("one", "b" * 64)
    assert calls == [True]
    assert results == ["ARTIFACT_SENT", "REFUSED"]


def test_actual_tls_oversize_request(plan, tls_material, identities):
    raw, pin, policy, signer = setup(plan, "clock")
    with running(raw, pin, policy, signer, lambda: pytest.fail("observed"),
                 tls_material, identities) as (ep, results):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cadata=ep.ca_pem)
        ctx.load_cert_chain(ep.client_cert, ep.client_key)
        with socket.create_connection(("127.0.0.1", ep.port), timeout=2) as tcp:
            with ctx.wrap_socket(tcp, server_hostname="localhost") as conn:
                conn.sendall((1025).to_bytes(4, "big"))
                assert conn.recv(1) == b""
    assert results == ["REFUSED"]
