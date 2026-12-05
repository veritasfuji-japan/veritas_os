"""Disposable CI executor; not a production credential delivery endpoint.

The trusted harness supplies synthetic public anchors and the dedicated writer
token via stdin. A byte-only relay preserves the product's fixed loopback TLS
boundary; the reviewed CA and TLS hostname remain enforced by the executor.
"""
import asyncio
from dataclasses import asdict, replace
from datetime import timedelta
import json
import os
from pathlib import Path
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from psycopg_pool import AsyncConnectionPool
from pydantic import SecretBytes

from veritas_os.policy import keycloak_issuance_claim as issuance
from veritas_os.policy.keycloak_lab_executor import (
    KeycloakLabExecutionError, KeycloakLabExecutor, KeycloakLabWriterCredential,
)
from veritas_os.policy.live_adapter_bind_authorization_consumption_store import (
    PostgresAtomicAuthorizationConsumptionStore,
)
from veritas_os.policy.native_bind_authorization import _verified_source, verify_native_bind_authorization
from veritas_os.policy.promotion_requirement_runtime_risk import (
    build_promotion_requirement_runtime_risk_packet,
)
from veritas_os.policy.sandbox_pre_effect import SandboxClockReading, SandboxCurrentInputs
from veritas_os.storage import db
from veritas_os.tests.keycloak_issuer_process import MAX_INPUT, KEY_ID, decode, pin_issuer_public_key
from veritas_os.policy.native_issuer_trust_anchor import issuer_trust_digest

_STAGE = "startup"


def mark(stage):
    global _STAGE
    _STAGE = stage


async def relay(reader, writer, port):
    """Forward opaque TLS bytes only to the fixed disposable harness peer."""
    upstream = None
    tasks = []

    async def pump(source, destination):
        while chunk := await source.read(65536):
            destination.write(chunk)
            await destination.drain()

    try:
        remote, upstream = await asyncio.open_connection("host.docker.internal", port)
        tasks = [
            asyncio.create_task(pump(reader, upstream)),
            asyncio.create_task(pump(remote, writer)),
        ]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if upstream is not None:
            upstream.close()
        writer.close()


