"""Two actual SQLite stores; exact candidate and ambiguous-outcome refusal."""
from __future__ import annotations

from dataclasses import replace
import os

import pytest

from veritas_os.audit import durable_epoch_store as store
from veritas_os.audit import independent_pin_adoption as adoption
from veritas_os.audit.trust_epoch_pins import TrustEpochError
from veritas_os.audit.durable_head_history import CustodyHistoryError
from veritas_os.security.hash import sha256_hex
from veritas_os.tests.test_durable_epoch_store import retained
from veritas_os.tests.test_trust_epoch_pins import case


@pytest.fixture
def pair(retained, tmp_path):
    source, previous, first, next_record, advance, _, timing = retained
    directory = tmp_path / "independent"
    directory.mkdir(mode=0o700)
    replica = directory / "retained.sqlite"
    store.create_epoch_store(replica, anchor=previous, genesis_record=first, **timing)

    def args(**updates):
        candidate, raw = next_record(**updates)
        return dict(source_path=source, retained_path=replica,
                    previous=previous, candidate=candidate, candidate_record=raw)

    return args, advance, timing


def _commit(args, advance, **timing):
    advance(args["candidate"], args["candidate_record"], **timing)


def test_previous_observation_is_read_only(pair):
    build, _, _ = pair
    args = build()
    paths = [args["source_path"], args["retained_path"]]
    before = [p.read_bytes() for p in paths]
    result = adoption.reconcile_epoch_pins(**args)
    assert result.status == adoption.PREVIOUS_OBSERVED_BOTH
    assert result.source_epoch == result.retained_epoch == 1
    assert not result.runtime_activation and not result.execution_authority
    assert [p.read_bytes() for p in paths] == before


def test_explicit_adoption_and_reopen(pair):
    build, advance, timing = pair
    args = build()
    _commit(args, advance)
    source_before = args["source_path"].read_bytes()
    replica_before = args["retained_path"].read_bytes()
    assert adoption.reconcile_epoch_pins(**args).status == adoption.ADOPTION_REQUIRED
    assert args["retained_path"].read_bytes() == replica_before
    report = adoption.adopt_epoch_pin(**args, **timing)
    assert report.status == adoption.SUCCESSOR_OBSERVED_BOTH
    assert report.source_epoch == report.retained_epoch == 2
    assert report.candidate_sha256 == args["candidate"].expected_sha256
    assert not report.runtime_activation and not report.execution_authority
    assert args["source_path"].read_bytes() == source_before
    assert adoption.reconcile_epoch_pins(**args) == report
    assert store.load_retained_epoch_records(
        args["retained_path"], anchor=args["candidate"],
    ) == store.load_retained_epoch_records(args["source_path"], anchor=args["candidate"])


@pytest.mark.parametrize("scenario", ["not_committed", "already_adopted"])
def test_no_automatic_write_or_retry(pair, scenario):
    build, advance, timing = pair
    args = build()
    if scenario == "already_adopted":
        _commit(args, advance)
        adoption.adopt_epoch_pin(**args, **timing)
    before = args["retained_path"].read_bytes()
    with pytest.raises(adoption.PinReconciliationError, match="pin_adoption_not_required_or_not_committed"):
        adoption.adopt_epoch_pin(**args, **timing)
    assert args["retained_path"].read_bytes() == before


@pytest.mark.parametrize("scenario", ["wrong_scope", "skip_epoch", "wrong_digest", "bad_record"])
def test_candidate_must_be_independently_exact(pair, scenario):
    build, _, _ = pair
    args = build()
    if scenario == "wrong_scope":
        args["candidate"] = replace(args["candidate"], ledger_id="other")
    elif scenario == "skip_epoch":
        args["candidate"] = replace(args["candidate"], expected_epoch=3)
    elif scenario == "wrong_digest":
        args["candidate"] = replace(args["candidate"], expected_sha256="0" * 64)
    else:
        args["candidate_record"] = b"{}"
    with pytest.raises(adoption.PinReconciliationError, match="independent_candidate_invalid"):
        adoption.reconcile_epoch_pins(**args)


def test_signed_candidate_with_wrong_parent_refused(pair):
    build, _, _ = pair
    with pytest.raises(TrustEpochError, match="trust_epoch_predecessor_mismatch"):
        adoption.reconcile_epoch_pins(**build(previous_sha256="f" * 64))


def test_committed_competing_fork_not_adopted(pair):
    build, advance, timing = pair
    actual, proposed = build(expires_at=201), build(expires_at=202)
    _commit(actual, advance)
    before = proposed["retained_path"].read_bytes()
    with pytest.raises(TrustEpochError, match="trust_epoch_current_pin_mismatch"):
        adoption.adopt_epoch_pin(**proposed, **timing)
    assert proposed["retained_path"].read_bytes() == before


