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
                        with context.wrap_socket(raw, server_side=True) as conn:
                            access.require_peer(conn)
                            length = int.from_bytes(exact(conn, 4), "big")
                            assert 0 < length <= transport.MAX_REQUEST
                            data = json.loads(exact(conn, length))
                            requests.append(data)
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
    return transport.bind_provider(raw, sha256(raw).hexdigest(), policy, endpoint)


@pytest.mark.parametrize("kind", ["clock", "status"])
def test_real_tls_signed_observer(plan, sample, provider, tls_material, identities, kind):
    if kind == "clock":
        policy, sign = sample
    else:
        policy, _, sign, observer = provider
    policy = replace(policy, max_elapsed_ms=2000)
    # Status signs the original policy identity, so keep that identity.
    if kind == "status":
        policy, _, sign, observer = provider
    with server(tls_material, identities, sign, connections=2) as (endpoint, requests):
        endpoint = replace(endpoint, kind=kind)
        callback = bind(plan, policy, endpoint)
        observe = (clock.make_clock_interval_observer(policy=policy, request_sample=callback)
                   if kind == "clock" else observer(callback))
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
        transport.bind_provider(raw, pin, policy, endpoint)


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