async def run(payload):
    mark("decode")
    assert set(payload) == {
        "password", "writer_token", "event_id", "attempt_id", "deployment",
        "anchors", "artifact", "relay_port", "alternate_artifact", "alternate_public_key",
    }
    anchors = decode(payload["anchors"])
    deployment = decode(payload["deployment"])
    assert deployment.require_issuance_claim and deployment.require_proposal_association
    port = payload["relay_port"]
    assert type(port) is int and 1024 <= port <= 65535
    source = anchors["source_inputs"]
    gov = anchors["governance_inputs"]
    trust = anchors["trust_inputs"]
    artifact = payload["artifact"]
    now = gov.verification_now + timedelta(seconds=1)
    _, _, context = _verified_source(artifact["source_runtime_risk_packet"], source, gov)
    material = SecretBytes(payload.pop("writer_token").encode("ascii"))
    resolutions = 0
    lock_calls = 0

    def clock():
        # Same explicitly synthetic fixture clock as the previous harness.
        return SandboxClockReading(now, 0, now, 0)

    def load_current(current):
        decision = {**source.expected_risk_decision, "reviewed_at": current.isoformat()}
        risk = build_promotion_requirement_runtime_risk_packet(
            source.final_recheck, decision, current,
            expected_source=gov.expected_source, expected_contract=gov.action_contract,
            expected_verified_at=source.expected_verified_at,
            expected_rechecked_at=source.expected_rechecked_at,
            current_endpoint=source.current_endpoint,
            current_credential_reference=source.current_credential_reference,
            required_credential_scope=source.required_credential_scope,
        )
        fresh = replace(source, expected_risk_decision=decision, expected_recorded_at=current)
        return SandboxCurrentInputs(fresh, gov, risk)

    async def credential():
        nonlocal resolutions
        resolutions += 1
        return KeycloakLabWriterCredential(
            material, context.credential_reference_digest,
            context.credential_scope_binding_digest, now + timedelta(seconds=15),
        )

    mark("database")
    async with AsyncConnectionPool(
        conninfo="", kwargs={
            "host": os.environ["PGHOST"], "port": os.environ["PGPORT"],
            "dbname": os.environ["PGDATABASE"], "user": os.environ["PGUSER"],
            "password": payload["password"], "connect_timeout": 5,
        }, min_size=1, max_size=2, open=False,
    ) as pool:
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT session_user, current_user, rolsuper, rolcreaterole, "
                "rolcreatedb, rolreplication, rolbypassrls FROM pg_catalog.pg_roles "
                "WHERE rolname=current_user"
            )
            assert await cursor.fetchone() == (
                os.environ["PGUSER"], os.environ["PGUSER"], False, False, False, False, False,
            )

        async def restricted_pool():
            return pool

        original_pool = db.get_pool
        original_lock = issuance._lock_keycloak_issued_authorization

        async def probe_lock(conn, **kwargs):
            nonlocal lock_calls
            cursor = await conn.execute("SELECT session_user, current_user")
            assert await cursor.fetchone() == (os.environ["PGUSER"], os.environ["PGUSER"])
            await original_lock(conn, **kwargs)
            lock_calls += 1
            # Keep the real product transaction open while the independent
            # owner harness tests both locked rows. No owner credential enters.
            print(json.dumps({"lock_probe": lock_calls}), flush=True)
            reply = await asyncio.wait_for(asyncio.to_thread(sys.stdin.readline, 16), 15)
            assert reply == "continue\n"

        db.get_pool = restricted_pool
        issuance._lock_keycloak_issued_authorization = probe_lock
        try:
            mark("relay")
            server = await asyncio.start_server(
                lambda r, w: relay(r, w, port), "127.0.0.1", deployment.tls_port,
            )
            async with server:
                executor = KeycloakLabExecutor(
                    deployment, trusted_clock=clock, load_current_inputs=load_current,
                    resolve_writer=credential,
                )

                async def execute(candidate, *, selected_executor=executor, selected_trust=trust):
                    return await selected_executor.execute(
                        candidate, event_id=payload["event_id"], attempt_id=payload["attempt_id"],
                        issuance_source_inputs=source, governance_inputs=gov, trust_inputs=selected_trust,
                    )

                mark("negative")
                signature = artifact["authorization_signature"]
                tampered = {
                    **artifact, "authorization_signature":
                    ("A" if signature[0] != "A" else "B") + signature[1:],
                }
                try:
                    await execute(tampered)
                except KeycloakLabExecutionError:
                    pass
                else:
                    raise RuntimeError("tampered authorization accepted")
                assert resolutions == 0 and lock_calls == 0
                assert await PostgresAtomicAuthorizationConsumptionStore().get(
                    artifact["authorization_id"]
                ) is None

                # Exercise the actual product boundary before the positive
                # control. The original signed artifact remains unchanged.
                assert deployment.issuer_trust_pin == issuer_trust_digest(trust)
                other_key = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
                assert other_key != trust.authorization_issuer_signature_verifier.trusted_public_keys[KEY_ID]
                replaced_key = replace(
                    trust, authorization_issuer_signature_verifier=replace(
                        trust.authorization_issuer_signature_verifier,
                        trusted_public_keys={KEY_ID: other_key},
                    ),
                )
                coordinated = pin_issuer_public_key(trust, other_key)
                assert issuer_trust_digest(coordinated) != deployment.issuer_trust_pin
                wrong_pin = "0" * 64 if deployment.issuer_trust_pin != "0" * 64 else "1" * 64
                variants = (
                    ("public_key_replaced", deployment, replaced_key),
                    ("key_and_policy_replaced", deployment, coordinated),
                    ("pin_changed", replace(deployment, issuer_trust_pin=wrong_pin), trust),
                    ("pin_removed", replace(deployment, issuer_trust_pin=None), trust),
                    ("pin_and_trust_replaced", replace(
                        deployment, issuer_trust_pin=issuer_trust_digest(coordinated),
                    ), coordinated),
                )
                trust_denials = []
                for label, config, candidate_trust in variants:
                    candidate_executor = KeycloakLabExecutor(
                        config, trusted_clock=clock, load_current_inputs=load_current,
                        resolve_writer=credential,
                    )
                    try:
                        await execute(
                            artifact, selected_executor=candidate_executor,
                            selected_trust=candidate_trust,
                        )
                    except KeycloakLabExecutionError:
                        pass
                    else:
                        raise RuntimeError("trust substitution accepted")
                    assert resolutions == 0 and lock_calls == 0
                    assert await PostgresAtomicAuthorizationConsumptionStore().get(
                        artifact["authorization_id"]
                    ) is None
                    trust_denials.append(label)
                alternate_artifact = payload["alternate_artifact"]
                alternate_key = bytes.fromhex(payload["alternate_public_key"])
                alternate_trust = pin_issuer_public_key(trust, alternate_key)
                alternate_pin = issuer_trust_digest(alternate_trust)
                assert alternate_pin != deployment.issuer_trust_pin
                assert alternate_artifact["authorization_id"] != artifact["authorization_id"]
                assert verify_native_bind_authorization(
                    alternate_artifact, **{**anchors, "trust_inputs": alternate_trust},
                ).model_dump(mode="json") == alternate_artifact
                alternate_denials = []
                for label, config, candidate_trust in (
                    ("alternate_original_trust", deployment, trust),
                    ("alternate_replaced_trust", deployment, alternate_trust),
                    ("alternate_replaced_pin_and_trust", replace(
                        deployment, issuer_trust_pin=alternate_pin,
                    ), alternate_trust),
                    ("alternate_removed_pin", replace(
                        deployment, issuer_trust_pin=None,
                    ), alternate_trust),
                ):
                    candidate_executor = KeycloakLabExecutor(
                        config, trusted_clock=clock, load_current_inputs=load_current,
                        resolve_writer=credential,
                    )
                    try:
                        await execute(
                            alternate_artifact, selected_executor=candidate_executor,
                            selected_trust=candidate_trust,
                        )
                    except KeycloakLabExecutionError:
                        pass
                    else:
                        raise RuntimeError("alternate signed authorization accepted")
                    assert resolutions == 0 and lock_calls == 0
                    assert await PostgresAtomicAuthorizationConsumptionStore().get(
                        alternate_artifact["authorization_id"]
                    ) is None
                    alternate_denials.append(label)
                print(json.dumps({
                    "alternate_denials": alternate_denials,
                    "trust_denials": trust_denials, "credential_resolutions": resolutions,
                    "lock_calls": lock_calls, "consumption_absent": True,
                }), flush=True)
                reply = await asyncio.wait_for(asyncio.to_thread(sys.stdin.readline, 16), 15)
                assert reply == "continue\n"

                mark("execute")
                result = await execute(artifact)
                assert result is not None and result.observation == "HTTP_204_UNVERIFIED"
                assert resolutions == 1 and lock_calls == 2
                mark("replay")
                try:
                    await execute(artifact)
                except KeycloakLabExecutionError as exc:
                    assert exc.reason == "ALREADY_CONSUMED"
                else:
                    raise RuntimeError("replay accepted")
                assert resolutions == 1 and lock_calls == 2
        finally:
            issuance._lock_keycloak_issued_authorization = original_lock
            db.get_pool = original_pool

    mark("report")
    return {
        "result": asdict(result), "negative_rejected": True, "replay_rejected": True,
        "credential_resolutions": resolutions, "lock_calls": lock_calls,
        "trust_denials": trust_denials, "alternate_denials": alternate_denials,
        "pid_namespace": os.readlink("/proc/self/ns/pid"),
        "mount_namespace": os.readlink("/proc/self/ns/mnt"),
        "network_namespace": os.readlink("/proc/self/ns/net"),
    }


