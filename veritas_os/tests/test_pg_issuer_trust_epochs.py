"""Real PostgreSQL ETR-05B tests against migration 0027."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import os
from uuid import uuid4

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.policy.native_issuer_trust_epoch import (
    IssuerTrustEpoch, IssuerTrustEpochError, IssuerTrustTransition, transition_payload,
)
from veritas_os.policy import native_issuer_trust_epoch_store as trust_store
from veritas_os.policy.native_issuer_trust_epoch_store import (
    PostgresIssuerTrustEpochStore, RecoveryTrustObservation, revalidate_recovery_trust_root,
)
from veritas_os.policy.recovery_release_approval import (
    recovery_release_approval_payload, verify_recovery_release_approval,
)
from veritas_os.policy.recovery_trust_evidence import (
    RecoveryEvidenceContext, collect_signed_recovery_trust_evidence,
    verify_signed_recovery_trust_evidence,
)
from veritas_os.policy.reference_recovery_release import (
    consume_reference_recovery_release_approval,
)
from veritas_os.security.hash import sha256_hex
from veritas_os.storage import sandbox_restore

pytestmark = [
    pytest.mark.postgresql,
    pytest.mark.contention,
    pytest.mark.skipif(not os.getenv("VERITAS_DATABASE_URL"), reason="requires migrated PostgreSQL"),
]


@pytest_asyncio.fixture
async def epoch_db(monkeypatch):
    from psycopg_pool import AsyncConnectionPool
    from veritas_os.storage import db

    pool = AsyncConnectionPool(
        conninfo=db._normalize_dsn(os.environ["VERITAS_DATABASE_URL"]),
        min_size=1, max_size=8, open=False,
    )
    await pool.open(wait=True, timeout=15)

    async def get_pool():
        return pool

    monkeypatch.setattr(db, "get_pool", get_pool)
    try:
        yield pool
    finally:
        await pool.close()


def genesis():
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes_raw()
    root = IssuerTrustEpoch(str(uuid4()), 1, "a" * 64, sha256_hex(public))
    return key, public, root


async def apply(store, key, public, previous, successor, operation="ROTATE"):
    transition = IssuerTrustTransition(previous, successor, operation)
    return await store.apply(
        previous.root_id, transition, key.sign(transition_payload(transition)),
        rotation_public_key=public,
    )


@pytest.mark.asyncio
async def test_atomic_rotation_contention_and_history(epoch_db):
    key, public, root = genesis()
    store = PostgresIssuerTrustEpochStore()
    await store.bootstrap(root)
    with pytest.raises(IssuerTrustEpochError, match="^ETR_ROOT_EXISTS$"):
        await store.bootstrap(root)
    successor = replace(root, epoch=2, trust_digest="b" * 64)
    ready = asyncio.Event()

    async def contender():
        await ready.wait()
        return await apply(store, key, public, root, successor)

    tasks = [asyncio.create_task(contender()) for _ in range(32)]
    ready.set()
    results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 60)
    assert results.count(successor) == 1
    denied = [v for v in results if isinstance(v, IssuerTrustEpochError)]
    assert len(denied) == 31
    assert all(str(v) == "ETR_PREVIOUS_MISMATCH" for v in denied)
    assert await PostgresIssuerTrustEpochStore().get(root.root_id) == successor
    async with epoch_db.connection() as conn:
        cursor = await conn.execute(
            """SELECT epoch, operation, previous_digest, trust_digest, signature
               FROM public.issuer_trust_epoch_history WHERE root_id = %s ORDER BY epoch""",
            (root.root_id,),
        )
        assert await cursor.fetchall() == [
            (1, "GENESIS", None, root.trust_digest, None),
            (2, "ROTATE", root.trust_digest, successor.trust_digest,
             key.sign(transition_payload(IssuerTrustTransition(root, successor, "ROTATE")))),
        ]
    with pytest.raises(IssuerTrustEpochError, match="^ETR_RETIRED_DIGEST$"):
        await apply(store, key, public, successor, replace(
            successor, epoch=3, trust_digest=root.trust_digest,
        ))
    revoked = replace(successor, epoch=3, revoked=True)
    assert await apply(store, key, public, successor, revoked, "REVOKE") == revoked
    with pytest.raises(IssuerTrustEpochError, match="^ETR_ROOT_REVOKED$"):
        await apply(store, key, public, revoked, replace(
            revoked, epoch=4, revoked=False, trust_digest="c" * 64,
        ))
    assert await store.get(root.root_id) == revoked


@pytest.mark.asyncio
async def test_history_mutation_rejected(epoch_db):
    from psycopg.errors import InsufficientPrivilege

    _, _, root = genesis()
    store = PostgresIssuerTrustEpochStore()
    await store.bootstrap(root)
    for statement in (
        "UPDATE public.issuer_trust_epoch_history SET trust_digest = trust_digest WHERE root_id = %s",
        "DELETE FROM public.issuer_trust_epoch_history WHERE root_id = %s",
    ):
        with pytest.raises(InsufficientPrivilege, match="ETR_HISTORY_IMMUTABLE"):
            async with epoch_db.connection() as conn:
                await conn.execute(statement, (root.root_id,))
    # Roll back the attempted TRUNCATE automatically, even on a regression.
    with pytest.raises(InsufficientPrivilege, match="ETR_HISTORY_IMMUTABLE"):
        async with epoch_db.connection() as conn, conn.transaction(force_rollback=True):
            await conn.execute("TRUNCATE public.issuer_trust_epoch_history")
    assert await store.get(root.root_id) == root


@pytest.mark.asyncio
async def test_current_epoch_deployment_guard(epoch_db):
    from veritas_os.policy.keycloak_current_issuer_epoch import require_current_issuer_epoch
    from veritas_os.policy.keycloak_role_grant_binding import (
        KeycloakLabDeployment, KeycloakRoleGrantTarget, KeycloakRoleGrantBindingError,
    )

    key, public, root = genesis()
    store = PostgresIssuerTrustEpochStore()
    target = KeycloakRoleGrantTarget(
        "https://keycloak.invalid", "veritas-rehearsal-epoch",
        str(uuid4()), str(uuid4()), str(uuid4()), str(uuid4()), "role",
    )
    legacy = KeycloakLabDeployment(
        target, 18443, "test-ca", str(uuid4()), "writer",
        "audit-reader", "mapping-reader", "reference", "scope",
        require_proposal_association=True, require_issuance_claim=True,
        issuer_trust_pin=root.trust_digest,
    )
    deployment = replace(
        legacy, issuer_trust_root_id=root.root_id, issuer_trust_epoch=1,
    )
    assert deployment.digest() != legacy.digest()
    with pytest.raises(KeycloakRoleGrantBindingError):
        replace(legacy, issuer_trust_epoch=1)
    with pytest.raises(KeycloakRoleGrantBindingError):
        replace(deployment, issuer_trust_pin=None)
    await require_current_issuer_epoch(legacy)
    with pytest.raises(IssuerTrustEpochError, match="^ETR_ROOT_REQUIRED$"):
        await require_current_issuer_epoch(deployment)
    await store.bootstrap(root)
    await require_current_issuer_epoch(deployment)
    successor = replace(root, epoch=2, trust_digest="b" * 64)
    await apply(store, key, public, root, successor)
    with pytest.raises(IssuerTrustEpochError, match="^ETR_CURRENT_EPOCH_MISMATCH$"):
        await require_current_issuer_epoch(deployment)
    current = replace(deployment, issuer_trust_epoch=2, issuer_trust_pin=successor.trust_digest)
    assert current.digest() != deployment.digest()
    await require_current_issuer_epoch(current)
    with pytest.raises(IssuerTrustEpochError, match="^ETR_CURRENT_EPOCH_MISMATCH$"):
        await require_current_issuer_epoch(replace(current, issuer_trust_pin=root.trust_digest))
    await apply(store, key, public, successor, replace(successor, epoch=3, revoked=True), "REVOKE")
    with pytest.raises(IssuerTrustEpochError, match="^ETR_ROOT_REVOKED$"):
        await require_current_issuer_epoch(current)


@pytest.mark.asyncio
async def test_retired_key_history_independent_of_policy(epoch_db):
    key, public, root = genesis()
    store = PostgresIssuerTrustEpochStore()
    a, b, c = [sha256_hex(Ed25519PrivateKey.generate().public_key().public_bytes_raw()) for _ in range(3)]
    root = replace(root, issuer_key_fingerprints=(a,))
    await store.bootstrap(root)
    overlap = replace(root, epoch=2, trust_digest="b" * 64, issuer_key_fingerprints=tuple(sorted((a, b))))
    assert await apply(store, key, public, root, overlap) == overlap
    active = replace(overlap, epoch=3, trust_digest="c" * 64, issuer_key_fingerprints=(b,))
    assert await apply(store, key, public, overlap, active) == active
    for fingerprints in ((a,), tuple(sorted((a, c))), tuple(sorted((a, b)))):
        candidate = replace(active, epoch=4, trust_digest="d" * 64, issuer_key_fingerprints=fingerprints)
        with pytest.raises(IssuerTrustEpochError, match="^ETR_RETIRED_KEY$"):
            await apply(store, key, public, active, candidate)
    with pytest.raises(IssuerTrustEpochError, match="^ETR_KEY_PROFILE_MISMATCH$"):
        await apply(store, key, public, active, replace(
            active, epoch=4, trust_digest="d" * 64, issuer_key_fingerprints=(),
        ))
    assert await store.get(root.root_id) == active
    successor = replace(active, epoch=4, trust_digest="d" * 64, issuer_key_fingerprints=(c,))
    transition = IssuerTrustTransition(active, successor, "ROTATE")
    signature = key.sign(transition_payload(transition))
    altered = replace(transition, successor=replace(successor, issuer_key_fingerprints=(b,)))
    with pytest.raises(IssuerTrustEpochError, match="^ETR_TRANSITION_SIGNATURE_INVALID$"):
        await store.apply(root.root_id, altered, signature, rotation_public_key=public)
    assert await store.apply(root.root_id, transition, signature, rotation_public_key=public) == successor
    async with epoch_db.connection() as conn:
        cursor = await conn.execute(
            """SELECT epoch, issuer_key_fingerprints FROM public.issuer_trust_epoch_history
               WHERE root_id = %s ORDER BY epoch""", (root.root_id,),
        )
        assert await cursor.fetchall() == [
            (1, [a]), (2, sorted((a, b))), (3, [b]), (4, [c]),
        ]


@pytest.mark.asyncio
async def test_keyed_epoch_requires_actual_trust(epoch_db):
    from veritas_os.tests.test_live_adapter_bind_authorization import _bind_signature_setup
    from veritas_os.tests.keycloak_issuer_process import pin_issuer_public_key
    from veritas_os.policy.native_issuer_trust_anchor import issuer_key_fingerprints, issuer_trust_digest
    from veritas_os.policy.keycloak_current_issuer_epoch import require_current_issuer_epoch
    from veritas_os.policy.keycloak_role_grant_binding import KeycloakLabDeployment, KeycloakRoleGrantTarget

    _, template, signer = _bind_signature_setup()
    template = replace(template, authorization_issuer_signature_verifier=replace(
        template.authorization_issuer_signature_verifier, authorization_artifact_version="v2",
    ))
    public = signer.private_key.public_key().public_bytes_raw()
    trust = pin_issuer_public_key(template, public)
    fingerprints = issuer_key_fingerprints(trust)
    assert fingerprints == (sha256_hex(public),)
    _, _, root = genesis()
    root = replace(root, trust_digest=issuer_trust_digest(trust), issuer_key_fingerprints=fingerprints)
    store = PostgresIssuerTrustEpochStore()
    await store.bootstrap(root)
    target = KeycloakRoleGrantTarget(
        "https://keycloak.invalid", "veritas-rehearsal-keys",
        str(uuid4()), str(uuid4()), str(uuid4()), str(uuid4()), "role",
    )
    deployment = KeycloakLabDeployment(
        target, 18443, "test-ca", str(uuid4()), "writer", "audit-reader", "mapping-reader",
        "reference", "scope", require_proposal_association=True, require_issuance_claim=True,
        issuer_trust_pin=root.trust_digest, issuer_trust_root_id=root.root_id, issuer_trust_epoch=1,
    )
    await require_current_issuer_epoch(deployment, trust)
    with pytest.raises(IssuerTrustEpochError, match="^ETR_ISSUER_KEY_SET_MISMATCH$"):
        await require_current_issuer_epoch(deployment)
    alternative = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    other = pin_issuer_public_key(template, alternative)
    with pytest.raises(IssuerTrustEpochError, match="^ETR_ISSUER_KEY_SET_MISMATCH$"):
        await require_current_issuer_epoch(deployment, other)
    inconsistent = replace(root, root_id=str(uuid4()), issuer_key_fingerprints=(sha256_hex(alternative),))
    await store.bootstrap(inconsistent)
    with pytest.raises(IssuerTrustEpochError, match="^ETR_ISSUER_KEY_SET_MISMATCH$"):
        await require_current_issuer_epoch(replace(deployment, issuer_trust_root_id=inconsistent.root_id), trust)


@pytest.mark.asyncio
async def test_epoch_fence_orders_rotation_and_protected_operation(epoch_db):
    key, public, root = genesis()
    store = PostgresIssuerTrustEpochStore()
    await store.bootstrap(root)
    successor = replace(root, epoch=2, trust_digest="b" * 64)
    # Observe actual PostgreSQL blocking, not an assumed scheduling delay.
    async with store.fence(root.root_id) as current:
        assert current == root
        rotation = asyncio.create_task(apply(store, key, public, root, successor))
        try:
            async with epoch_db.connection() as observer:
                async with asyncio.timeout(4):
                    while True:
                        cursor = await observer.execute(
                            """SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                               WHERE pid <> pg_backend_pid() AND wait_event_type = 'Lock'
                               AND query LIKE '%issuer_trust_roots%FOR UPDATE%')"""
                        )
                        if await cursor.fetchone() == (True,):
                            break
                        await observer.rollback()
                        await asyncio.sleep(0.01)
            assert not rotation.done()
            assert await store.get(root.root_id) == root
        except BaseException:
            rotation.cancel()
            await asyncio.gather(rotation, return_exceptions=True)
            raise
    assert await asyncio.wait_for(rotation, 5) == successor
    async with store.fence(root.root_id) as current:
        assert current == successor
    revoked = replace(successor, epoch=3, revoked=True)
    await apply(store, key, public, successor, revoked, "REVOKE")
    async with store.fence(root.root_id) as current:
        assert current == revoked


@pytest.mark.asyncio
async def test_epoch_fence_releases_on_failure(epoch_db):
    key, public, root = genesis()
    store = PostgresIssuerTrustEpochStore()
    await store.bootstrap(root)
    with pytest.raises(RuntimeError, match="protected failure"):
        async with store.fence(root.root_id):
            raise RuntimeError("protected failure")
    successor = replace(root, epoch=2, trust_digest="b" * 64)
    assert await asyncio.wait_for(apply(store, key, public, root, successor), 5) == successor


@pytest.mark.asyncio
async def test_reference_provider_atomic_effect_and_replay(epoch_db):
    from veritas_os.policy.provider_fence_reference import (
        PostgresReferenceProvider, ProviderFenceError, ReferenceProviderCommand, command_payload,
    )

    rotation, public, root = genesis()
    issuer = Ed25519PrivateKey.generate()
    issuer_public = issuer.public_key().public_bytes_raw()
    root = replace(root, issuer_key_fingerprints=(sha256_hex(issuer_public),))
    store = PostgresIssuerTrustEpochStore()
    await store.bootstrap(root)
    provider = PostgresReferenceProvider("fixture-provider", root.root_id, issuer_public)
    command = ReferenceProviderCommand(
        provider.provider_id, root.root_id, root.epoch, root.trust_digest,
        str(uuid4()), str(uuid4()), str(uuid4()),
    )
    signature = issuer.sign(command_payload(command))
    with pytest.raises(ProviderFenceError, match="PFR_SIGNATURE_INVALID"):
        await provider.execute(replace(command, resource_id=str(uuid4())), signature)
    results = await asyncio.wait_for(asyncio.gather(
        *(provider.execute(command, signature) for _ in range(32)),
        return_exceptions=True,
    ), 60)
    receipts = [value for value in results if not isinstance(value, BaseException)]
    assert len(receipts) == 1
    assert receipts[0].request_digest == sha256_hex(command_payload(command))
    assert sum(isinstance(v, ProviderFenceError) and str(v) == "PFR_ALREADY_APPLIED" for v in results) == 31
    duplicate = replace(command, authorization_id=str(uuid4()))
    with pytest.raises(ProviderFenceError, match="PFR_ALREADY_APPLIED"):
        await provider.execute(duplicate, issuer.sign(command_payload(duplicate)))
    revoked = replace(root, epoch=2, revoked=True)
    await apply(store, rotation, public, root, revoked, "REVOKE")
    fresh = replace(command, authorization_id=str(uuid4()), business_event_id=str(uuid4()))
    with pytest.raises(ProviderFenceError, match="PFR_EPOCH_NOT_CURRENT"):
        await provider.execute(fresh, issuer.sign(command_payload(fresh)))
    async with epoch_db.connection() as conn:
        cursor = await conn.execute(
            "SELECT authorization_id::text, request_digest FROM public.provider_fence_reference_effects WHERE root_id=%s",
            (root.root_id,),
        )
        assert await cursor.fetchall() == [(command.authorization_id, receipts[0].request_digest)]


@pytest.mark.asyncio
async def test_reference_provider_revoke_first_and_unknown_issuer(epoch_db):
    from veritas_os.policy.provider_fence_reference import (
        PostgresReferenceProvider, ProviderFenceError, ReferenceProviderCommand, command_payload,
    )

    rotation, public, root = genesis()
    issuer = Ed25519PrivateKey.generate()
    other = Ed25519PrivateKey.generate()
    issuer_public = issuer.public_key().public_bytes_raw()
    root = replace(root, issuer_key_fingerprints=(sha256_hex(issuer_public),))
    store = PostgresIssuerTrustEpochStore()
    await store.bootstrap(root)
    provider = PostgresReferenceProvider("fixture-provider", root.root_id, issuer_public)
    command = ReferenceProviderCommand(
        provider.provider_id, root.root_id, root.epoch, root.trust_digest,
        str(uuid4()), str(uuid4()), str(uuid4()),
    )
    untrusted = replace(provider, issuer_public_key=other.public_key().public_bytes_raw())
    with pytest.raises(ProviderFenceError, match="PFR_ISSUER_NOT_CURRENT"):
        await untrusted.execute(command, other.sign(command_payload(command)))
    await apply(store, rotation, public, root, replace(root, epoch=2, revoked=True), "REVOKE")
    with pytest.raises(ProviderFenceError, match="PFR_EPOCH_NOT_CURRENT"):
        await provider.execute(command, issuer.sign(command_payload(command)))
    async with epoch_db.connection() as conn:
        cursor = await conn.execute(
            "SELECT count(*) FROM public.provider_fence_reference_effects WHERE root_id=%s",
            (root.root_id,),
        )
        assert await cursor.fetchone() == (0,)


async def _reference_fixture():
    from veritas_os.policy.provider_fence_reference import (
        PostgresReferenceProvider, ReferenceProviderCommand, command_payload,
    )

    rotation, public, root = genesis()
    issuer = Ed25519PrivateKey.generate()
    issuer_public = issuer.public_key().public_bytes_raw()
    root = replace(root, issuer_key_fingerprints=(sha256_hex(issuer_public),))
    store = PostgresIssuerTrustEpochStore()
    await store.bootstrap(root)
    provider = PostgresReferenceProvider("fixture-provider", root.root_id, issuer_public)
    command = ReferenceProviderCommand(
        provider.provider_id, root.root_id, root.epoch, root.trust_digest,
        str(uuid4()), str(uuid4()), str(uuid4()),
    )
    return store, rotation, public, root, provider, command, issuer.sign(command_payload(command))


async def _reference_rows(pool, root):
    async with pool.connection() as observer:
        cursor = await observer.execute(
            """SELECT authorization_id::text, request_digest
               FROM public.provider_fence_reference_effects WHERE root_id=%s""",
            (root.root_id,),
        )
        return await cursor.fetchall()


async def _terminate_reference_backend(conn):
    from psycopg import AsyncConnection
    from veritas_os.storage import db

    pid = conn.info.backend_pid
    async with await AsyncConnection.connect(
        db._normalize_dsn(os.environ["VERITAS_DATABASE_URL"]), autocommit=True,
    ) as observer:
        cursor = await observer.execute("SELECT pg_terminate_backend(%s)", (pid,))
        assert await cursor.fetchone() == (True,)
        async with asyncio.timeout(4):
            while True:
                cursor = await observer.execute(
                    "SELECT NOT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid=%s)", (pid,),
                )
                if await cursor.fetchone() == (True,):
                    return
                await asyncio.sleep(0.01)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["before_insert", "after_insert"])
async def test_reference_provider_session_loss_rolls_back(epoch_db, monkeypatch, stage):
    from contextlib import asynccontextmanager
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload

    store, rotation, public, root, provider, command, signature = await _reference_fixture()
    revoked = replace(root, epoch=2, revoked=True)
    original = PostgresIssuerTrustEpochStore.fence
    injected = []

    async def terminate_and_revoke(conn):
        await _terminate_reference_backend(conn)
        assert await apply(store, rotation, public, root, revoked, "REVOKE") == revoked
        assert await _reference_rows(epoch_db, root) == []
        injected.append(stage)

    @asynccontextmanager
    async def fault(self, root_id, *, include_connection=False):
        async with original(self, root_id, include_connection=include_connection) as (current, conn):
            assert include_connection and current == root
            if stage == "before_insert":
                await terminate_and_revoke(conn)
            yield current, conn
            if stage == "after_insert":
                # Prove INSERT succeeded on the original transaction, but is not externally visible.
                cursor = await conn.execute(
                    "SELECT request_digest FROM public.provider_fence_reference_effects WHERE authorization_id=%s",
                    (command.authorization_id,),
                )
                assert await cursor.fetchone() == (sha256_hex(command_payload(command)),)
                assert await _reference_rows(epoch_db, root) == []
                await terminate_and_revoke(conn)
                # Force the dead session to surface even if context cleanup suppresses a rollback error.
                # The real transaction must not return a receipt if commit is impossible.
    with monkeypatch.context() as patch:
        patch.setattr(PostgresIssuerTrustEpochStore, "fence", fault)
        with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
            await provider.execute(command, signature)
    assert injected == [stage]
    assert await store.get(root.root_id) == revoked
    assert await _reference_rows(epoch_db, root) == []
    with pytest.raises(ProviderFenceError, match="^PFR_EPOCH_NOT_CURRENT$"):
        await provider.execute(command, signature)
    assert await _reference_rows(epoch_db, root) == []


@pytest.mark.asyncio
async def test_reference_provider_effect_first_blocks_revocation(epoch_db, monkeypatch):
    from contextlib import asynccontextmanager
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload

    store, rotation, public, root, provider, command, signature = await _reference_fixture()
    revoked = replace(root, epoch=2, revoked=True)
    original = PostgresIssuerTrustEpochStore.fence
    entered = asyncio.Event()
    release = asyncio.Event()
    holder = []

    @asynccontextmanager
    async def pause(self, root_id, *, include_connection=False):
        async with original(self, root_id, include_connection=include_connection) as (current, conn):
            yield current, conn
            holder.append(conn.info.backend_pid)
            entered.set()
            await asyncio.wait_for(release.wait(), 10)

    with monkeypatch.context() as patch:
        patch.setattr(PostgresIssuerTrustEpochStore, "fence", pause)
        effect = asyncio.create_task(provider.execute(command, signature))
        revoke = None
        try:
            await asyncio.wait_for(entered.wait(), 5)
            assert await _reference_rows(epoch_db, root) == []
            revoke = asyncio.create_task(apply(store, rotation, public, root, revoked, "REVOKE"))
            async with epoch_db.connection() as observer:
                async with asyncio.timeout(4):
                    while True:
                        cursor = await observer.execute(
                            """SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                               WHERE wait_event_type='Lock'
                               AND query LIKE %s
                               AND %s = ANY(pg_blocking_pids(pid)))""",
                            ("%issuer_trust_roots%FOR UPDATE%", holder[0]),
                        )
                        if await cursor.fetchone() == (True,):
                            break
                        await observer.rollback()
                        await asyncio.sleep(0.01)
            assert not revoke.done()
            release.set()
            receipt = await asyncio.wait_for(effect, 5)
            assert await asyncio.wait_for(revoke, 5) == revoked
        finally:
            release.set()
            for task in (effect, revoke):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(*(t for t in (effect, revoke) if t is not None), return_exceptions=True)
    assert receipt.request_digest == sha256_hex(command_payload(command))
    assert await store.get(root.root_id) == revoked
    assert await _reference_rows(epoch_db, root) == [(command.authorization_id, receipt.request_digest)]
    with pytest.raises(ProviderFenceError, match="^PFR_EPOCH_NOT_CURRENT$"):
        await provider.execute(command, signature)


@pytest.mark.asyncio
async def test_reference_provider_commit_response_loss_no_duplicate(epoch_db, monkeypatch):
    from contextlib import asynccontextmanager
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload

    store, rotation, public, root, provider, command, signature = await _reference_fixture()
    original = PostgresIssuerTrustEpochStore.fence
    digest = sha256_hex(command_payload(command))
    observed = []

    @asynccontextmanager
    async def lose_response(self, root_id, *, include_connection=False):
        async with original(self, root_id, include_connection=include_connection) as value:
            yield value
        # Actual commit has completed. Model loss of the provider response,
        # not a wire-level PostgreSQL COMMIT acknowledgement loss.
        assert await _reference_rows(epoch_db, root) == [(command.authorization_id, digest)]
        observed.append(True)
        raise OSError("fixture: committed effect response lost")

    with monkeypatch.context() as patch:
        patch.setattr(PostgresIssuerTrustEpochStore, "fence", lose_response)
        with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
            await provider.execute(command, signature)
    assert observed == [True]
    with pytest.raises(ProviderFenceError, match="^PFR_ALREADY_APPLIED$"):
        await provider.execute(command, signature)
    revoked = replace(root, epoch=2, revoked=True)
    assert await apply(store, rotation, public, root, revoked, "REVOKE") == revoked
    with pytest.raises(ProviderFenceError, match="^PFR_EPOCH_NOT_CURRENT$"):
        await provider.execute(command, signature)
    assert await _reference_rows(epoch_db, root) == [(command.authorization_id, digest)]


@pytest.mark.asyncio
async def test_reference_provider_ledger_immutable(epoch_db):
    from psycopg.errors import InsufficientPrivilege

    _, _, _, root, provider, command, signature = await _reference_fixture()
    receipt = await provider.execute(command, signature)
    for statement, params in (
        ("UPDATE public.provider_fence_reference_effects SET resource_id=resource_id WHERE root_id=%s", (root.root_id,)),
        ("DELETE FROM public.provider_fence_reference_effects WHERE root_id=%s", (root.root_id,)),
        ("TRUNCATE public.provider_fence_reference_effects", ()),
    ):
        with pytest.raises(InsufficientPrivilege, match="PFR_EFFECT_IMMUTABLE"):
            async with epoch_db.connection() as conn, conn.transaction(force_rollback=True):
                await conn.execute(statement, params)
    assert await _reference_rows(epoch_db, root) == [(command.authorization_id, receipt.request_digest)]


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["epoch_gap", "digest_mismatch", "key_mismatch", "revocation_mismatch", "history_gap", "broken_link"])
async def test_issuer_history_integrity_blocks_corruption(epoch_db, fault):
    from veritas_os.policy.provider_fence_reference import ProviderFenceError

    store, rotation, public, root, provider, command, signature = await _reference_fixture()
    # Use a signed rotation retaining the fixture issuer.
    successor = replace(root, epoch=2, trust_digest="b" * 64)
    # The old command must encounter the integrity guard before the epoch check.
    assert await apply(store, rotation, public, root, successor) == successor
    assert await store.get(root.root_id) == successor
    async with store.fence(root.root_id) as current:
        assert current == successor

    # Deliberately corrupt one side of the state/history pair in the disposable CI DB.
    # Privileged trigger bypass is a test fixture, not an attacker capability claim.
    async with epoch_db.connection() as conn, conn.transaction():
        if fault == "epoch_gap":
            await conn.execute("UPDATE public.issuer_trust_roots SET epoch=3 WHERE root_id=%s", (root.root_id,))
        elif fault == "digest_mismatch":
            await conn.execute("UPDATE public.issuer_trust_roots SET trust_digest=%s WHERE root_id=%s",
                               ("c" * 64, root.root_id))
        elif fault == "key_mismatch":
            await conn.execute("UPDATE public.issuer_trust_roots SET issuer_key_fingerprints=%s WHERE root_id=%s",
                               (["d" * 64], root.root_id))
        elif fault == "revocation_mismatch":
            await conn.execute("UPDATE public.issuer_trust_roots SET revoked=true WHERE root_id=%s", (root.root_id,))
        else:
            await conn.execute("ALTER TABLE public.issuer_trust_epoch_history DISABLE TRIGGER issuer_trust_history_immutable")
            if fault == "history_gap":
                await conn.execute("DELETE FROM public.issuer_trust_epoch_history WHERE root_id=%s AND epoch=1",
                                   (root.root_id,))
            else:
                await conn.execute("UPDATE public.issuer_trust_epoch_history SET previous_digest=%s WHERE root_id=%s AND epoch=2",
                                   ("c" * 64, root.root_id))
            await conn.execute("ALTER TABLE public.issuer_trust_epoch_history ENABLE TRIGGER issuer_trust_history_immutable")
    error = "^ETR_HISTORY_INCONSISTENT$"
    with pytest.raises(IssuerTrustEpochError, match=error):
        await store.get(root.root_id)
    with pytest.raises(IssuerTrustEpochError, match=error):
        async with store.fence(root.root_id):
            pytest.fail("corrupt fence yielded")
    with pytest.raises(IssuerTrustEpochError, match=error):
        await apply(store, rotation, public, successor, replace(successor, epoch=3, revoked=True), "REVOKE")
    with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
        await provider.execute(command, signature)
    assert await _reference_rows(epoch_db, root) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("keyed", [False, True], ids=["v1", "v2"])
async def test_authenticated_history_valid_transitions(epoch_db, keyed):
    from veritas_os.policy.native_issuer_trust_epoch_store import IssuerHistoryAnchor

    key, public, root = genesis()
    if keyed:
        root = replace(root, issuer_key_fingerprints=(sha256_hex(public),))
    anchor = IssuerHistoryAnchor(root, public)
    store = PostgresIssuerTrustEpochStore(anchor, True)
    await store.bootstrap(root)
    rotated = replace(root, epoch=2, trust_digest="b" * 64)
    assert await apply(store, key, public, root, rotated) == rotated
    assert await store.get(root.root_id) == rotated
    async with store.fence(root.root_id) as current:
        assert current == rotated
    revoked = replace(rotated, epoch=3, revoked=True)
    assert await apply(store, key, public, rotated, revoked, "REVOKE") == revoked
    assert await store.get(root.root_id) == revoked


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["signature", "foreign_signer", "rotation_digest", "coordinated_digest", "genesis"])
async def test_authenticated_history_rejects_forgery(epoch_db, fault):
    from veritas_os.policy.native_issuer_trust_epoch_store import IssuerHistoryAnchor
    from veritas_os.policy.provider_fence_reference import (
        PostgresReferenceProvider, ProviderFenceError, ReferenceProviderCommand, command_payload,
    )

    rotation, public, root = genesis()
    issuer = Ed25519PrivateKey.generate()
    issuer_public = issuer.public_key().public_bytes_raw()
    root = replace(root, issuer_key_fingerprints=(sha256_hex(issuer_public),))
    anchor = IssuerHistoryAnchor(root, public)
    store = PostgresIssuerTrustEpochStore(anchor, True)
    await store.bootstrap(root)
    successor = replace(root, epoch=2, trust_digest="b" * 64)
    assert await apply(store, rotation, public, root, successor) == successor
    provider = PostgresReferenceProvider("fixture-provider", root.root_id, issuer_public, anchor, True)
    expected_current = successor
    async with epoch_db.connection() as conn, conn.transaction():
        await conn.execute("ALTER TABLE public.issuer_trust_epoch_history DISABLE TRIGGER issuer_trust_history_immutable")
        if fault in ("signature", "foreign_signer"):
            bad = bytes(64) if fault == "signature" else Ed25519PrivateKey.generate().sign(
                transition_payload(IssuerTrustTransition(root, successor, "ROTATE")),
            )
            await conn.execute("UPDATE public.issuer_trust_epoch_history SET signature=%s WHERE root_id=%s AND epoch=2",
                               (bad, root.root_id))
        elif fault == "rotation_digest":
            expected_current = replace(successor, rotation_key_digest="d" * 64)
            await conn.execute("UPDATE public.issuer_trust_roots SET rotation_key_digest=%s WHERE root_id=%s",
                               (expected_current.rotation_key_digest, root.root_id))
        elif fault == "coordinated_digest":
            expected_current = replace(successor, trust_digest="c" * 64)
            await conn.execute("UPDATE public.issuer_trust_roots SET trust_digest=%s WHERE root_id=%s",
                               (expected_current.trust_digest, root.root_id))
            await conn.execute("UPDATE public.issuer_trust_epoch_history SET trust_digest=%s WHERE root_id=%s AND epoch=2",
                               (expected_current.trust_digest, root.root_id))
        else:
            await conn.execute("UPDATE public.issuer_trust_epoch_history SET trust_digest=%s WHERE root_id=%s AND epoch=1",
                               ("e" * 64, root.root_id))
            await conn.execute("UPDATE public.issuer_trust_epoch_history SET previous_digest=%s WHERE root_id=%s AND epoch=2",
                               ("e" * 64, root.root_id))
        await conn.execute("ALTER TABLE public.issuer_trust_epoch_history ENABLE TRIGGER issuer_trust_history_immutable")
    # Structural-only verification accepts these coherent fixtures; authenticated mode must not.
    assert await PostgresIssuerTrustEpochStore().get(root.root_id) == expected_current
    error = "^ETR_HISTORY_ANCHOR_MISMATCH$" if fault in ("rotation_digest", "genesis") else "^ETR_HISTORY_SIGNATURE_INVALID$"
    with pytest.raises(IssuerTrustEpochError, match=error):
        await store.get(root.root_id)
    with pytest.raises(IssuerTrustEpochError, match=error):
        async with store.fence(root.root_id):
            pytest.fail("forged history yielded a fence")
    with pytest.raises(IssuerTrustEpochError, match=error):
        await apply(store, rotation, public, successor, replace(successor, epoch=3, revoked=True), "REVOKE")
    command = ReferenceProviderCommand(
        provider.provider_id, root.root_id, expected_current.epoch, expected_current.trust_digest,
        str(uuid4()), str(uuid4()), str(uuid4()),
    )
    signature = issuer.sign(command_payload(command))
    with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
        await provider.execute(command, signature)
    assert await _reference_rows(epoch_db, root) == []


@pytest.mark.asyncio
async def test_authenticated_history_requires_anchor_and_provider_positive(epoch_db):
    from veritas_os.policy.native_issuer_trust_epoch_store import IssuerHistoryAnchor
    from veritas_os.policy.provider_fence_reference import (
        PostgresReferenceProvider, ProviderFenceError, ReferenceProviderCommand, command_payload,
    )

    rotation, public, root = genesis()
    issuer = Ed25519PrivateKey.generate()
    issuer_public = issuer.public_key().public_bytes_raw()
    root = replace(root, issuer_key_fingerprints=(sha256_hex(issuer_public),))
    with pytest.raises(IssuerTrustEpochError, match="ETR_HISTORY_ANCHOR_REQUIRED"):
        PostgresIssuerTrustEpochStore(require_authenticated_history=True)
    with pytest.raises(ProviderFenceError, match="PFR_HISTORY_ANCHOR_INVALID"):
        PostgresReferenceProvider("fixture-provider", root.root_id, issuer_public, require_authenticated_history=True)
    with pytest.raises(IssuerTrustEpochError, match="ETR_HISTORY_ANCHOR_INVALID"):
        IssuerHistoryAnchor(root, issuer_public)
    anchor = IssuerHistoryAnchor(root, public)
    store = PostgresIssuerTrustEpochStore(anchor, True)
    await store.bootstrap(root)
    successor = replace(root, epoch=2, trust_digest="b" * 64)
    with pytest.raises(IssuerTrustEpochError, match="ETR_HISTORY_ANCHOR_MISMATCH"):
        await store.apply(root.root_id, IssuerTrustTransition(root, successor, "ROTATE"), bytes(64),
                          rotation_public_key=issuer_public)
    await apply(store, rotation, public, root, successor)
    provider = PostgresReferenceProvider("fixture-provider", root.root_id, issuer_public, anchor, True)
    command = ReferenceProviderCommand(
        provider.provider_id, root.root_id, successor.epoch, successor.trust_digest,
        str(uuid4()), str(uuid4()), str(uuid4()),
    )
    receipt = await provider.execute(command, issuer.sign(command_payload(command)))
    assert await _reference_rows(epoch_db, root) == [(command.authorization_id, receipt.request_digest)]


async def _anchored_reference_fixture():
    from veritas_os.policy.native_issuer_trust_epoch_store import IssuerHistoryAnchor
    from veritas_os.policy.provider_fence_reference import (
        PostgresReferenceProvider, ReferenceProviderCommand,
    )

    rotation, public, root = genesis()
    issuer = Ed25519PrivateKey.generate()
    issuer_public = issuer.public_key().public_bytes_raw()
    root = replace(root, issuer_key_fingerprints=(sha256_hex(issuer_public),))
    anchor = IssuerHistoryAnchor(root, public)
    store = PostgresIssuerTrustEpochStore(anchor, True)
    await store.bootstrap(root)
    provider = PostgresReferenceProvider("fixture-provider", root.root_id, issuer_public, anchor, True)
    command = ReferenceProviderCommand(
        provider.provider_id, root.root_id, root.epoch, root.trust_digest,
        str(uuid4()), str(uuid4()), str(uuid4()),
    )
    return store, rotation, public, root, provider, command, issuer


@pytest.mark.asyncio
async def test_reference_reconcile_response_loss_and_revocation(epoch_db, monkeypatch):
    from contextlib import asynccontextmanager
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload

    store, rotation, public, root, provider, command, issuer = await _anchored_reference_fixture()
    signature = issuer.sign(command_payload(command))
    digest = sha256_hex(command_payload(command))
    original = PostgresIssuerTrustEpochStore.fence
    observed = []

    @asynccontextmanager
    async def lose_response(self, root_id, *, include_connection=False):
        async with original(self, root_id, include_connection=include_connection) as value:
            yield value
        assert await _reference_rows(epoch_db, root) == [(command.authorization_id, digest)]
        observed.append(True)
        raise OSError("fixture: committed provider response lost")

    with monkeypatch.context() as patch:
        patch.setattr(PostgresIssuerTrustEpochStore, "fence", lose_response)
        with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
            await provider.execute(command, signature)
    assert observed == [True]
    first = await provider.reconcile(command, signature)
    assert first.status == "VERIFIED" and first.receipt is not None
    assert first.receipt.request_digest == digest
    # Retire the original issuer, then revoke the entire root.
    next_issuer = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    rotated = replace(root, epoch=2, trust_digest="b" * 64,
                      issuer_key_fingerprints=(sha256_hex(next_issuer),))
    await apply(store, rotation, public, root, rotated)
    assert await provider.reconcile(command, signature) == first
    await apply(store, rotation, public, rotated, replace(rotated, epoch=3, revoked=True), "REVOKE")
    assert await provider.reconcile(command, signature) == first
    with pytest.raises(ProviderFenceError, match="^PFR_EPOCH_NOT_CURRENT$"):
        await provider.execute(command, signature)
    assert await _reference_rows(epoch_db, root) == [(command.authorization_id, digest)]


@pytest.mark.asyncio
@pytest.mark.parametrize("field", [
    "authorization_id", "business_event_id", "resource_id", "request_digest",
    "provider_id", "epoch", "trust_digest", "root_id",
])
async def test_reference_reconcile_rejects_ledger_mismatch(epoch_db, field):
    from veritas_os.policy.provider_fence_reference import command_payload

    _, _, _, root, provider, command, issuer = await _anchored_reference_fixture()
    signature = issuer.sign(command_payload(command))
    await provider.execute(command, signature)
    # Fixed SQL statements only. Privileged mutation is disposable test setup.
    statements = {
        "authorization_id": ("UPDATE public.provider_fence_reference_effects SET authorization_id=%s WHERE authorization_id=%s", str(uuid4())),
        "business_event_id": ("UPDATE public.provider_fence_reference_effects SET business_event_id=%s WHERE authorization_id=%s", str(uuid4())),
        "resource_id": ("UPDATE public.provider_fence_reference_effects SET resource_id=%s WHERE authorization_id=%s", str(uuid4())),
        "request_digest": ("UPDATE public.provider_fence_reference_effects SET request_digest=%s WHERE authorization_id=%s", "c" * 64),
        "provider_id": ("UPDATE public.provider_fence_reference_effects SET provider_id=%s WHERE authorization_id=%s", "foreign-provider"),
        "epoch": ("UPDATE public.provider_fence_reference_effects SET epoch=%s WHERE authorization_id=%s", 2),
        "trust_digest": ("UPDATE public.provider_fence_reference_effects SET trust_digest=%s WHERE authorization_id=%s", "c" * 64),
    }
    if field == "root_id":
        _, _, foreign_root = genesis()
        await PostgresIssuerTrustEpochStore().bootstrap(foreign_root)
        statements[field] = ("UPDATE public.provider_fence_reference_effects SET root_id=%s WHERE authorization_id=%s", foreign_root.root_id)
    statement, value = statements[field]
    async with epoch_db.connection() as conn, conn.transaction():
        await conn.execute("ALTER TABLE public.provider_fence_reference_effects DISABLE TRIGGER provider_fence_reference_immutable")
        await conn.execute(statement, (value, command.authorization_id))
        await conn.execute("ALTER TABLE public.provider_fence_reference_effects ENABLE TRIGGER provider_fence_reference_immutable")
    result = await provider.reconcile(command, signature)
    assert result.status == "BLOCK" and result.reason == "PFR_EFFECT_EVIDENCE_MISMATCH"
    assert result.receipt is None
    async with epoch_db.connection() as conn:
        cursor = await conn.execute(
            """SELECT count(*) FROM public.provider_fence_reference_effects
               WHERE authorization_id=%s OR (provider_id=%s AND business_event_id=%s)""",
            (command.authorization_id, command.provider_id, command.business_event_id),
        )
        assert await cursor.fetchone() == (1,)


@pytest.mark.asyncio
async def test_reference_reconcile_missing_and_identity_collision(epoch_db):
    from veritas_os.policy.provider_fence_reference import command_payload

    _, _, _, root, provider, command, issuer = await _anchored_reference_fixture()
    signature = issuer.sign(command_payload(command))
    missing = await provider.reconcile(command, signature)
    assert (missing.status, missing.reason, missing.receipt) == ("UNKNOWN", "PFR_EFFECT_NOT_OBSERVED", None)
    assert await _reference_rows(epoch_db, root) == []
    receipt = await provider.execute(command, signature)
    for collision in (replace(command, authorization_id=str(uuid4())), replace(command, business_event_id=str(uuid4()))):
        result = await provider.reconcile(collision, issuer.sign(command_payload(collision)))
        assert (result.status, result.reason, result.receipt) == ("BLOCK", "PFR_EFFECT_EVIDENCE_MISMATCH", None)
    assert await _reference_rows(epoch_db, root) == [(command.authorization_id, receipt.request_digest)]


@pytest.mark.asyncio
async def test_reference_reconcile_invalid_authority_and_unavailable(epoch_db, monkeypatch):
    from veritas_os.policy.provider_fence_reference import command_payload
    from veritas_os.storage import db

    store, rotation, public, root, provider, command, issuer = await _anchored_reference_fixture()
    signature = issuer.sign(command_payload(command))
    receipt = await provider.execute(command, signature)
    invalid = await provider.reconcile(command, bytes(64))
    assert (invalid.status, invalid.reason) == ("BLOCK", "PFR_SIGNATURE_INVALID")
    foreign = replace(command, provider_id="foreign-provider")
    invalid = await provider.reconcile(foreign, issuer.sign(command_payload(foreign)))
    assert (invalid.status, invalid.reason) == ("BLOCK", "PFR_DEPLOYMENT_MISMATCH")
    future = replace(command, epoch=2)
    invalid = await provider.reconcile(future, issuer.sign(command_payload(future)))
    assert (invalid.status, invalid.reason) == ("BLOCK", "PFR_HISTORICAL_AUTHORITY_MISMATCH")
    legacy = replace(provider, history_anchor=None, require_authenticated_history=False)
    unknown = await legacy.reconcile(command, signature)
    assert (unknown.status, unknown.reason) == ("UNKNOWN", "PFR_HISTORY_ANCHOR_REQUIRED")
    revoked = replace(root, epoch=2, revoked=True)
    await apply(store, rotation, public, root, revoked, "REVOKE")
    invalid = await provider.reconcile(future, issuer.sign(command_payload(future)))
    assert (invalid.status, invalid.reason) == ("BLOCK", "PFR_HISTORICAL_AUTHORITY_MISMATCH")

    async def unavailable():
        raise OSError("fixture: database unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(db, "get_pool", unavailable)
        unknown = await provider.reconcile(command, signature)
        assert (unknown.status, unknown.reason, unknown.receipt) == ("UNKNOWN", "PFR_RECONCILIATION_UNAVAILABLE", None)
    assert await _reference_rows(epoch_db, root) == [(command.authorization_id, receipt.request_digest)]


def _checkpoint_fixture(anchor, transitions=()):
    from veritas_os.policy.native_issuer_trust_epoch_store import (
        IssuerHistoryCheckpoint, issuer_history_digest,
    )

    root = anchor.genesis
    rows = [[1, None, root.trust_digest, "GENESIS", None, list(root.issuer_key_fingerprints)]]
    for transition, signature in transitions:
        successor = transition.successor
        rows.append([
            successor.epoch, transition.previous.trust_digest, successor.trust_digest,
            transition.operation, signature.hex(), list(successor.issuer_key_fingerprints),
        ])
    return IssuerHistoryCheckpoint(root.root_id, len(rows), issuer_history_digest(anchor, rows))


@pytest.mark.asyncio
async def test_history_checkpoint_valid_prefix_and_extension(epoch_db):
    store, rotation, public, root, provider, command, issuer = await _anchored_reference_fixture()
    from veritas_os.policy.provider_fence_reference import command_payload

    rotated = replace(root, epoch=2, trust_digest="b" * 64)
    transition = IssuerTrustTransition(root, rotated, "ROTATE")
    signature = rotation.sign(transition_payload(transition))
    checkpoint = _checkpoint_fixture(provider.history_anchor, [(transition, signature)])
    await apply(store, rotation, public, root, rotated)
    pinned = replace(store, history_checkpoint=checkpoint, require_history_checkpoint=True)
    guarded = replace(provider, history_checkpoint=checkpoint, require_history_checkpoint=True)
    assert await pinned.get(root.root_id) == rotated
    command = replace(command, epoch=2, trust_digest=rotated.trust_digest)
    signed = issuer.sign(command_payload(command))
    receipt = await guarded.execute(command, signed)
    assert (await guarded.reconcile(command, signed)).status == "VERIFIED"
    revoked = replace(rotated, epoch=3, revoked=True)
    assert await apply(pinned, rotation, public, rotated, revoked, "REVOKE") == revoked
    assert await pinned.get(root.root_id) == revoked
    assert (await guarded.reconcile(command, signed)).status == "VERIFIED"
    assert await _reference_rows(epoch_db, root) == [(command.authorization_id, receipt.request_digest)]


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["epoch_rollback", "revocation_rollback", "signed_fork", "digest_mismatch"])
async def test_history_checkpoint_rejects_coherent_restore(epoch_db, fault):
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload

    store, rotation, public, root, provider, command, issuer = await _anchored_reference_fixture()
    rotated = replace(root, epoch=2, trust_digest="b" * 64)
    transition = IssuerTrustTransition(root, rotated, "ROTATE")
    signature = rotation.sign(transition_payload(transition))
    await apply(store, rotation, public, root, rotated)
    transitions = [(transition, signature)]
    current = rotated
    if fault == "revocation_rollback":
        revoked = replace(rotated, epoch=3, revoked=True)
        revoke = IssuerTrustTransition(rotated, revoked, "REVOKE")
        transitions.append((revoke, rotation.sign(transition_payload(revoke))))
        await apply(store, rotation, public, rotated, revoked, "REVOKE")
        current = revoked
    checkpoint = _checkpoint_fixture(provider.history_anchor, transitions)
    if fault == "digest_mismatch":
        checkpoint = replace(checkpoint, history_digest="0" * 64)
    elif fault != "digest_mismatch":
        async with epoch_db.connection() as conn, conn.transaction():
            await conn.execute("ALTER TABLE public.issuer_trust_epoch_history DISABLE TRIGGER issuer_trust_history_immutable")
            if fault in ("epoch_rollback", "revocation_rollback"):
                current = root if fault == "epoch_rollback" else rotated
                await conn.execute("DELETE FROM public.issuer_trust_epoch_history WHERE root_id=%s AND epoch>%s",
                                   (root.root_id, current.epoch))
            else:
                current = replace(rotated, trust_digest="c" * 64)
                fork = IssuerTrustTransition(root, current, "ROTATE")
                fork_signature = rotation.sign(transition_payload(fork))
                await conn.execute(
                    """UPDATE public.issuer_trust_epoch_history SET trust_digest=%s, signature=%s
                       WHERE root_id=%s AND epoch=2""",
                    (current.trust_digest, fork_signature, root.root_id),
                )
            await conn.execute(
                """UPDATE public.issuer_trust_roots SET epoch=%s, trust_digest=%s, revoked=%s
                   WHERE root_id=%s""",
                (current.epoch, current.trust_digest, current.revoked, root.root_id),
            )
            await conn.execute("ALTER TABLE public.issuer_trust_epoch_history ENABLE TRIGGER issuer_trust_history_immutable")
    # Even authenticated history alone accepts a valid rollback/fork.
    assert await store.get(root.root_id) == current
    pinned = replace(store, history_checkpoint=checkpoint, require_history_checkpoint=True)
    guarded = replace(provider, history_checkpoint=checkpoint, require_history_checkpoint=True)
    error = "^ETR_CHECKPOINT_ROLLBACK$" if fault.endswith("rollback") else "^ETR_CHECKPOINT_MISMATCH$"
    with pytest.raises(IssuerTrustEpochError, match=error):
        await pinned.get(root.root_id)
    with pytest.raises(IssuerTrustEpochError, match=error):
        async with pinned.fence(root.root_id):
            pytest.fail("checkpoint mismatch yielded a fence")
    with pytest.raises(IssuerTrustEpochError, match=error):
        await apply(pinned, rotation, public, current, replace(current, epoch=current.epoch+1, revoked=True), "REVOKE")
    command = replace(command, epoch=current.epoch, trust_digest=current.trust_digest)
    signed = issuer.sign(command_payload(command))
    with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
        await guarded.execute(command, signed)
    observation = await guarded.reconcile(command, signed)
    assert (observation.status, observation.reason, observation.receipt) == (
        "UNKNOWN", "PFR_RECONCILIATION_UNAVAILABLE", None,
    )
    assert await _reference_rows(epoch_db, root) == []


@pytest.mark.asyncio
async def test_history_checkpoint_required_and_wrong_root(epoch_db):
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload

    store, rotation, public, root, provider, command, issuer = await _anchored_reference_fixture()
    with pytest.raises(IssuerTrustEpochError, match="^ETR_CHECKPOINT_REQUIRED$"):
        replace(store, require_history_checkpoint=True)
    with pytest.raises(ProviderFenceError, match="^PFR_HISTORY_CHECKPOINT_INVALID$"):
        replace(provider, require_history_checkpoint=True)
    checkpoint = _checkpoint_fixture(provider.history_anchor)
    wrong = replace(checkpoint, root_id=str(uuid4()))
    with pytest.raises(IssuerTrustEpochError, match="^ETR_CHECKPOINT_MISMATCH$"):
        replace(store, history_checkpoint=wrong)
    with pytest.raises(ProviderFenceError, match="^PFR_HISTORY_CHECKPOINT_INVALID$"):
        replace(provider, history_checkpoint=wrong)
    pinned = replace(store, history_checkpoint=checkpoint, require_history_checkpoint=True)
    guarded = replace(provider, history_checkpoint=checkpoint, require_history_checkpoint=True)
    assert await pinned.get(root.root_id) == root
    signed = issuer.sign(command_payload(command))
    observation = await guarded.reconcile(command, signed)
    assert (observation.status, observation.reason, observation.receipt) == (
        "UNKNOWN", "PFR_EFFECT_NOT_OBSERVED", None,
    )
    # A real prior effect disappearing is still UNKNOWN, not retry authority.
    await guarded.execute(command, signed)
    async with epoch_db.connection() as conn, conn.transaction():
        await conn.execute("ALTER TABLE public.provider_fence_reference_effects DISABLE TRIGGER provider_fence_reference_immutable")
        await conn.execute("DELETE FROM public.provider_fence_reference_effects WHERE authorization_id=%s",
                           (command.authorization_id,))
        await conn.execute("ALTER TABLE public.provider_fence_reference_effects ENABLE TRIGGER provider_fence_reference_immutable")
    assert await guarded.reconcile(command, signed) == observation
    assert await _reference_rows(epoch_db, root) == []


@pytest.mark.asyncio
async def test_history_checkpoint_bootstrap_cannot_recreate_older_root(epoch_db):
    from veritas_os.policy.native_issuer_trust_epoch_store import IssuerHistoryAnchor

    rotation, public, root = genesis()
    anchor = IssuerHistoryAnchor(root, public)
    rotated = replace(root, epoch=2, trust_digest="b" * 64)
    transition = IssuerTrustTransition(root, rotated, "ROTATE")
    checkpoint = _checkpoint_fixture(anchor, [(transition, rotation.sign(transition_payload(transition)))])
    pinned = PostgresIssuerTrustEpochStore(anchor, True, checkpoint, True)
    with pytest.raises(IssuerTrustEpochError, match="^ETR_CHECKPOINT_ROLLBACK$"):
        await pinned.bootstrap(root)
    with pytest.raises(IssuerTrustEpochError, match="^ETR_ROOT_REQUIRED$"):
        await pinned.get(root.root_id)
    genesis_checkpoint = _checkpoint_fixture(anchor)
    genesis_store = replace(pinned, history_checkpoint=genesis_checkpoint)
    await genesis_store.bootstrap(root)
    assert await genesis_store.get(root.root_id) == root


@pytest.mark.asyncio
async def test_integrated_checkpoint_effect_lifecycle(epoch_db, monkeypatch):
    """One strict profile across commit, response loss, rotation and revocation."""
    from contextlib import asynccontextmanager
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload

    store, rotation, public, root, provider, command, issuer = await _anchored_reference_fixture()
    checkpoint = _checkpoint_fixture(provider.history_anchor)
    pinned = replace(store, history_checkpoint=checkpoint, require_history_checkpoint=True)
    guarded = replace(provider, history_checkpoint=checkpoint, require_history_checkpoint=True)
    signed = issuer.sign(command_payload(command))
    digest = sha256_hex(command_payload(command))
    original = PostgresIssuerTrustEpochStore.fence
    observed = []

    @asynccontextmanager
    async def lost_response(self, root_id, *, include_connection=False):
        assert self.history_checkpoint == checkpoint and self.require_history_checkpoint
        async with original(self, root_id, include_connection=include_connection) as value:
            yield value
        assert await _reference_rows(epoch_db, root) == [(command.authorization_id, digest)]
        observed.append(True)
        raise OSError("fixture: provider response lost after commit")

    with monkeypatch.context() as patch:
        patch.setattr(PostgresIssuerTrustEpochStore, "fence", lost_response)
        with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
            await guarded.execute(command, signed)
    assert observed == [True]
    evidence = await guarded.reconcile(command, signed)
    assert evidence.status == "VERIFIED" and evidence.receipt is not None
    assert evidence.receipt.request_digest == digest
    with pytest.raises(ProviderFenceError, match="^PFR_ALREADY_APPLIED$"):
        await guarded.execute(command, signed)
    next_issuer = Ed25519PrivateKey.generate()
    next_public = next_issuer.public_key().public_bytes_raw()
    rotated = replace(root, epoch=2, trust_digest="b" * 64,
                      issuer_key_fingerprints=(sha256_hex(next_public),))
    transition = IssuerTrustTransition(root, rotated, "ROTATE")
    await apply(pinned, rotation, public, root, rotated)
    advanced = _checkpoint_fixture(provider.history_anchor, [
        (transition, rotation.sign(transition_payload(transition))),
    ])
    pinned = replace(pinned, history_checkpoint=advanced)
    guarded = replace(guarded, history_checkpoint=advanced)
    assert await guarded.reconcile(command, signed) == evidence
    with pytest.raises(ProviderFenceError, match="^PFR_EPOCH_NOT_CURRENT$"):
        await guarded.execute(command, signed)
    next_provider = replace(guarded, issuer_public_key=next_public)
    next_command = replace(command, epoch=2, trust_digest=rotated.trust_digest,
                           authorization_id=str(uuid4()), business_event_id=str(uuid4()))
    next_signed = next_issuer.sign(command_payload(next_command))
    next_receipt = await next_provider.execute(next_command, next_signed)
    revoked = replace(rotated, epoch=3, revoked=True)
    await apply(pinned, rotation, public, rotated, revoked, "REVOKE")
    assert await guarded.reconcile(command, signed) == evidence
    assert (await next_provider.reconcile(next_command, next_signed)).receipt == next_receipt
    with pytest.raises(ProviderFenceError, match="^PFR_EPOCH_NOT_CURRENT$"):
        await next_provider.execute(next_command, next_signed)
    assert set(await _reference_rows(epoch_db, root)) == {
        (command.authorization_id, digest),
        (next_command.authorization_id, next_receipt.request_digest),
    }


@pytest.mark.asyncio
async def test_integrated_checkpoint_session_loss_and_revocation(epoch_db, monkeypatch):
    """A strict-profile fence loses its real DB session before commit."""
    from contextlib import asynccontextmanager
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload

    store, rotation, public, root, provider, command, issuer = await _anchored_reference_fixture()
    checkpoint = _checkpoint_fixture(provider.history_anchor)
    pinned = replace(store, history_checkpoint=checkpoint, require_history_checkpoint=True)
    guarded = replace(provider, history_checkpoint=checkpoint, require_history_checkpoint=True)
    signed = issuer.sign(command_payload(command))
    original = PostgresIssuerTrustEpochStore.fence
    revoked = replace(root, epoch=2, revoked=True)
    observed = []

    @asynccontextmanager
    async def lost_session(self, root_id, *, include_connection=False):
        assert self.history_checkpoint == checkpoint and self.require_history_checkpoint
        async with original(self, root_id, include_connection=include_connection) as (current, conn):
            assert current == root
            yield current, conn
            await _terminate_reference_backend(conn)
            assert await apply(pinned, rotation, public, root, revoked, "REVOKE") == revoked
            observed.append(True)

    with monkeypatch.context() as patch:
        patch.setattr(PostgresIssuerTrustEpochStore, "fence", lost_session)
        with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
            await guarded.execute(command, signed)
    assert observed == [True]
    assert await pinned.get(root.root_id) == revoked
    assert await _reference_rows(epoch_db, root) == []
    observation = await guarded.reconcile(command, signed)
    assert (observation.status, observation.reason, observation.receipt) == (
        "UNKNOWN", "PFR_EFFECT_NOT_OBSERVED", None,
    )
    with pytest.raises(ProviderFenceError, match="^PFR_EPOCH_NOT_CURRENT$"):
        await guarded.execute(command, signed)
    assert await _reference_rows(epoch_db, root) == []


@pytest.mark.asyncio
async def test_integrated_checkpoint_evidence_absence_and_unavailable(epoch_db, monkeypatch):
    """Missing evidence plus an inconsistent independently pinned checkpoint."""
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload
    from veritas_os.storage import db

    store, rotation, public, root, provider, command, issuer = await _anchored_reference_fixture()
    checkpoint = _checkpoint_fixture(provider.history_anchor)
    guarded = replace(provider, history_checkpoint=checkpoint, require_history_checkpoint=True)
    signed = issuer.sign(command_payload(command))
    assert (await guarded.reconcile(command, signed)).reason == "PFR_EFFECT_NOT_OBSERVED"
    inconsistent = replace(guarded, history_checkpoint=replace(checkpoint, history_digest="0" * 64))
    result = await inconsistent.reconcile(command, signed)
    assert (result.status, result.reason, result.receipt) == (
        "UNKNOWN", "PFR_RECONCILIATION_UNAVAILABLE", None,
    )
    with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
        await inconsistent.execute(command, signed)
    assert await _reference_rows(epoch_db, root) == []
    receipt = await guarded.execute(command, signed)

    async def unavailable():
        raise OSError("fixture: storage unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(db, "get_pool", unavailable)
        result = await guarded.reconcile(command, signed)
        assert (result.status, result.reason, result.receipt) == (
            "UNKNOWN", "PFR_RECONCILIATION_UNAVAILABLE", None,
        )
    assert (await guarded.reconcile(command, signed)).receipt == receipt
    assert await _reference_rows(epoch_db, root) == [(command.authorization_id, receipt.request_digest)]


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", ["restoring", "on"])
async def test_reference_recovery_pending_blocks_strict_profile(epoch_db, pending):
    """Exercise the existing catalog-backed restore guard in the strict profile."""
    from psycopg import sql
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload
    from veritas_os.storage import sandbox_restore

    store, rotation, public, root, provider, command, issuer = await _anchored_reference_fixture()
    checkpoint = _checkpoint_fixture(provider.history_anchor)
    pinned = replace(store, history_checkpoint=checkpoint, require_history_checkpoint=True)
    guarded = replace(provider, history_checkpoint=checkpoint, require_history_checkpoint=True)
    signed = issuer.sign(command_payload(command))
    receipt = await guarded.execute(command, signed)
    fresh = replace(command, authorization_id=str(uuid4()), business_event_id=str(uuid4()))
    fresh_signed = issuer.sign(command_payload(fresh))
    _, _, other_root = genesis()
    successor = replace(root, epoch=2, revoked=True)
    async with epoch_db.connection() as control:
        cursor = await control.execute("SELECT current_database()")
        database = sql.Identifier((await cursor.fetchone())[0])
        statement = sql.SQL("ALTER DATABASE {} SET veritas.sandbox_restore_pending TO {}").format(
            database, sql.Literal(pending),
        )
        reset = sql.SQL("ALTER DATABASE {} RESET veritas.sandbox_restore_pending").format(database)
        try:
            async with control.transaction():
                cursor = await control.execute(sandbox_restore.TRY_LOCK_EXCLUSIVE)
                assert await cursor.fetchone() == (True,)
                await control.execute(statement)
            await control.commit()
            with pytest.raises(IssuerTrustEpochError, match="^ETR_RESTORE_PENDING$"):
                await pinned.get(root.root_id)
            with pytest.raises(IssuerTrustEpochError, match="^ETR_RESTORE_PENDING$"):
                async with pinned.fence(root.root_id):
                    pytest.fail("pending recovery yielded an execution fence")
            with pytest.raises(IssuerTrustEpochError, match="^ETR_RESTORE_PENDING$"):
                await apply(pinned, rotation, public, root, successor, "REVOKE")
            with pytest.raises(IssuerTrustEpochError, match="^ETR_RESTORE_PENDING$"):
                await PostgresIssuerTrustEpochStore().bootstrap(other_root)
            with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
                await guarded.execute(fresh, fresh_signed)
            observation = await guarded.reconcile(command, signed)
            assert (observation.status, observation.reason, observation.receipt) == (
                "UNKNOWN", "PFR_RECONCILIATION_UNAVAILABLE", None,
            )
            assert await _reference_rows(epoch_db, root) == [(command.authorization_id, receipt.request_digest)]
        finally:
            await control.rollback()
            async with control.transaction():
                cursor = await control.execute(sandbox_restore.TRY_LOCK_EXCLUSIVE)
                assert await cursor.fetchone() == (True,)
                await control.execute(reset)
            await control.commit()
    # Test teardown only: resetting the flag is not a recovery authorization.
    assert await pinned.get(root.root_id) == root
    assert (await guarded.reconcile(command, signed)).receipt == receipt
    assert await _reference_rows(epoch_db, root) == [(command.authorization_id, receipt.request_digest)]


@pytest.mark.asyncio
async def test_reference_recovery_lock_excludes_concurrent_restore(epoch_db):
    from veritas_os.storage import sandbox_restore

    store, _, _, root, provider, _, _ = await _anchored_reference_fixture()
    checkpoint = _checkpoint_fixture(provider.history_anchor)
    pinned = replace(store, history_checkpoint=checkpoint, require_history_checkpoint=True)
    async with pinned.fence(root.root_id):
        async with epoch_db.connection() as observer, observer.transaction():
            cursor = await observer.execute(sandbox_restore.TRY_LOCK_EXCLUSIVE)
            assert await cursor.fetchone() == (False,)
    async with epoch_db.connection() as observer, observer.transaction():
        cursor = await observer.execute(sandbox_restore.TRY_LOCK_EXCLUSIVE)
        assert await cursor.fetchone() == (True,)


@pytest.mark.asyncio
async def test_reference_recovery_status_unavailable_fails_closed(epoch_db, monkeypatch):
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload
    from veritas_os.storage import sandbox_restore

    store, rotation, public, root, provider, command, issuer = await _anchored_reference_fixture()
    checkpoint = _checkpoint_fixture(provider.history_anchor)
    pinned = replace(store, history_checkpoint=checkpoint, require_history_checkpoint=True)
    guarded = replace(provider, history_checkpoint=checkpoint, require_history_checkpoint=True)
    signed = issuer.sign(command_payload(command))
    # Inject an unavailable status query on the real connection, not a false
    # return from the guard. This does not simulate a full database outage.
    with monkeypatch.context() as patch:
        patch.setattr(sandbox_restore, "RECOVERY_PENDING", "SELECT NULL::boolean")
        with pytest.raises(IssuerTrustEpochError, match="^ETR_RESTORE_PENDING$"):
            await pinned.get(root.root_id)
        with pytest.raises(IssuerTrustEpochError, match="^ETR_RESTORE_PENDING$"):
            await apply(pinned, rotation, public, root, replace(root, epoch=2, revoked=True), "REVOKE")
        with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
            await guarded.execute(command, signed)
        result = await guarded.reconcile(command, signed)
        assert (result.status, result.reason, result.receipt) == (
            "UNKNOWN", "PFR_RECONCILIATION_UNAVAILABLE", None,
        )
    assert await _reference_rows(epoch_db, root) == []
    assert await pinned.get(root.root_id) == root


@asynccontextmanager
async def _pending_revalidation(pool, value="on"):
    """Set and clean up the recovery flag only in the disposable test DB."""
    from psycopg import sql

    async with pool.connection() as control:
        async with control.transaction():
            cursor = await control.execute("SELECT current_database()")
            database = sql.Identifier((await cursor.fetchone())[0])
            cursor = await control.execute(sandbox_restore.TRY_LOCK_EXCLUSIVE)
            assert await cursor.fetchone() == (True,)
            await control.execute(
                sql.SQL("ALTER DATABASE {} SET veritas.sandbox_restore_pending TO {}").format(
                    database, sql.Literal(value),
                ),
            )
        try:
            yield
        finally:
            async with control.transaction():
                cursor = await control.execute(sandbox_restore.TRY_LOCK_EXCLUSIVE)
                assert await cursor.fetchone() == (True,)
                await control.execute(
                    sql.SQL("ALTER DATABASE {} RESET veritas.sandbox_restore_pending").format(database),
                )


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["R01", "R02", "R03", "R04"])
async def test_recovery_revalidation_accepts_authentic_evidence(epoch_db, case):
    store, rotation, public, root, provider, _, _ = await _anchored_reference_fixture()
    anchor = provider.history_anchor
    checkpoint = _checkpoint_fixture(anchor)
    if case in ("R02", "R03", "R04"):
        rotated = replace(root, epoch=2, trust_digest="b" * 64)
        transition = IssuerTrustTransition(root, rotated, "ROTATE")
        signature = rotation.sign(transition_payload(transition))
        await store.apply(root.root_id, transition, signature, rotation_public_key=public)
        if case == "R03":
            checkpoint = _checkpoint_fixture(anchor, [(transition, signature)])
        if case == "R04":
            await apply(store, rotation, public, rotated, replace(rotated, epoch=3, revoked=True), "REVOKE")
    async with _pending_revalidation(epoch_db, "restoring" if case == "R01" else "on"):
        observation = await revalidate_recovery_trust_root(
            root.root_id, history_anchor=anchor, history_checkpoint=checkpoint,
        )
    assert observation == RecoveryTrustObservation(
        "VERIFIED", "ETR_RECOVERY_INTEGRITY_VERIFIED", revoked=case == "R04",
    )
    assert (await store.get(root.root_id)).revoked is (case == "R04")


@pytest.mark.asyncio
@pytest.mark.parametrize(("case", "reason"), [
    ("R05", "ETR_HISTORY_ANCHOR_MISMATCH"),
    ("R06", "ETR_HISTORY_ANCHOR_MISMATCH"),
    ("R07", "ETR_HISTORY_SIGNATURE_INVALID"),
    ("R08", "ETR_HISTORY_ANCHOR_MISMATCH"),
    ("R09", "ETR_HISTORY_INCONSISTENT"),
    ("R10", "ETR_CHECKPOINT_MISMATCH"),
    ("R11", "ETR_CHECKPOINT_ROLLBACK"),
], ids=[f"R{case:02}" for case in range(5, 12)])
async def test_recovery_revalidation_blocks_inconsistent_evidence(epoch_db, monkeypatch, case, reason):
    store, rotation, public, root, provider, _, _ = await _anchored_reference_fixture()
    anchor = provider.history_anchor
    root_id = root.root_id
    checkpoint = _checkpoint_fixture(anchor)
    rotated = replace(root, epoch=2, trust_digest="b" * 64)
    if case == "R05":
        root_id = str(uuid4())
    elif case == "R06":
        anchor = replace(anchor, genesis=replace(root, trust_digest="c" * 64))
    elif case == "R08":
        _, other_public, other_genesis = genesis()
        anchor = replace(
            anchor, genesis=replace(root, rotation_key_digest=other_genesis.rotation_key_digest),
            rotation_public_key=other_public,
        )
    elif case == "R10":
        checkpoint = replace(checkpoint, history_digest="0" * 64)
    elif case == "R11":
        transition = IssuerTrustTransition(root, rotated, "ROTATE")
        checkpoint = _checkpoint_fixture(anchor, [(transition, rotation.sign(transition_payload(transition)))])
    else:
        await apply(store, rotation, public, root, rotated)
        read_snapshot = trust_store._read_root_snapshot

        async def inconsistent_snapshot(conn, requested_root):
            # Change only the returned fixture snapshot, without writing to the DB.
            current, history = await read_snapshot(conn, requested_root)
            if case == "R07":
                history[1][4] = "0" * 128
            else:
                del history[1]
            return current, history

        monkeypatch.setattr(trust_store, "_read_root_snapshot", inconsistent_snapshot)
    async with _pending_revalidation(epoch_db):
        observation = await revalidate_recovery_trust_root(
            root_id, history_anchor=anchor, history_checkpoint=checkpoint,
        )
    assert observation == RecoveryTrustObservation("BLOCK", reason)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["R12", "R13"])
async def test_recovery_revalidation_refuses_missing_pins(monkeypatch, case):
    from veritas_os.storage import db

    _, public, root = genesis()
    anchor = trust_store.IssuerHistoryAnchor(root, public)
    checkpoint = _checkpoint_fixture(anchor)

    async def unexpected_access():
        pytest.fail("Missing independent pins must be rejected before DB access")

    monkeypatch.setattr(db, "get_pool", unexpected_access)
    observation = await revalidate_recovery_trust_root(
        root.root_id, history_anchor=None if case == "R12" else anchor,
        history_checkpoint=None if case == "R13" else checkpoint,
    )
    reason = "ETR_HISTORY_ANCHOR_REQUIRED" if case == "R12" else "ETR_CHECKPOINT_REQUIRED"
    assert observation == RecoveryTrustObservation("REFUSED", reason)


@pytest.mark.asyncio
async def test_recovery_revalidation_storage_unavailable_R14(monkeypatch):
    from psycopg import OperationalError
    from veritas_os.storage import db

    _, public, root = genesis()
    anchor = trust_store.IssuerHistoryAnchor(root, public)

    async def unavailable():
        raise OperationalError("fixture: storage unavailable")

    monkeypatch.setattr(db, "get_pool", unavailable)
    assert await revalidate_recovery_trust_root(
        root.root_id, history_anchor=anchor, history_checkpoint=_checkpoint_fixture(anchor),
    ) == RecoveryTrustObservation("UNKNOWN", "ETR_STORAGE_UNKNOWN")


@pytest.mark.asyncio
async def test_recovery_revalidation_indeterminate_status_R15(epoch_db, monkeypatch):
    _, _, _, root, provider, _, _ = await _anchored_reference_fixture()
    anchor = provider.history_anchor
    monkeypatch.setattr(sandbox_restore, "RECOVERY_PENDING", "SELECT NULL::boolean")
    assert await revalidate_recovery_trust_root(
        root.root_id, history_anchor=anchor, history_checkpoint=_checkpoint_fixture(anchor),
    ) == RecoveryTrustObservation("UNKNOWN", "ETR_RECOVERY_STATUS_UNKNOWN")


@pytest.mark.asyncio
async def test_recovery_revalidation_refuses_outside_pending_R16(epoch_db):
    _, _, _, root, provider, _, _ = await _anchored_reference_fixture()
    anchor = provider.history_anchor
    assert await revalidate_recovery_trust_root(
        root.root_id, history_anchor=anchor, history_checkpoint=_checkpoint_fixture(anchor),
    ) == RecoveryTrustObservation("REFUSED", "ETR_RECOVERY_NOT_PENDING")


@pytest.mark.asyncio
async def test_recovery_revalidation_uses_read_only_transaction_R17(epoch_db, monkeypatch):
    _, _, _, root, provider, _, _ = await _anchored_reference_fixture()
    anchor = provider.history_anchor
    read_snapshot = trust_store._read_root_snapshot
    snapshots = []

    async def check_read_only(conn, root_id):
        cursor = await conn.execute("SHOW transaction_read_only")
        assert await cursor.fetchone() == ("on",)
        # With the read in progress, a separate transaction cannot acquire the restore lock.
        async with epoch_db.connection() as contender, contender.transaction():
            cursor = await contender.execute(sandbox_restore.TRY_LOCK_EXCLUSIVE)
            assert await cursor.fetchone() == (False,)
        snapshot = await read_snapshot(conn, root_id)
        snapshots.append(snapshot)
        return snapshot

    monkeypatch.setattr(trust_store, "_read_root_snapshot", check_read_only)
    async with _pending_revalidation(epoch_db):
        assert (await revalidate_recovery_trust_root(
            root.root_id, history_anchor=anchor, history_checkpoint=_checkpoint_fixture(anchor),
        )).status == "VERIFIED"
        async with epoch_db.connection() as conn:
            assert snapshots == [await read_snapshot(conn, root.root_id)]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["R18", "R19", "R20"])
async def test_recovery_revalidation_preserves_boundary(epoch_db, case):
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload

    store, _, _, root, provider, command, issuer = await _anchored_reference_fixture()
    anchor = provider.history_anchor
    checkpoint = _checkpoint_fixture(anchor)
    guarded = replace(provider, history_checkpoint=checkpoint, require_history_checkpoint=True)
    signed = issuer.sign(command_payload(command))
    if case == "R19":
        await guarded.execute(command, signed)
    before = await _reference_rows(epoch_db, root)

    async with _pending_revalidation(epoch_db):
        assert (await revalidate_recovery_trust_root(
            root.root_id, history_anchor=anchor, history_checkpoint=checkpoint,
        )).status == "VERIFIED"

        if case == "R18":
            with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
                await guarded.execute(command, signed)
            assert await _reference_rows(epoch_db, root) == []
        elif case == "R19":
            result = await guarded.reconcile(command, signed)
            assert (result.status, result.reason, result.receipt) == (
                "UNKNOWN", "PFR_RECONCILIATION_UNAVAILABLE", None,
            )
            assert before and await _reference_rows(epoch_db, root) == before
        else:
            async with epoch_db.connection() as conn:
                cursor = await conn.execute(sandbox_restore.RECOVERY_PENDING)
                assert await cursor.fetchone() == (True,)
            with pytest.raises(IssuerTrustEpochError, match="^ETR_RESTORE_PENDING$"):
                await store.get(root.root_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["verified", "revoked", "blocked", "refused"])
async def test_signed_recovery_evidence_preserves_authority(epoch_db, state):
    from contextlib import nullcontext
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload

    store, rotation, public, root, provider, command, issuer = await _anchored_reference_fixture()
    anchor = provider.history_anchor
    checkpoint = _checkpoint_fixture(anchor)
    signer = Ed25519PrivateKey.generate()
    key = signer.public_key().public_bytes_raw()
    if state == "revoked":
        await apply(store, rotation, public, root, replace(root, epoch=2, revoked=True), "REVOKE")
    if state == "blocked":
        checkpoint = replace(checkpoint, history_digest="0" * 64)
    context = RecoveryEvidenceContext("reference-deployment", os.urandom(32), anchor, checkpoint)
    expected = {
        "verified": ("VERIFIED", False),
        "revoked": ("VERIFIED", True),
        "blocked": ("BLOCK", None),
        "refused": ("REFUSED", None),
    }
    async with nullcontext() if state == "refused" else _pending_revalidation(epoch_db):
        evidence = await collect_signed_recovery_trust_evidence(
            context, signer=signer.sign, evidence_public_key=key,
        )
        observation = verify_signed_recovery_trust_evidence(
            evidence, expected_context=context, evidence_public_key=key,
        )
        assert (observation.status, observation.revoked) == expected[state]
        if state != "refused":
            signed_command = issuer.sign(command_payload(command))
            with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
                await provider.execute(command, signed_command)
            with pytest.raises(IssuerTrustEpochError, match="^ETR_RESTORE_PENDING$"):
                await store.get(root.root_id)
        assert await _reference_rows(epoch_db, root) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [
    "observation", "signature", "deployment", "challenge", "anchor", "checkpoint", "signer",
])
async def test_signed_recovery_evidence_rejects_substitution(epoch_db, target):
    _, _, _, _, provider, _, _ = await _anchored_reference_fixture()
    anchor = provider.history_anchor
    context = RecoveryEvidenceContext(
        "reference-deployment", os.urandom(32), anchor, _checkpoint_fixture(anchor),
    )
    signer = Ed25519PrivateKey.generate()
    key = signer.public_key().public_bytes_raw()
    async with _pending_revalidation(epoch_db):
        evidence = await collect_signed_recovery_trust_evidence(
            context, signer=signer.sign, evidence_public_key=key,
        )

    if target == "observation":
        evidence = replace(evidence, observation=replace(evidence.observation, revoked=True))
    elif target == "signature":
        evidence = replace(evidence, signature=bytes([evidence.signature[0] ^ 1]) + evidence.signature[1:])
    elif target == "deployment":
        context = replace(context, deployment_id="other-deployment")
    elif target == "challenge":
        context = replace(context, challenge=os.urandom(32))
    elif target == "anchor":
        context = replace(context, history_anchor=replace(anchor, genesis=replace(anchor.genesis, trust_digest="c" * 64)))
    elif target == "checkpoint":
        context = replace(context, history_checkpoint=replace(context.history_checkpoint, epoch=2))
    else:
        key = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    with pytest.raises(ValueError, match="^ETR_RECOVERY_EVIDENCE_SIGNATURE_INVALID$"):
        verify_signed_recovery_trust_evidence(evidence, expected_context=context, evidence_public_key=key)


@pytest.mark.asyncio
async def test_signed_recovery_evidence_requires_dedicated_signer(epoch_db):
    _, rotation, public, _, provider, _, _ = await _anchored_reference_fixture()
    anchor = provider.history_anchor
    context = RecoveryEvidenceContext(
        "reference-deployment", os.urandom(32), anchor, _checkpoint_fixture(anchor),
    )
    with pytest.raises(ValueError, match="^ETR_RECOVERY_EVIDENCE_KEY_INVALID$"):
        await collect_signed_recovery_trust_evidence(
            context, signer=rotation.sign, evidence_public_key=public,
        )
    independent_key = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    with pytest.raises(ValueError, match="^ETR_RECOVERY_EVIDENCE_SIGNATURE_INVALID$"):
        await collect_signed_recovery_trust_evidence(
            context, signer=rotation.sign, evidence_public_key=independent_key,
        )


@pytest.mark.asyncio
async def test_recovery_release_approval_preserves_pending_and_effect_ledger(epoch_db):
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload

    store, _, _, root, provider, command, issuer = await _anchored_reference_fixture()
    signed_command = issuer.sign(command_payload(command))
    await provider.execute(command, signed_command)
    rows = await _reference_rows(epoch_db, root)
    assert len(rows) == 1
    anchor = provider.history_anchor
    approval_signer = Ed25519PrivateKey.generate()
    evidence_signer = Ed25519PrivateKey.generate()
    scope = {
        "expected_context": RecoveryEvidenceContext(
            "reference-deployment", os.urandom(32), anchor, _checkpoint_fixture(anchor),
        ),
        "evidence_public_key": evidence_signer.public_key().public_bytes_raw(),
        "approver_public_key": approval_signer.public_key().public_bytes_raw(),
        "issued_at": 100,
        "expires_at": 160,
    }
    async with _pending_revalidation(epoch_db):
        evidence = await collect_signed_recovery_trust_evidence(
            scope["expected_context"], signer=evidence_signer.sign,
            evidence_public_key=scope["evidence_public_key"],
        )
        approval = approval_signer.sign(recovery_release_approval_payload(evidence, **scope))
        verify_recovery_release_approval(evidence, approval, now=100, **scope)
        with pytest.raises(IssuerTrustEpochError, match="^ETR_RESTORE_PENDING$"):
            await store.get(root.root_id)
        new_command = replace(command, authorization_id=str(uuid4()), business_event_id=str(uuid4()))
        with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
            await provider.execute(new_command, issuer.sign(command_payload(new_command)))
        assert await _reference_rows(epoch_db, root) == rows


@pytest_asyncio.fixture
async def release_approval_inputs(epoch_db):
    _, _, _, _, provider, _, _ = await _anchored_reference_fixture()
    anchor = provider.history_anchor
    context = RecoveryEvidenceContext(
        "reference-deployment", os.urandom(32), anchor, _checkpoint_fixture(anchor),
    )
    evidence_signer = Ed25519PrivateKey.generate()
    approver = Ed25519PrivateKey.generate()
    scope = {
        "expected_context": context,
        "evidence_public_key": evidence_signer.public_key().public_bytes_raw(),
        "approver_public_key": approver.public_key().public_bytes_raw(),
        "issued_at": 100,
        "expires_at": 160,
    }
    async with _pending_revalidation(epoch_db):
        evidence = await collect_signed_recovery_trust_evidence(
            context, signer=evidence_signer.sign,
            evidence_public_key=scope["evidence_public_key"],
        )
    return evidence, scope, approver


@pytest.mark.parametrize(("fault", "reason"), [
    ("missing_signature", "ETR_RECOVERY_RELEASE_SIGNATURE_INVALID"),
    ("evidence_signature_as_approval", "ETR_RECOVERY_RELEASE_SIGNATURE_INVALID"),
    ("evidence_key_as_approver", "ETR_RECOVERY_RELEASE_APPROVER_KEY_INVALID"),
    ("rotation_key_as_approver", "ETR_RECOVERY_RELEASE_APPROVER_KEY_INVALID"),
    ("wrong_approver", "ETR_RECOVERY_RELEASE_SIGNATURE_INVALID"),
    ("different_challenge", "ETR_RECOVERY_EVIDENCE_SIGNATURE_INVALID"),
    ("altered_evidence", "ETR_RECOVERY_EVIDENCE_SIGNATURE_INVALID"),
    ("extended_validity", "ETR_RECOVERY_RELEASE_SIGNATURE_INVALID"),
    ("invalid_window", "ETR_RECOVERY_RELEASE_WINDOW_INVALID"),
    ("not_yet_valid", "ETR_RECOVERY_RELEASE_APPROVAL_NOT_CURRENT"),
    ("expired", "ETR_RECOVERY_RELEASE_APPROVAL_NOT_CURRENT"),
], ids=[
    "missing_signature", "evidence_signature_as_approval", "evidence_key_as_approver",
    "rotation_key_as_approver", "wrong_approver", "different_challenge",
    "altered_evidence", "extended_validity", "invalid_window", "not_yet_valid", "expired",
])
def test_recovery_release_approval_rejects_invalid_inputs(release_approval_inputs, fault, reason):
    evidence, scope, approver = release_approval_inputs
    signature = approver.sign(recovery_release_approval_payload(evidence, **scope))
    context = scope["expected_context"]
    now = 100
    if fault == "missing_signature":
        signature = b""
    elif fault == "evidence_signature_as_approval":
        signature = evidence.signature
    elif fault == "evidence_key_as_approver":
        scope["approver_public_key"] = scope["evidence_public_key"]
    elif fault == "rotation_key_as_approver":
        scope["approver_public_key"] = context.history_anchor.rotation_public_key
    elif fault == "wrong_approver":
        scope["approver_public_key"] = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    elif fault == "different_challenge":
        scope["expected_context"] = replace(context, challenge=os.urandom(32))
    elif fault == "altered_evidence":
        evidence = replace(evidence, observation=replace(evidence.observation, revoked=True))
    elif fault == "extended_validity":
        scope["expires_at"] += 1
    elif fault == "invalid_window":
        scope["expires_at"] = scope["issued_at"]
    elif fault == "not_yet_valid":
        now = 99
    elif fault == "expired":
        now = 160
    with pytest.raises(ValueError, match=f"^{reason}$"):
        verify_recovery_release_approval(evidence, signature, now=now, **scope)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["blocked", "refused", "unknown", "revoked"])
async def test_recovery_release_approval_requires_verified_active_root(epoch_db, monkeypatch, state):
    from contextlib import nullcontext

    store, rotation, public, root, provider, _, _ = await _anchored_reference_fixture()
    anchor = provider.history_anchor
    checkpoint = _checkpoint_fixture(anchor)
    if state == "blocked":
        checkpoint = replace(checkpoint, history_digest="0" * 64)
    elif state == "revoked":
        await apply(store, rotation, public, root, replace(root, epoch=2, revoked=True), "REVOKE")
    elif state == "unknown":
        monkeypatch.setattr(sandbox_restore, "RECOVERY_PENDING", "SELECT NULL::boolean")
    context = RecoveryEvidenceContext("reference-deployment", os.urandom(32), anchor, checkpoint)
    signer = Ed25519PrivateKey.generate()
    evidence_key = signer.public_key().public_bytes_raw()
    approver_key = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    async with nullcontext() if state == "refused" else _pending_revalidation(epoch_db):
        evidence = await collect_signed_recovery_trust_evidence(
            context, signer=signer.sign, evidence_public_key=evidence_key,
        )
    assert (evidence.observation.status, evidence.observation.revoked) == {
        "blocked": ("BLOCK", None), "refused": ("REFUSED", None),
        "unknown": ("UNKNOWN", None), "revoked": ("VERIFIED", True),
    }[state]
    with pytest.raises(ValueError, match="^ETR_RECOVERY_RELEASE_EVIDENCE_INELIGIBLE$"):
        recovery_release_approval_payload(
            evidence, expected_context=context, evidence_public_key=evidence_key,
            approver_public_key=approver_key, issued_at=100, expires_at=160,
        )


@pytest_asyncio.fixture
async def reference_release_attempt(epoch_db):
    reference = await _anchored_reference_fixture()
    _, _, _, _, provider, _, _ = reference
    anchor = provider.history_anchor
    evidence_signer = Ed25519PrivateKey.generate()
    approver = Ed25519PrivateKey.generate()
    scope = {
        "expected_context": RecoveryEvidenceContext(
            "reference-deployment", os.urandom(32), anchor, _checkpoint_fixture(anchor),
        ),
        "evidence_public_key": evidence_signer.public_key().public_bytes_raw(),
        "approver_public_key": approver.public_key().public_bytes_raw(),
        "issued_at": 100,
        "expires_at": 160,
    }
    async with _pending_revalidation(epoch_db):
        evidence = await collect_signed_recovery_trust_evidence(
            scope["expected_context"], signer=evidence_signer.sign,
            evidence_public_key=scope["evidence_public_key"],
        )
    payload = recovery_release_approval_payload(evidence, **scope)
    return reference, evidence, approver, approver.sign(payload), scope


async def _reference_release_consumptions(pool, root_id):
    async with pool.connection() as conn:
        cursor = await conn.execute(
            """SELECT deployment_id, challenge_sha256, approval_sha256
               FROM public.reference_recovery_release_consumptions WHERE root_id = %s""",
            (root_id,),
        )
        return await cursor.fetchall()


@pytest.mark.asyncio
async def test_reference_recovery_release_preserves_fence_and_effect(epoch_db, reference_release_attempt):
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload

    reference, evidence, approver, approval, scope = reference_release_attempt
    _, _, _, root, provider, command, issuer = reference
    receipt = await provider.execute(command, issuer.sign(command_payload(command)))
    async with _pending_revalidation(epoch_db):
        await consume_reference_recovery_release_approval(evidence, approval, clock=lambda: 110, **scope)
        extended = {**scope, "expires_at": 170}
        resigned = approver.sign(recovery_release_approval_payload(evidence, **extended))
        assert resigned != approval
        with pytest.raises(ValueError, match="^ETR_RECOVERY_RELEASE_APPROVAL_ALREADY_CONSUMED$"):
            await consume_reference_recovery_release_approval(evidence, resigned, clock=lambda: 110, **extended)
        assert await _reference_release_consumptions(epoch_db, root.root_id) == [
            ("reference-deployment", sha256_hex(scope["expected_context"].challenge), sha256_hex(approval)),
        ]
        new_command = replace(command, authorization_id=str(uuid4()), business_event_id=str(uuid4()))
        with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
            await provider.execute(new_command, issuer.sign(command_payload(new_command)))
        assert await _reference_rows(epoch_db, root) == [(command.authorization_id, receipt.request_digest)]


@pytest.mark.asyncio
async def test_reference_recovery_release_has_one_concurrent_winner(epoch_db, reference_release_attempt):
    reference, evidence, _, approval, scope = reference_release_attempt
    root = reference[3]
    async with _pending_revalidation(epoch_db):
        results = await asyncio.gather(*[
            consume_reference_recovery_release_approval(evidence, approval, clock=lambda: 110, **scope)
            for _ in range(6)
        ], return_exceptions=True)
        assert results.count(None) == 1
        refusals = [result for result in results if result is not None]
        assert len(refusals) == 5
        assert all(isinstance(result, ValueError) and str(result) in {
            "ETR_RECOVERY_RELEASE_LOCK_UNAVAILABLE", "ETR_RECOVERY_RELEASE_APPROVAL_ALREADY_CONSUMED",
        } for result in refusals)
        assert len(await _reference_release_consumptions(epoch_db, root.root_id)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["off", "restoring", "revoked", "advanced", "expired", "contended"])
async def test_reference_recovery_release_rechecks_live_state(epoch_db, reference_release_attempt, state):
    from contextlib import nullcontext

    reference, evidence, _, approval, scope = reference_release_attempt
    store, rotation, public, root, _, _, _ = reference
    if state == "revoked":
        await apply(store, rotation, public, root, replace(root, epoch=2, revoked=True), "REVOKE")
    elif state == "advanced":
        await apply(store, rotation, public, root, replace(root, epoch=2, trust_digest="b" * 64))
    reasons = {
        "off": "ETR_RECOVERY_RELEASE_NOT_READY",
        "restoring": "ETR_RECOVERY_RELEASE_NOT_READY",
        "revoked": "ETR_RECOVERY_RELEASE_ROOT_NOT_ELIGIBLE",
        "advanced": "ETR_RECOVERY_RELEASE_ROOT_NOT_ELIGIBLE",
        "expired": "ETR_RECOVERY_RELEASE_APPROVAL_NOT_CURRENT",
        "contended": "ETR_RECOVERY_RELEASE_LOCK_UNAVAILABLE",
    }
    flag = "restoring" if state == "restoring" else "on"
    async with nullcontext() if state == "off" else _pending_revalidation(epoch_db, flag):
        async with epoch_db.connection() as blocker, blocker.transaction():
            if state == "contended":
                await blocker.execute(sandbox_restore.LOCK_SHARED)
            with pytest.raises(ValueError, match=f"^{reasons[state]}$"):
                await consume_reference_recovery_release_approval(
                    evidence, approval, clock=lambda: 160 if state == "expired" else 110, **scope,
                )
        assert await _reference_release_consumptions(epoch_db, root.root_id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE", "TRUNCATE"])
async def test_reference_recovery_release_consumptions_are_immutable(epoch_db, reference_release_attempt, operation):
    from psycopg.errors import InsufficientPrivilege

    reference, evidence, _, approval, scope = reference_release_attempt
    root = reference[3]
    statements = {
        "UPDATE": "UPDATE public.reference_recovery_release_consumptions SET root_id = root_id",
        "DELETE": "DELETE FROM public.reference_recovery_release_consumptions",
        "TRUNCATE": "TRUNCATE public.reference_recovery_release_consumptions",
    }
    async with _pending_revalidation(epoch_db):
        await consume_reference_recovery_release_approval(evidence, approval, clock=lambda: 110, **scope)
        with pytest.raises(InsufficientPrivilege, match="ETR_RECOVERY_RELEASE_CONSUMPTION_IMMUTABLE"):
            async with epoch_db.connection() as conn, conn.transaction(force_rollback=True):
                await conn.execute(statements[operation])
        assert len(await _reference_release_consumptions(epoch_db, root.root_id)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["match", "missing", "extra", "altered", "foreign_scope", "not_pending", "unavailable"])
async def test_reference_effect_ledger_recovery_observation(epoch_db, monkeypatch, case):
    from veritas_os.policy.provider_fence_reference import ProviderFenceError, command_payload
    from veritas_os.policy.reference_effect_ledger_recovery import (
        EffectLedgerObservation,
        EffectLedgerPin,
        effect_ledger_digest,
        observe_recovery_effect_ledger,
    )
    from veritas_os.storage import db

    _, _, _, root, provider, command, issuer = await _anchored_reference_fixture()
    provider = replace(
        provider, history_checkpoint=_checkpoint_fixture(provider.history_anchor),
        require_history_checkpoint=True,
    )
    signature = issuer.sign(command_payload(command))
    expected = (
        command.authorization_id, command.epoch, command.trust_digest,
        command.business_event_id, command.resource_id, sha256_hex(command_payload(command)),
    )
    if case != "missing":
        await provider.execute(command, signature)
    expected_rows = [expected]
    if case == "extra":
        expected_rows = []
    if case == "altered":
        expected_rows = [(*expected[:-1], "c" * 64)]
    root_id = str(uuid4()) if case == "foreign_scope" else root.root_id
    pin = EffectLedgerPin(
        provider.provider_id, root_id, len(expected_rows),
        effect_ledger_digest(provider.provider_id, root.root_id, expected_rows),
    )
    before = await _reference_rows(epoch_db, root)
    assert await observe_recovery_effect_ledger(None) == EffectLedgerObservation(
        "REFUSED", "PFR_RECOVERY_LEDGER_PIN_REQUIRED",
    )

    if case == "not_pending":
        assert await observe_recovery_effect_ledger(pin) == EffectLedgerObservation(
            "REFUSED", "PFR_RECOVERY_NOT_PENDING",
        )
        return

    async with _pending_revalidation(epoch_db):
        if case == "unavailable":
            async def unavailable_pool():
                raise OSError("fixture: storage unavailable")

            with monkeypatch.context() as patch:
                patch.setattr(db, "get_pool", unavailable_pool)
                assert await observe_recovery_effect_ledger(pin) == EffectLedgerObservation(
                    "UNKNOWN", "PFR_RECOVERY_LEDGER_UNAVAILABLE",
                )
        elif case == "match":
            assert await observe_recovery_effect_ledger(pin) == EffectLedgerObservation(
                "VERIFIED", "PFR_RECOVERY_LEDGER_MATCH",
            )
        else:
            assert await observe_recovery_effect_ledger(pin) == EffectLedgerObservation(
                "BLOCK", "PFR_RECOVERY_LEDGER_MISMATCH",
            )
        with pytest.raises(ProviderFenceError, match="^PFR_STORAGE_OR_COMMIT_UNKNOWN$"):
            await provider.execute(command, signature)
        async with epoch_db.connection() as conn:
            assert await (await conn.execute(sandbox_restore.RECOVERY_PENDING)).fetchone() == (True,)
        assert await _reference_rows(epoch_db, root) == before
