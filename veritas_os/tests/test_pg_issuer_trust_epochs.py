"""Real PostgreSQL ETR-05B tests against migration 0027."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import os
from uuid import uuid4

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.policy.native_issuer_trust_epoch import (
    IssuerTrustEpoch, IssuerTrustEpochError, IssuerTrustTransition, transition_payload,
)
from veritas_os.policy.native_issuer_trust_epoch_store import PostgresIssuerTrustEpochStore
from veritas_os.security.hash import sha256_hex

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
