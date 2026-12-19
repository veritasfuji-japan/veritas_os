"""Synthetic loopback TLS provider transport; not cross-host proof."""
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import json
import socket
import ssl
from threading import Thread
from time import sleep

import pytest

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight
from scripts.validation import trustlog_rehearsal_provider_transport_v1 as transport
from veritas_os.audit import signed_clock_observation as clock
from veritas_os.audit import signed_epoch_status as status
from veritas_os.tests.test_trustlog_cross_host_preflight import plan  # noqa: F401
from veritas_os.tests.test_https_pinned_head_observer import tls_material  # noqa: F401
from veritas_os.tests.test_custody_mtls_access import identities  # noqa: F401
from veritas_os.tests.test_signed_clock_observation import sample  # noqa: F401
from veritas_os.tests.test_signed_epoch_status import provider, case  # noqa: F401


@contextmanager
def server(tls_material, identities, reply, *, mode="normal", connections=1):
    ca, cert, key = tls_material
    access, approved, _, _ = identities
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    access.configure(context)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.settimeout(3)
    requests = []
    errors = []

    def exact(conn, size):
        data = b""
        while len(data) < size:
            part = conn.recv(size - len(data))
            if not part:
                raise EOFError
            data += part
        return data

    def worker():
        try:
            for _ in range(connections):
                raw, _ = listener.accept()
                with raw:
                    raw.settimeout(2)
                    try:
                        if mode == "handshake_stall":
                            sleep(0.6)
                            continue
                        with context.wrap_socket(raw, server_side=True) as conn:
                            access.require_peer(conn)
                            length = int.from_bytes(exact(conn, 4), "big")
                            assert 0 < length <= transport.MAX_REQUEST
                            data = json.loads(exact(conn, length))
                            requests.append(data)
                            if mode == "header_stall":
                                conn.sendall(b"\0\0")
                                sleep(0.6)
                                continue
                            if mode == "drip":
                                conn.sendall((20).to_bytes(4, "big"))
                                for _ in range(20):
                                    conn.sendall(b"x")
                                    sleep(0.06)
                                continue
                            if mode == "stall":
                                sleep(0.4)
                                continue
                            if mode == "empty":
                                conn.sendall(b"\0" * 4)
                                continue
                            if mode == "large":
                                conn.sendall((4097).to_bytes(4, "big"))
                                continue
                            if mode == "truncated":
                                conn.sendall(b"\0\0\0\x05x")
                                continue
                            artifact = reply(data["challenge"], data["nonce"])
                            conn.sendall(transport._frame(artifact))
                    except (OSError, EOFError, ValueError):
                        if mode == "normal":
                            raise
        except Exception as exc:
            errors.append(exc)

    thread = Thread(target=worker, daemon=True)
    thread.start()
    try:
        yield transport.Endpoint(
            "clock", "localhost", listener.getsockname()[1], ca,
            sha256(ca.encode("ascii")).hexdigest(), approved.server_leaf_sha256,
            approved.cert_path, approved.key_path, 400,
        ), requests
    finally:
        thread.join(timeout=4)
        listener.close()
        assert not thread.is_alive()
        assert not errors


def bind(plan, policy, endpoint):
    kind = endpoint.kind
    plan["key_sha256"][kind] = sha256(policy.public_key).hexdigest()
    plan["pins"][kind + "_policy_sha256"] = policy.identity()
    raw = preflight.canonical_plan(plan)
    pin = sha256(raw).hexdigest()
    return transport.bind_provider(raw, pin, policy, endpoint,
        expected_endpoint_sha256=transport.endpoint_identity(endpoint, pin))


@pytest.mark.parametrize("kind", ["clock", "status"])
def test_real_tls_signed_observer(plan, sample, provider, tls_material, identities, kind):
    if kind == "clock":
        policy, sign = sample
    else:
        policy, _, sign, observer = provider
    if kind == "clock":
        policy = replace(policy, max_elapsed_ms=3000, max_interval_seconds=5)
    else:
        # Re-sign under the widened policy identity using the fixture signer.
        original = sign
        policy = replace(policy, max_elapsed_ms=3000)
        def sign(c, n):
            return original(c, n, changes={"policy_sha256": policy.identity()})
    with server(tls_material, identities, sign, connections=2) as (endpoint, requests):
        endpoint = replace(endpoint, kind=kind, timeout_ms=2000)
        callback = bind(plan, policy, endpoint)
        observe = (clock.make_clock_interval_observer(policy=policy, request_sample=callback)
                   if kind == "clock" else observer(callback, policy=policy))
        first, second = observe(), observe()
        assert first and second
        assert len(requests) == 2
        assert requests[0]["nonce"] != requests[1]["nonce"]
        assert all(r["kind"] == kind and r["policy_sha256"] == policy.identity()
                   for r in requests)


