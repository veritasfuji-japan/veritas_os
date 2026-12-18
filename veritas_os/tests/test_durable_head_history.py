"""Real SQLite transaction, signature, fork and rollback counterexamples."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import sqlite3
from threading import Barrier

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from veritas_os.audit import durable_head_history as h
from veritas_os.audit.freshness_bound_snapshot import DOMAIN, SnapshotHeadError
from veritas_os.security.hash import canonical_json_dumps, sha256_hex


def _bytes(value):
    return canonical_json_dumps(value).encode()


def _signed(payload, key):
    return _bytes({"payload": payload, "signature": key.sign(_bytes(payload)).hex()})


@pytest.fixture
def case(tmp_path):
    key = Ed25519PrivateKey.generate()
    scope = h.CustodyScope("d-1", "l-1", key.public_key().public_bytes_raw())
    db = tmp_path / "custody.sqlite"
    h.create_history(db, scope=scope)
    timing = dict(earliest_utc=120, latest_utc=125,
                  max_snapshot_age_seconds=60, max_clock_uncertainty_seconds=5)

    def candidate(previous, *, receipt_updates=None, transition_updates=None,
                  receipt_key=None, transition_key=None):
        seq = previous.sequence + 1
        payload = {
            "domain": DOMAIN, "deployment_id": scope.deployment_id,
            "ledger_id": scope.ledger_id, "sequence": seq,
            "snapshot_sha256": sha256_hex(f"snapshot-{seq}"),
            "snapshot_bytes": 200, "row_count": seq,
            "references_sha256": sha256_hex(f"references-{seq}"),
            "reference_count": seq, "observed_at": 100 + seq,
            "issued_at": 110 + seq, "expires_at": 200,
        }
        payload.update(receipt_updates or {})
        receipt = _signed(payload, receipt_key or key)
        update = {
            "domain": h.TRANSITION_DOMAIN, "deployment_id": scope.deployment_id,
            "ledger_id": scope.ledger_id, "sequence": seq,
            "previous_transition_sha256": previous.transition_sha256,
            "receipt_sha256": sha256_hex(receipt),
        }
        update.update(transition_updates or {})
        return receipt, _signed(update, transition_key or key)

    def publish(previous, pair, **overrides):
        return h.publish_successor(
            db, scope=scope, expected_previous=previous,
            receipt=pair[0], transition=pair[1], **(timing | overrides),
        )

    def read(pin, **overrides):
        return h.read_pinned_head(
            db, scope=scope, expected_head=pin, **(timing | overrides),
        )

    return db, scope, candidate, publish, read


def test_reopen_two_successors_and_exact_receipt(case):
    db, _, candidate, publish, read = case
    first = candidate(h.GENESIS)
    p1 = publish(h.GENESIS, first)
    second = candidate(p1)
    p2 = publish(p1, second)
    assert p2.sequence == 2 and p2.receipt_sha256 == sha256_hex(second[0])
    assert p2.transition_sha256 == sha256_hex(second[1])
    assert read(p2) == second[0]
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM history").fetchone() == (2,)


def test_exclusive_initialization_never_overwrites(case):
    db, scope, candidate, publish, read = case
    pair = candidate(h.GENESIS)
    pin = publish(h.GENESIS, pair)
    with pytest.raises(FileExistsError):
        h.create_history(db, scope=scope)
    assert read(pin) == pair[0]


@pytest.mark.parametrize("scenario", [
    "receipt_signature", "transition_signature", "transition_domain",
    "wrong_scope", "wrong_parent", "wrong_receipt_digest", "skip_sequence",
    "bool_sequence", "noncanonical",
])
def test_signed_successor_refusals_leave_original_head(case, scenario):
    _, _, candidate, publish, read = case
    pair = candidate(h.GENESIS)
    pin = publish(h.GENESIS, pair)
    updates = {}
    if scenario == "receipt_signature":
        updates["receipt_key"] = Ed25519PrivateKey.generate()
    elif scenario == "transition_signature":
        updates["transition_key"] = Ed25519PrivateKey.generate()
    elif scenario == "transition_domain":
        updates["transition_updates"] = {"domain": "other"}
    elif scenario == "wrong_scope":
        updates["receipt_updates"] = {"ledger_id": "l-2"}
    elif scenario == "wrong_parent":
        updates["transition_updates"] = {"previous_transition_sha256": "a" * 64}
    elif scenario == "wrong_receipt_digest":
        updates["transition_updates"] = {"receipt_sha256": "a" * 64}
    elif scenario == "skip_sequence":
        updates["receipt_updates"] = {"sequence": 3}
    elif scenario == "bool_sequence":
        updates["transition_updates"] = {"sequence": True}
    next_pair = candidate(pin, **updates)
    if scenario == "noncanonical":
        next_pair = next_pair[0], next_pair[1] + b"\n"
    with pytest.raises((h.CustodyHistoryError, SnapshotHeadError)):
        publish(pin, next_pair)
    assert read(pin) == pair[0]


@pytest.mark.parametrize("updates", [
    {"issued_at": 111}, {"observed_at": 100}, {"row_count": 1},
    {"reference_count": 1},
])
def test_metadata_regression(case, updates):
    _, _, candidate, publish, read = case
    p1 = publish(h.GENESIS, candidate(h.GENESIS))
    pair = candidate(p1)
    p2 = publish(p1, pair)
    with pytest.raises(h.CustodyHistoryError, match="head_metadata_regressed"):
        publish(p2, candidate(p2, receipt_updates=updates))
    assert read(p2) == pair[0]


def test_stale_predecessor_and_old_read_pin_refused(case):
    _, _, candidate, publish, read = case
    p1 = publish(h.GENESIS, candidate(h.GENESIS))
    pair = candidate(p1)
    p2 = publish(p1, pair)
    with pytest.raises(h.CustodyHistoryError, match="previous_pin_mismatch"):
        publish(p1, pair)
    with pytest.raises(h.CustodyHistoryError, match="current_pin_mismatch"):
        read(p1)
    assert read(p2) == pair[0]


def test_two_concurrent_signed_forks_one_commit(case):
    _, _, candidate, publish, read = case
    p1 = publish(h.GENESIS, candidate(h.GENESIS))
    pairs = [candidate(p1), candidate(p1, receipt_updates={"snapshot_sha256": "f" * 64})]
    barrier = Barrier(2)

    def worker(pair):
        barrier.wait(timeout=5)
        try:
            return publish(p1, pair)
        except h.CustodyHistoryError as exc:
            assert str(exc) == "previous_pin_mismatch"
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, pairs))
    assert sum(pin is not None for pin in results) == 1
    index = next(i for i, pin in enumerate(results) if pin is not None)
    assert read(results[index]) == pairs[index][0]


def test_whole_store_restore_detected_by_external_pin(case):
    db, _, candidate, publish, read = case
    p1 = publish(h.GENESIS, candidate(h.GENESIS))
    backup = db.read_bytes()
    p2 = publish(p1, candidate(p1))
    db.write_bytes(backup)
    with pytest.raises(h.CustodyHistoryError, match="current_pin_mismatch"):
        read(p2)
    with pytest.raises(h.CustodyHistoryError, match="previous_pin_mismatch"):
        publish(p2, candidate(p2))


def test_sql_update_delete_refused_and_signed_tamper_detected(case):
    db, _, candidate, publish, read = case
    p1 = publish(h.GENESIS, candidate(h.GENESIS))
    with closing(sqlite3.connect(db)) as conn:
        for sql in ("UPDATE history SET receipt=receipt", "DELETE FROM history"):
            with pytest.raises(sqlite3.IntegrityError, match="APPEND_ONLY"):
                conn.execute(sql)
        conn.rollback()
        # Simulate privileged modification, beyond the append-only API.
        conn.execute("DROP TRIGGER history_no_update")
        conn.execute("UPDATE history SET transition=?", (b"{}",))
        conn.commit()
    with pytest.raises(h.CustodyHistoryError, match="transition_invalid"):
        read(p1)


def test_history_gap_refused(case):
    db, _, candidate, publish, read = case
    p1 = publish(h.GENESIS, candidate(h.GENESIS))
    p2 = publish(p1, candidate(p1))
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("DROP TRIGGER history_no_delete")
        conn.execute("DELETE FROM history WHERE sequence=1")
        conn.commit()
    with pytest.raises((h.CustodyHistoryError, SnapshotHeadError)):
        read(p2)


def test_wrong_independent_scope_refused(case):
    db, scope, candidate, publish, _ = case
    pin = publish(h.GENESIS, candidate(h.GENESIS))
    wrong = replace(scope, public_key=Ed25519PrivateKey.generate().public_key().public_bytes_raw())
    with pytest.raises(h.CustodyHistoryError, match="custody_scope_mismatch"):
        h.read_pinned_head(
            db, scope=wrong, expected_head=pin, earliest_utc=120, latest_utc=125,
            max_snapshot_age_seconds=60, max_clock_uncertainty_seconds=5,
        )


def test_expiry_on_publish_and_read(case):
    _, _, candidate, publish, read = case
    pair = candidate(h.GENESIS)
    with pytest.raises(SnapshotHeadError, match="head_not_current_at_observation"):
        publish(h.GENESIS, pair, earliest_utc=195, latest_utc=200,
                max_snapshot_age_seconds=200)
    pin = publish(h.GENESIS, pair)
    with pytest.raises(SnapshotHeadError, match="head_not_current_at_observation"):
        read(pin, earliest_utc=195, latest_utc=200, max_snapshot_age_seconds=200)


def test_genesis_read_and_malformed_pins_refused(case):
    _, _, _, _, read = case
    with pytest.raises(h.CustodyHistoryError, match="independent_pins_required"):
        read(h.GENESIS)
    for args in ((True, None, None), (0, "a" * 64, None), (1, None, None)):
        with pytest.raises(h.CustodyHistoryError, match="history_pin_invalid"):
            h.HistoryPin(*args)


def test_symlink_and_missing_store_not_recreated(case):
    db, scope, candidate, publish, _ = case
    pair = candidate(h.GENESIS)
    target = db.with_suffix(".real")
    db.rename(target)
    db.symlink_to(target)
    with pytest.raises(h.CustodyHistoryError, match="custody_file_unsafe"):
        publish(h.GENESIS, pair)
    db.unlink()
    with pytest.raises(FileNotFoundError):
        publish(h.GENESIS, pair)
    assert not db.exists()