@pytest.mark.parametrize("scenario", ["same_path", "hardlink", "symlink", "missing"])
def test_store_separation_and_availability(pair, scenario):
    build, _, _ = pair
    args = build()
    source, replica = args["source_path"], args["retained_path"]
    if scenario == "same_path":
        args["retained_path"] = source
    else:
        replica.unlink()
        if scenario == "hardlink":
            os.link(source, replica)
        elif scenario == "symlink":
            replica.symlink_to(source)
    error = (FileNotFoundError if scenario == "missing" else
             CustodyHistoryError if scenario == "symlink" else adoption.PinReconciliationError)
    with pytest.raises(error):
        adoption.reconcile_epoch_pins(**args)


def test_source_restore_after_adoption_refused(pair):
    build, advance, timing = pair
    args = build()
    backup = args["source_path"].read_bytes()
    _commit(args, advance)
    adoption.adopt_epoch_pin(**args, **timing)
    args["source_path"].write_bytes(backup)
    with pytest.raises(adoption.PinReconciliationError, match="retained_ahead_of_source"):
        adoption.reconcile_epoch_pins(**args)


def test_expired_revocation_is_retained_not_activated(pair):
    build, advance, timing = pair
    args = build(operation="REVOKE")
    late = timing | {"earliest_utc": 250, "latest_utc": 252}
    _commit(args, advance, earliest_utc=250, latest_utc=252)
    report = adoption.adopt_epoch_pin(**args, **late)
    assert report.status == adoption.SUCCESSOR_OBSERVED_BOTH
    assert report.candidate_revoked
    assert not report.runtime_activation and not report.execution_authority


def test_expired_active_candidate_not_adopted(pair):
    build, advance, timing = pair
    args = build()
    _commit(args, advance)
    late = timing | {"earliest_utc": 199, "latest_utc": 200}
    with pytest.raises(TrustEpochError, match="epoch_store_record_not_current"):
        adoption.adopt_epoch_pin(**args, **late)
    assert adoption.reconcile_epoch_pins(**args).status == adoption.ADOPTION_REQUIRED


def test_failure_before_commit_requires_explicit_reconciliation(pair, monkeypatch):
    build, advance, timing = pair
    args = build()
    _commit(args, advance)

    def fail(*_a, **_kw):
        raise OSError("fixture write unavailable")

    monkeypatch.setattr(adoption, "advance_epoch_store", fail)
    with pytest.raises(OSError, match="fixture write unavailable"):
        adoption.adopt_epoch_pin(**args, **timing)
    assert adoption.reconcile_epoch_pins(**args).status == adoption.ADOPTION_REQUIRED


def test_lost_response_after_commit_requires_reconciliation(pair, monkeypatch):
    build, advance, timing = pair
    args = build()
    _commit(args, advance)
    real = adoption.advance_epoch_store

    def lost(*a, **kw):
        real(*a, **kw)
        raise OSError("fixture lost response")

    monkeypatch.setattr(adoption, "advance_epoch_store", lost)
    with pytest.raises(OSError, match="fixture lost response"):
        adoption.adopt_epoch_pin(**args, **timing)
    assert adoption.reconcile_epoch_pins(**args).status == adoption.SUCCESSOR_OBSERVED_BOTH


def test_post_commit_source_restore_never_returns_success(pair, monkeypatch):
    build, advance, timing = pair
    args = build()
    backup = args["source_path"].read_bytes()
    _commit(args, advance)
    real = adoption.advance_epoch_store

    def restore(*a, **kw):
        real(*a, **kw)
        args["source_path"].write_bytes(backup)

    monkeypatch.setattr(adoption, "advance_epoch_store", restore)
    with pytest.raises(adoption.PinReconciliationError, match="retained_ahead_of_source"):
        adoption.adopt_epoch_pin(**args, **timing)


def test_unexpected_later_epoch_refused(pair, case):
    build, advance, _ = pair
    args = build()
    _commit(args, advance)
    _, _, _, sign, _, successor, *_ = case
    third_raw = sign(successor(args["candidate_record"], payload=successor()))
    third = replace(args["candidate"], expected_epoch=3, expected_sha256=sha256_hex(third_raw))
    advance(third, third_raw, previous=args["candidate"])
    with pytest.raises(adoption.PinReconciliationError, match="unexpected_epoch_state"):
        adoption.reconcile_epoch_pins(**args)