@pytest.mark.parametrize("mode", ["empty", "large", "truncated", "stall"])
def test_bounded_frame_refusal(plan, sample, tls_material, identities, mode):
    policy, sign = sample
    with server(tls_material, identities, sign, mode=mode) as (endpoint, requests):
        if mode == "stall":
            endpoint = replace(endpoint, timeout_ms=100)
        callback = bind(plan, policy, endpoint)
        with pytest.raises(transport.ProviderTransportError):
            callback("challenge", "a" * 64)
        assert len(requests) == 1


@pytest.mark.parametrize("kind", ["leaf", "hostname", "unlisted"])
def test_peer_refusal_before_provider_request(plan, sample, tls_material, identities, kind):
    policy, sign = sample
    with server(tls_material, identities, sign, mode="reject") as (endpoint, requests):
        if kind == "leaf":
            endpoint = replace(endpoint, leaf_sha256="a" * 64)
        elif kind == "hostname":
            endpoint = replace(endpoint, hostname="wrong.example")
        else:
            _, _, unlisted, _ = identities
            endpoint = replace(endpoint, client_cert=unlisted.cert_path, client_key=unlisted.key_path)
        callback = bind(plan, policy, endpoint)
        with pytest.raises(transport.ProviderTransportError):
            callback("challenge", "a" * 64)
        assert not requests


@pytest.mark.parametrize("fault", ["key", "policy", "kind", "elapsed", "plan"])
def test_binding_refusal_without_network(plan, sample, tls_material, identities, fault):
    policy, _ = sample
    ca, _, _ = tls_material
    _, approved, _, _ = identities
    endpoint = transport.Endpoint("clock", "localhost", 1, ca,
        sha256(ca.encode("ascii")).hexdigest(), approved.server_leaf_sha256,
        approved.cert_path, approved.key_path, 400)
    plan["key_sha256"]["clock"] = sha256(policy.public_key).hexdigest()
    plan["pins"]["clock_policy_sha256"] = policy.identity()
    if fault == "key":
        plan["key_sha256"]["clock"] = "a" * 64
    elif fault == "policy":
        plan["pins"]["clock_policy_sha256"] = "a" * 64
    elif fault == "kind":
        endpoint = replace(endpoint, kind="status")
    elif fault == "elapsed":
        endpoint = replace(endpoint, timeout_ms=501)
    raw = preflight.canonical_plan(plan)
    pin = "b" * 64 if fault == "plan" else sha256(raw).hexdigest()
    with pytest.raises((transport.ProviderTransportError, preflight.PlanError)):
        transport.bind_provider(raw, pin, policy, endpoint,
            expected_endpoint_sha256=transport.endpoint_identity(endpoint, pin))


def test_replay_and_budget_include_failed_attempts(plan, sample, tls_material, identities):
    policy, sign = sample
    with server(tls_material, identities, sign, mode="empty", connections=2) as (endpoint, requests):
        callback = bind(plan, policy, endpoint)
        with pytest.raises(transport.ProviderTransportError, match="frame_size_invalid"):
            callback("one", "a" * 64)
        for challenge, nonce in (("one", "b" * 64), ("two", "a" * 64)):
            with pytest.raises(transport.ProviderTransportError, match="challenge_reused"):
                callback(challenge, nonce)
        with pytest.raises(transport.ProviderTransportError, match="frame_size_invalid"):
            callback("two", "b" * 64)
        with pytest.raises(transport.ProviderTransportError, match="budget_exhausted"):
            callback("three", "c" * 64)
        assert len(requests) == 2