def main():
    try:
        assert os.getuid() == os.getgid() == 65534
        for path in ("/var/run/docker.sock", "/run/read-tokens", "/run/issuer-signing-key"):
            assert not Path(path).exists()
        for name in (
            "PGPASSWORD", "VERITAS_DATABASE_URL", "KC_BOOTSTRAP_ADMIN_PASSWORD",
            "KEYCLOAK_WRITER_TOKEN", "KEYCLOAK_READER_TOKEN", "ISSUER_SIGNING_KEY",
        ):
            assert name not in os.environ
        status = dict(
            line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines()
            if ":" in line
        )
        assert int(status["CapEff"].strip(), 16) == 0
        assert status["NoNewPrivs"].strip() == "1"
        print(json.dumps({"ready": "executor"}), flush=True)
        assert sys.stdin.readline(16) == "begin\n"
        mark("stdin")
        raw = sys.stdin.readline(MAX_INPUT + 1)
        assert 0 < len(raw) <= MAX_INPUT and raw.endswith("\n")
        print(json.dumps(asyncio.run(run(json.loads(raw)))), flush=True)
        assert sys.stdin.readline(16) == "finish\n"
        print(json.dumps({"finished": "executor"}), flush=True)
    except Exception:
        # Fixed stage only: never emit exception messages, input or secrets.
        print(json.dumps({"error": "isolated_executor_failed", "stage": _STAGE}), flush=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
