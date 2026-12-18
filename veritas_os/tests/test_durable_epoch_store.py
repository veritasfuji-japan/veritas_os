"""Durable epoch retention with exact external predecessor/successor pins."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import sqlite3
from threading import Barrier

import pytest

from veritas_os.audit import durable_epoch_store as store
from veritas_os.audit import trust_epoch_pins as epoch
from veritas_os.audit.durable_head_history import CustodyHistoryError
from veritas_os.security.hash import sha256_hex
from veritas_os.tests.test_trust_epoch_pins import case


@pytest.fixture
def retained(tmp_path, case):
    root, _, first, sign, verify, successor, *_ = case
    anchor = epoch.TrustEpochAnchor(
        "d1", "l1", root.public_key().public_bytes_raw(),
        sha256_hex(first), 1, sha256_hex(first),
    )
    path = tmp_path / "epochs.sqlite"
    timing = dict(earliest_utc=120, latest_utc=122, max_epoch_age_seconds=60,
                  max_clock_uncertainty_seconds=5)
    store.create_epoch_store(path, anchor=anchor, genesis_record=first, **timing)

    def next_record(**updates):
        raw = sign(successor(**updates))
        return replace(anchor, expected_epoch=2, expected_sha256=sha256_hex(raw)), raw

    def advance(next_anchor, raw, *, previous=anchor, **updates):
        store.advance_epoch_store(
            path, previous=previous, successor=next_anchor,
            record=raw, **(timing | updates),
        )

    return path, anchor, first, next_record, advance, verify, timing


def test_reopen_and_current_verification(retained):
    path, anchor, first, next_record, advance, verify, _ = retained
    second, raw = next_record()
    advance(second, raw)
    assert store.load_retained_epoch_records(path, anchor=second) == (first, raw)
    assert verify((first, raw), anchor=second)["exact_current_profile_matched"]
    with pytest.raises(epoch.TrustEpochError, match="epoch_store_current_pin_mismatch"):
        store.load_retained_epoch_records(path, anchor=anchor)


def test_exclusive_create(retained):
    path, anchor, first, _, _, _, timing = retained
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        store.create_epoch_store(path, anchor=anchor, genesis_record=first, **timing)
    assert path.read_bytes() == before


def test_concurrent_forks_only_one_commits(retained):
    path, _, first, next_record, advance, _, _ = retained
    candidates = [next_record(expires_at=201), next_record(expires_at=202)]
    barrier = Barrier(2)

    def compete(pair):
        barrier.wait(timeout=5)
        try:
            advance(*pair)
        except epoch.TrustEpochError as exc:
            return str(exc)
        return "committed"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(compete, candidates))
    assert sorted(outcomes) == ["committed", "epoch_store_current_pin_mismatch"]
    winner = candidates[outcomes.index("committed")]
    assert store.load_retained_epoch_records(path, anchor=winner[0]) == (first, winner[1])


@pytest.mark.parametrize("scenario,reason", [
    ("scope", "epoch_store_successor_invalid"),
    ("epoch_skip", "epoch_store_successor_invalid"),
    ("wrong_digest", "trust_epoch_current_pin_mismatch"),
    ("wrong_parent", "trust_epoch_predecessor_mismatch"),
    ("custody_rotation", "custody_key_migration_required"),
    ("expired", "epoch_store_record_not_current"),
    ("future", "epoch_store_record_not_current"),
    ("clock_width", "epoch_store_time_invalid"),
])
def test_invalid_successor_leaves_store_unchanged(retained, scenario, reason):
    path, anchor, first, next_record, advance, _, _ = retained
    candidate, raw = next_record()
    timing = {}
    if scenario == "scope":
        candidate = replace(candidate, ledger_id="other")
    elif scenario == "epoch_skip":
        candidate = replace(candidate, expected_epoch=3)
    elif scenario == "wrong_digest":
        candidate = replace(candidate, expected_sha256="0" * 64)
    elif scenario == "wrong_parent":
        candidate, raw = next_record(previous_sha256="0" * 64)
    elif scenario == "custody_rotation":
        candidate, raw = next_record(operation="ROTATE", custody_key_sha256="0" * 64)
    elif scenario == "expired":
        timing = {"earliest_utc": 199, "latest_utc": 200}
    elif scenario == "future":
        timing = {"earliest_utc": 100, "latest_utc": 102}
    elif scenario == "clock_width":
        timing = {"latest_utc": 126}
    before = path.read_bytes()
    with pytest.raises(epoch.TrustEpochError, match=reason):
        advance(candidate, raw, **timing)
    assert store.load_retained_epoch_records(path, anchor=anchor) == (first,)
    assert path.read_bytes() == before


def test_restore_requires_latest_external_pin(retained):
    path, _, _, next_record, advance, _, _ = retained
    before = path.read_bytes()
    second, raw = next_record()
    advance(second, raw)
    path.write_bytes(before)
    with pytest.raises(epoch.TrustEpochError, match="epoch_store_current_pin_mismatch"):
        store.load_retained_epoch_records(path, anchor=second)


def test_terminal_revocation_persisted_even_expired(retained, case):
    path, _, first, next_record, advance, verify, _ = retained
    _, _, _, sign, _, successor, *_ = case
    revoked, raw = next_record(operation="REVOKE")
    advance(revoked, raw, earliest_utc=250, latest_utc=252)
    assert store.load_retained_epoch_records(path, anchor=revoked) == (first, raw)
    with pytest.raises(epoch.TrustEpochError, match="trust_epoch_revoked"):
        verify((first, raw), anchor=revoked)
    third_raw = sign(successor(raw, payload=successor(operation="REVOKE")))
    third = replace(revoked, expected_epoch=3, expected_sha256=sha256_hex(third_raw))
    with pytest.raises(epoch.TrustEpochError, match="trust_epoch_revocation_terminal"):
        advance(third, third_raw, previous=revoked)
    assert store.load_retained_epoch_records(path, anchor=revoked) == (first, raw)


@pytest.mark.parametrize("statement", [
    "UPDATE epoch_records SET digest='bad' WHERE epoch=1",
    "DELETE FROM epoch_records WHERE epoch=1",
    "INSERT OR REPLACE INTO epoch_records SELECT * FROM epoch_records",
    "UPDATE epoch_config SET ledger_id='bad'",
    "DELETE FROM epoch_config",
    "INSERT OR REPLACE INTO epoch_config SELECT * FROM epoch_config",
])
def test_sql_mutation_triggers(retained, statement):
    path, anchor, first, *_ = retained
    with closing(sqlite3.connect(path)) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="APPEND_ONLY|IMMUTABLE_CONFIG"):
            conn.execute(statement)
    assert store.load_retained_epoch_records(path, anchor=anchor) == (first,)


def test_failed_insert_rolls_back(retained):
    path, anchor, first, next_record, advance, _, _ = retained
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TRIGGER fixture_abort BEFORE INSERT ON epoch_records "
                     "BEGIN SELECT RAISE(ABORT, 'fixture_abort'); END")
        conn.commit()
    with pytest.raises(sqlite3.IntegrityError, match="fixture_abort"):
        advance(*next_record())
    assert store.load_retained_epoch_records(path, anchor=anchor) == (first,)


def test_privileged_record_tamper_detected(retained):
    path, anchor, _, _, _, _, _ = retained
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("DROP TRIGGER epoch_records_no_update")
        conn.execute("UPDATE epoch_records SET record=?", (b"{}",))
        conn.commit()
    with pytest.raises(epoch.TrustEpochError, match="epoch_store_record_mismatch"):
        store.load_retained_epoch_records(path, anchor=anchor)


@pytest.mark.parametrize("scenario", ["missing", "symlink"])
def test_missing_or_unsafe_store_refused(retained, scenario):
    path, anchor, *_ = retained
    if scenario == "missing":
        path.unlink()
        reason = FileNotFoundError
    else:
        target = path.with_suffix(".backup")
        path.rename(target)
        path.symlink_to(target)
        reason = CustodyHistoryError
    with pytest.raises(reason):
        store.load_retained_epoch_records(path, anchor=anchor)
    assert not path.is_file() if scenario == "missing" else path.is_symlink()