@pytest.mark.parametrize("field", ["hostname", "port", "ca", "leaf", "certificate", "timeout", "plan"])
def test_external_endpoint_pin_refuses_substitution(plan, sample, tls_material, identities, field):
    policy, _ = sample
    ca, _, _ = tls_material
    _, approved, unlisted, untrusted = identities
    endpoint = transport.Endpoint("clock", "localhost", 1, ca,
        sha256(ca.encode("ascii")).hexdigest(), approved.server_leaf_sha256,
        approved.cert_path, approved.key_path, 400)
    plan["key_sha256"]["clock"] = sha256(policy.public_key).hexdigest()
    plan["pins"]["clock_policy_sha256"] = policy.identity()
    raw = preflight.canonical_plan(plan)
    pin = sha256(raw).hexdigest()
    endpoint_pin = transport.endpoint_identity(endpoint, pin)
    if field == "hostname":
        endpoint = replace(endpoint, hostname="different.example")
    elif field == "port":
        endpoint = replace(endpoint, port=2)
    elif field == "ca":
        other = untrusted.cert_path.read_text()
        endpoint = replace(endpoint, ca_pem=other, ca_sha256=sha256(other.encode()).hexdigest())
    elif field == "leaf":
        endpoint = replace(endpoint, leaf_sha256="a" * 64)
    elif field == "certificate":
        endpoint = replace(endpoint, client_cert=unlisted.cert_path, client_key=unlisted.key_path)
    elif field == "timeout":
        endpoint = replace(endpoint, timeout_ms=401)
    else:
        plan["session_id"] = "different-session"
        raw = preflight.canonical_plan(plan)
        pin = sha256(raw).hexdigest()
    with pytest.raises(transport.ProviderTransportError, match="endpoint_pin_mismatch"):
        transport.bind_provider(raw, pin, policy, endpoint,
                                expected_endpoint_sha256=endpoint_pin)


def test_endpoint_pin_mandatory(plan, sample, tls_material, identities):
    policy, _ = sample
    ca, _, _ = tls_material
    _, approved, _, _ = identities
    endpoint = transport.Endpoint("clock", "localhost", 1, ca,
        sha256(ca.encode("ascii")).hexdigest(), approved.server_leaf_sha256,
        approved.cert_path, approved.key_path, 400)
    plan["key_sha256"]["clock"] = sha256(policy.public_key).hexdigest()
    plan["pins"]["clock_policy_sha256"] = policy.identity()
    raw = preflight.canonical_plan(plan)
    with pytest.raises(transport.ProviderTransportError, match="external_endpoint_pin_required"):
        transport.bind_provider(raw, sha256(raw).hexdigest(), policy, endpoint,
                                expected_endpoint_sha256="")


def test_client_certificate_mutation_after_binding(plan, sample, tls_material, identities):
    policy, _ = sample
    ca, _, _ = tls_material
    _, approved, _, _ = identities
    endpoint = transport.Endpoint("clock", "localhost", 1, ca,
        sha256(ca.encode("ascii")).hexdigest(), approved.server_leaf_sha256,
        approved.cert_path, approved.key_path, 400)
    callback = bind(plan, policy, endpoint)
    endpoint.client_cert.write_bytes(b"substituted")
    with pytest.raises(transport.ProviderTransportError, match="endpoint_pin_mismatch"):
        callback("one", "a" * 64)


@pytest.mark.parametrize("mode", ["handshake_stall", "header_stall", "drip"])
def test_absolute_transport_deadline(plan, sample, tls_material, identities, mode):
    policy, sign = sample
    policy = replace(policy, max_elapsed_ms=1000)
    with server(tls_material, identities, sign, mode=mode) as (endpoint, requests):
        callback = bind(plan, policy, replace(endpoint, timeout_ms=300))
        with pytest.raises(transport.ProviderTransportError):
            callback("one", "a" * 64)
        assert len(requests) == (0 if mode == "handshake_stall" else 1)


@pytest.mark.parametrize("kind", ["clock", "status"])
def test_signed_replay_over_real_tls(plan, sample, provider, tls_material, identities, kind):
    if kind == "clock":
        policy, sign = sample
        policy = replace(policy, max_elapsed_ms=3000, max_interval_seconds=5)
    else:
        policy, _, original, observer = provider
        policy = replace(policy, max_elapsed_ms=3000)
        def sign(c, n):
            return original(c, n, changes={"policy_sha256": policy.identity()})
    cached = []
    def replay(c, n):
        if not cached:
            cached.append(sign(c, n))
        return cached[0]
    with server(tls_material, identities, replay, connections=2) as (endpoint, requests):
        callback = bind(plan, policy, replace(endpoint, kind=kind, timeout_ms=2000))
        observe = (clock.make_clock_interval_observer(policy=policy, request_sample=callback)
                   if kind == "clock" else observer(callback, policy=policy))
        assert observe()
        with pytest.raises(ValueError, match="challenge_identifier_mismatch|binding_mismatch"):
            observe()
        assert len(requests) == 2
        assert requests[0]["nonce"] != requests[1]["nonce"]
