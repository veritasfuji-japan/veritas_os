"""Schema-first tests for bind-boundary governance artifacts."""

from __future__ import annotations

from dataclasses import replace

import pytest

from veritas_os.api.schemas import BindReceipt as ApiBindReceipt
from veritas_os.api.schemas import DecideResponse
from veritas_os.api.schemas import ExecutionIntent as ApiExecutionIntent
from veritas_os.policy.bind_artifacts import BindReceipt, ExecutionIntent, FinalOutcome
from veritas_os.policy.bind_artifacts import append_bind_receipt_trustlog
from veritas_os.policy.bind_artifacts import append_execution_intent_trustlog
from veritas_os.policy.bind_artifacts import canonical_bind_receipt_json
from veritas_os.policy.bind_artifacts import canonical_execution_intent_json
from veritas_os.policy.bind_artifacts import find_bind_receipts, get_previous_bind_hash
from veritas_os.policy.bind_artifacts import hash_bind_receipt, hash_execution_intent


def test_execution_intent_model_creation() -> None:
    """ExecutionIntent should accept minimum decision-linked fields."""
    intent = ExecutionIntent(
        decision_id="dec-001",
        request_id="req-001",
        policy_snapshot_id="policy-v1",
        actor_identity="mission-control-operator",
        target_system="kubernetes",
        target_resource="deployment/api",
        intended_action="apply_patch",
        evidence_refs=["ev-1", "ev-2"],
        decision_hash="a" * 64,
        decision_ts="2026-04-20T12:00:00Z",
    )

    assert intent.execution_intent_id
    assert intent.policy_snapshot_id == "policy-v1"
    assert intent.actor_identity == "mission-control-operator"


def test_bind_receipt_model_creation() -> None:
    """BindReceipt should capture bind-time checks and lineage references."""
    receipt = BindReceipt(
        execution_intent_id="ei-001",
        decision_id="dec-001",
        live_state_fingerprint_before="fp-before",
        live_state_fingerprint_after="fp-after",
        authority_check_result={"ok": True},
        constraint_check_result={"ok": True},
        drift_check_result={"ok": True},
        risk_check_result={"ok": True},
        admissibility_result={"ok": True},
        final_outcome=FinalOutcome.COMMITTED,
        trustlog_hash="b" * 64,
        prev_bind_hash="c" * 64,
    )

    assert receipt.bind_receipt_id
    assert receipt.final_outcome is FinalOutcome.COMMITTED
    assert receipt.prev_bind_hash == "c" * 64


def test_bind_receipt_target_metadata_defaults_are_present() -> None:
    """BindReceipt serialization should expose canonical target metadata fields."""
    receipt = BindReceipt(
        execution_intent_id="ei-target-default",
        decision_id="dec-target-default",
        final_outcome=FinalOutcome.BLOCKED,
    )
    payload = receipt.to_dict()
    assert payload["target_path_type"] == "other"
    assert payload["target_label"] == "other"
    assert payload["operator_surface"] == "audit"
    assert payload["relevant_ui_href"] == "/audit"


def test_final_outcome_enum_serialization() -> None:
    """Enum should serialize to canonical uppercase contract values."""
    receipt = BindReceipt(
        execution_intent_id="ei-001",
        decision_id="dec-001",
        final_outcome=FinalOutcome.ESCALATED,
    )

    payload = receipt.to_dict()
    assert payload["final_outcome"] == "ESCALATED"


def test_deterministic_serialization_stability() -> None:
    """Canonical JSON serialization should be deterministic for same payload."""
    intent_a = ExecutionIntent(
        execution_intent_id="ei-fixed",
        decision_id="dec-001",
        request_id="req-001",
        policy_snapshot_id="policy-v1",
        actor_identity="actor",
        target_system="system",
        target_resource="resource",
        intended_action="action",
        evidence_refs=["ev-1"],
        decision_hash="d" * 64,
        decision_ts="2026-04-20T00:00:00Z",
    )
    intent_b = ExecutionIntent(
        execution_intent_id="ei-fixed",
        decision_id="dec-001",
        request_id="req-001",
        policy_snapshot_id="policy-v1",
        actor_identity="actor",
        target_system="system",
        target_resource="resource",
        intended_action="action",
        evidence_refs=["ev-1"],
        decision_hash="d" * 64,
        decision_ts="2026-04-20T00:00:00Z",
    )

    assert canonical_execution_intent_json(intent_a) == canonical_execution_intent_json(intent_b)


def test_hashing_stability_for_bind_receipt() -> None:
    """Hashing should remain stable when canonical payload is identical."""
    receipt_a = BindReceipt(
        bind_receipt_id="br-fixed",
        execution_intent_id="ei-001",
        decision_id="dec-001",
        bind_ts="2026-04-20T00:00:00Z",
        final_outcome=FinalOutcome.BLOCKED,
        trustlog_hash="e" * 64,
    )
    receipt_b = BindReceipt(
        bind_receipt_id="br-fixed",
        execution_intent_id="ei-001",
        decision_id="dec-001",
        bind_ts="2026-04-20T00:00:00Z",
        final_outcome=FinalOutcome.BLOCKED,
        trustlog_hash="e" * 64,
    )

    assert canonical_bind_receipt_json(receipt_a) == canonical_bind_receipt_json(receipt_b)
    assert hash_bind_receipt(receipt_a) == hash_bind_receipt(receipt_b)
    assert hash_execution_intent(
        ExecutionIntent(
            execution_intent_id="ei-fixed",
            decision_id="dec-001",
            request_id="req-001",
            policy_snapshot_id="policy-v1",
            actor_identity="actor",
            target_system="system",
            target_resource="resource",
            intended_action="action",
            evidence_refs=["ev-1"],
            decision_hash="f" * 64,
            decision_ts="2026-04-20T00:00:00Z",
        )
    ) == hash_execution_intent(
        ExecutionIntent(
            execution_intent_id="ei-fixed",
            decision_id="dec-001",
            request_id="req-001",
            policy_snapshot_id="policy-v1",
            actor_identity="actor",
            target_system="system",
            target_resource="resource",
            intended_action="action",
            evidence_refs=["ev-1"],
            decision_hash="f" * 64,
            decision_ts="2026-04-20T00:00:00Z",
        )
    )


def test_bind_receipt_hash_ignores_embedded_bind_receipt_hash_field() -> None:
    """Hash calculation must stay stable even after ``bind_receipt_hash`` is embedded."""
    receipt = BindReceipt(
        bind_receipt_id="br-hash",
        execution_intent_id="ei-hash",
        decision_id="dec-hash",
        bind_ts="2026-04-20T00:00:00Z",
        final_outcome=FinalOutcome.COMMITTED,
    )
    hash_before_embedding = hash_bind_receipt(receipt)
    hash_after_embedding = hash_bind_receipt(
        replace(receipt, bind_receipt_hash=hash_before_embedding)
    )

    assert hash_before_embedding == hash_after_embedding


def test_backward_compatibility_existing_decide_response_unchanged() -> None:
    """Existing decision artifact shape must remain usable without bind artifacts."""
    resp = DecideResponse(request_id="req-compat")
    assert resp.request_id == "req-compat"

    api_intent = ApiExecutionIntent(decision_id="dec-001", request_id="req-001")
    api_receipt = ApiBindReceipt(execution_intent_id="ei-001", decision_id="dec-001")
    assert api_intent.decision_id == "dec-001"
    assert api_receipt.decision_id == "dec-001"


@pytest.fixture()
def trustlog_env(tmp_path, monkeypatch):
    """Redirect TrustLog paths to temporary files with a generated key."""
    from veritas_os.logging import trust_log
    from veritas_os.logging.encryption import generate_key

    monkeypatch.setenv("VERITAS_ENCRYPTION_KEY", generate_key())
    monkeypatch.setattr(trust_log, "LOG_DIR", tmp_path, raising=False)
    monkeypatch.setattr(trust_log, "LOG_JSON", tmp_path / "trust_log.json", raising=False)
    monkeypatch.setattr(trust_log, "LOG_JSONL", tmp_path / "trust_log.jsonl", raising=False)
    monkeypatch.setattr(trust_log, "_append_stats", {"success": 0, "failure": 0}, raising=False)

    def _open_for_append():
        trust_log.LOG_JSONL.parent.mkdir(parents=True, exist_ok=True)
        return open(trust_log.LOG_JSONL, "a", encoding="utf-8")

    monkeypatch.setattr(trust_log, "open_trust_log_for_append", _open_for_append)
    return tmp_path


def test_trustlog_append_and_lineage_linkage_for_bind_receipt(trustlog_env) -> None:
    """Decision -> execution intent -> bind receipt should be linked in TrustLog."""
    intent = ExecutionIntent(
        execution_intent_id="ei-100",
        decision_id="dec-100",
        request_id="req-100",
        policy_snapshot_id="policy-v2",
        actor_identity="mission-control-operator",
        decision_hash="1" * 64,
    )
    intent_entry = append_execution_intent_trustlog(intent)
    assert intent_entry["kind"] == "governance.execution_intent"
    assert intent_entry["decision_id"] == "dec-100"

    receipt = BindReceipt(
        bind_receipt_id="br-100",
        execution_intent_id="ei-100",
        decision_id="dec-100",
        bind_ts="2026-04-20T00:00:00Z",
        final_outcome=FinalOutcome.COMMITTED,
    )
    stored_receipt = append_bind_receipt_trustlog(receipt)
    assert stored_receipt.trustlog_hash

    by_bind_id = find_bind_receipts(bind_receipt_id="br-100")
    by_intent_id = find_bind_receipts(execution_intent_id="ei-100")
    by_decision_id = find_bind_receipts(decision_id="dec-100")

    assert len(by_bind_id) == 1
    assert len(by_intent_id) == 1
    assert len(by_decision_id) == 1
    assert by_decision_id[0].execution_intent_id == "ei-100"
    assert by_decision_id[0].trustlog_hash == stored_receipt.trustlog_hash


def test_previous_bind_hash_chaining_uses_existing_trustlog(trustlog_env) -> None:
    """Second bind receipt should link to previous bind-receipt hash."""
    first = BindReceipt(
        bind_receipt_id="br-201",
        execution_intent_id="ei-200",
        decision_id="dec-200",
        bind_ts="2026-04-20T10:00:00Z",
        final_outcome=FinalOutcome.BLOCKED,
    )
    first_stored = append_bind_receipt_trustlog(first)

    second = replace(
        first,
        bind_receipt_id="br-202",
        bind_ts="2026-04-20T10:01:00Z",
        final_outcome=FinalOutcome.COMMITTED,
    )
    second_stored = append_bind_receipt_trustlog(second)

    assert first_stored.prev_bind_hash is None
    assert get_previous_bind_hash(decision_id="dec-200", execution_intent_id="ei-200")
    assert second_stored.prev_bind_hash == hash_bind_receipt(
        replace(first_stored, trustlog_hash="")
    )


@pytest.mark.parametrize(
    "receipt_id",
    [
        pytest.param("a1b2c3d4e5f64abc8defabcdefabcdef", id="control-uuid"),
        pytest.param("a1b2c3d4e5f64abc8defa09012345678", id="phone-shaped-uuid"),
    ],
)
def test_bind_receipt_uuid_survives_native_trustlog_roundtrip(
    trustlog_env, monkeypatch, receipt_id,
) -> None:
    """A native receipt identity must survive PII masking and encrypted readback."""
    from uuid import UUID

    from veritas_os.logging import trust_log
    from veritas_os.logging.encryption import decrypt
    from veritas_os.policy import bind_artifacts
    import json

    assert UUID(hex=receipt_id).version == 4
    assert UUID(hex=receipt_id).hex == receipt_id
    # Isolate the optional signed mirror only. Use the real native prepare,
    # redact, encrypt, append, fsync, decrypt, and receipt lookup functions.
    monkeypatch.setattr(trust_log, "append_signed_decision", lambda *a, **k: None)
    monkeypatch.setattr(bind_artifacts, "uuid4", lambda: UUID(hex=receipt_id))
    receipt = BindReceipt(
        execution_intent_id="ei-roundtrip",
        decision_id="dec-roundtrip",
        final_outcome=FinalOutcome.COMMITTED,
        revalidation_context={"note": "Contact test@example.invalid"},
    )
    stored = append_bind_receipt_trustlog(receipt)
    assert stored.bind_receipt_id == receipt_id
    lines = trust_log.LOG_JSONL.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("ENC:")
    entry = json.loads(decrypt(lines[0]))
    assert entry["kind"] == "governance.bind_receipt"
    # A successful lookup must not come from a disabled privacy control.
    assert "test@example.invalid" not in json.dumps(entry, ensure_ascii=False)
    assert "〔メール〕" in entry["bind_receipt"]["revalidation_context"]["note"]
    matches = find_bind_receipts(bind_receipt_id=receipt_id)
    # Report only synthetic identifier comparisons and counts, not log contents.
    assert (
        entry["bind_receipt_id"] == receipt_id,
        entry["bind_receipt"]["bind_receipt_id"] == receipt_id,
        len(matches),
    ) == (True, True, 1)
    assert matches[0].bind_receipt_id == receipt_id
    assert matches[0].trustlog_hash == stored.trustlog_hash
    assert matches[0].final_outcome == FinalOutcome.COMMITTED

def test_native_bind_uuid_pair_preserves_lineage_without_exempting_free_text(
    trustlog_env, monkeypatch,
) -> None:
    """Both native lineage IDs survive, but identical untyped text is masked."""
    from uuid import UUID

    from veritas_os.logging import trust_log
    from veritas_os.policy import bind_artifacts

    monkeypatch.setattr(trust_log, "append_signed_decision", lambda *a, **k: None)
    intent_id = "b1b2c3d4e5f64abc8defa08012345678"
    receipt_id = "a1b2c3d4e5f64abc8defa09012345678"
    generated = iter((UUID(hex=intent_id), UUID(hex=receipt_id)))
    monkeypatch.setattr(bind_artifacts, "uuid4", lambda: next(generated))
    intent = ExecutionIntent(
        decision_id="dec-native-lineage",
        approval_context={"note": intent_id},
    )
    intent_entry = append_execution_intent_trustlog(intent)
    assert intent_entry["execution_intent_id"] == intent_id
    assert intent_entry["execution_intent"]["execution_intent_id"] == intent_id
    assert intent_id not in intent_entry["execution_intent"]["approval_context"]["note"]
    receipt = BindReceipt(
        execution_intent_id=intent.execution_intent_id,
        decision_id=intent.decision_id,
        revalidation_context={"bind_receipt_id": receipt_id, "note": "test@example.invalid"},
    )
    stored = append_bind_receipt_trustlog(receipt)
    entries = list(trust_log.iter_trust_log())
    assert len(entries) == 2
    assert entries[0]["execution_intent_id"] == intent_id
    entry = entries[1]
    assert entry["bind_receipt_id"] == receipt_id
    assert entry["execution_intent_id"] == intent_id
    assert entry["bind_receipt"]["execution_intent_id"] == intent_id
    assert entry["bind_receipt"]["bind_receipt_id"] == receipt_id
    assert receipt_id not in entry["bind_receipt"]["revalidation_context"]["bind_receipt_id"]
    assert "test@example.invalid" not in entry["bind_receipt"]["revalidation_context"]["note"]
    assert entry["_data_classification"]["fields"]["bind_receipt_id"] == "identifier"
    matches = find_bind_receipts(execution_intent_id=intent_id)
    assert len(matches) == 1
    assert matches[0].bind_receipt_id == receipt_id
    assert matches[0].trustlog_hash == stored.trustlog_hash


def test_generic_json_cannot_opt_into_native_bind_uuid_preservation(
    trustlog_env, monkeypatch,
) -> None:
    """A fabricated envelope, even with valid paired UUIDs, gets generic redaction."""
    import json

    from veritas_os.logging import trust_log
    from veritas_os.policy.bind_artifacts import build_bind_receipt_trustlog_entry

    monkeypatch.setattr(trust_log, "append_signed_decision", lambda *a, **k: None)
    receipt_id = "a1b2c3d4e5f64abc8defa09012345678"
    receipt = BindReceipt(bind_receipt_id=receipt_id, decision_id="dec-generic")
    generic = json.loads(json.dumps(build_bind_receipt_trustlog_entry(receipt.to_dict())))
    entry = trust_log.append_trust_log(generic)
    assert entry["bind_receipt_id"] != receipt_id
    assert entry["bind_receipt"]["bind_receipt_id"] != receipt_id
    assert find_bind_receipts(bind_receipt_id=receipt_id) == []


@pytest.mark.parametrize("sensitive_id", ["test@example.invalid", "sk-" + "x" * 24])
def test_native_bind_uuid_preservation_rejects_non_uuid_sensitive_values(
    trustlog_env, monkeypatch, sensitive_id,
) -> None:
    """The native writer is not a general field-name exemption for secrets."""
    import json

    from veritas_os.logging import trust_log

    monkeypatch.setattr(trust_log, "append_signed_decision", lambda *a, **k: None)
    append_bind_receipt_trustlog(BindReceipt(
        bind_receipt_id=sensitive_id,
        execution_intent_id=sensitive_id,
        decision_id="dec-non-uuid",
    ))
    entries = list(trust_log.iter_trust_log())
    assert len(entries) == 1
    assert sensitive_id not in json.dumps(entries[0], ensure_ascii=False)
    assert find_bind_receipts(bind_receipt_id=sensitive_id) == []


@pytest.fixture()
def bind_signed_local_env(trustlog_env, monkeypatch):
    """Use actual file signing and an isolated local mirror, never a remote sink."""
    from veritas_os.audit import trustlog_signed

    signed_path = trustlog_env / "signed-bind.jsonl"
    mirror_path = trustlog_env / "mirror-bind.jsonl"
    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", signed_path)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", trustlog_env / "keys" / "priv.key")
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", trustlog_env / "keys" / "pub.key")
    monkeypatch.setenv("VERITAS_TRUSTLOG_SIGNER_BACKEND", "file")
    monkeypatch.setenv("VERITAS_TRUSTLOG_MIRROR_BACKEND", "local")
    monkeypatch.setenv("VERITAS_TRUSTLOG_WORM_MIRROR_PATH", str(mirror_path))
    monkeypatch.setenv("VERITAS_TRUSTLOG_WORM_HARD_FAIL", "1")
    monkeypatch.setenv("VERITAS_TRUSTLOG_ANCHOR_BACKEND", "noop")
    monkeypatch.setenv("VERITAS_TRUSTLOG_TRANSPARENCY_REQUIRED", "0")
    monkeypatch.setenv("VERITAS_TRUSTLOG_VERIFY_MIRROR_REMOTE", "0")
    return signed_path, mirror_path


def test_generated_bind_lineage_survives_real_local_signed_mirror(
    bind_signed_local_env, monkeypatch,
) -> None:
    """Generated IDs survive full-ledger readback and real local witness signing."""
    import json
    from uuid import UUID

    from veritas_os.audit import trustlog_signed
    from veritas_os.audit.trustlog_verify import verify_full_ledger
    from veritas_os.logging import trust_log
    from veritas_os.policy import bind_artifacts
    from veritas_os.security.hash import sha256_of_canonical_json

    native_intent = UUID(hex="b1b2c3d4e5f64abc8defa08012345678")
    native_receipt = UUID(hex="a1b2c3d4e5f64abc8defa09012345678")
    generated = iter((native_intent, native_receipt))
    monkeypatch.setattr(bind_artifacts, "uuid4", lambda: next(generated))
    intent = ExecutionIntent(
        decision_id="dec-generated-signed",
        approval_context={"note": "test@example.invalid"},
    )
    assert intent.execution_intent_id == native_intent.hex
    append_execution_intent_trustlog(intent)
    receipt = BindReceipt(
        execution_intent_id=intent.execution_intent_id,
        decision_id=intent.decision_id,
        final_outcome=FinalOutcome.COMMITTED,
        revalidation_context={"note": "test@example.invalid"},
    )
    assert receipt.bind_receipt_id == native_receipt.hex
    stored = append_bind_receipt_trustlog(receipt)
    rows = list(trust_log.iter_trust_log())
    assert len(rows) == 2
    assert rows[0]["execution_intent_id"] == native_intent.hex
    assert rows[1]["execution_intent_id"] == native_intent.hex
    assert rows[1]["bind_receipt_id"] == native_receipt.hex
    assert rows[1]["sha256"] == stored.trustlog_hash
    assert "test@example.invalid" not in json.dumps(rows, ensure_ascii=False)
    encrypted_lines = trust_log.LOG_JSONL.read_text(encoding="utf-8").splitlines()
    assert len(encrypted_lines) == 2
    assert all(line.startswith("ENC:") for line in encrypted_lines)
    full = verify_full_ledger(trust_log.LOG_JSONL)
    assert full["ok"] and full["chain_ok"] and full["valid_entries"] == 2
    signed_path, mirror_path = bind_signed_local_env
    assert signed_path.read_bytes() == mirror_path.read_bytes()
    witness = [
        json.loads(line) for line in signed_path.read_text(encoding="utf-8").splitlines()
    ]
    assert len(witness) == 2
    assert all(trustlog_signed.verify_signature(row) for row in witness)
    for row, signed in zip(rows, witness):
        assert signed["full_payload_hash"] == sha256_of_canonical_json(row)
        assert signed["artifact_ref"]["artifact_locator"] == "sha256:" + row["sha256"]
        assert signed["payload_hash"] == sha256_of_canonical_json(signed["decision_payload"])
    assert witness[0]["previous_hash"] is None
    assert witness[1]["previous_hash"] == sha256_of_canonical_json(witness[0])


def test_caller_supplied_bind_uuid_does_not_acquire_native_privilege(
    trustlog_env, monkeypatch,
) -> None:
    """RED candidate: caller-supplied UUIDs must not bypass ordinary redaction."""
    from veritas_os.logging import trust_log
    from veritas_os.logging.redact import redact_entry
    from veritas_os.policy import (
        append_bind_receipt_trustlog as public_append_receipt,
        append_execution_intent_trustlog as public_append_intent,
    )
    from veritas_os.policy.bind_artifacts import (
        build_bind_receipt_trustlog_entry,
        build_execution_intent_trustlog_entry,
    )

    # Synthetic UUID fixtures from the existing regression; no real PII.
    supplied_intent = "b1b2c3d4e5f64abc8defa08012345678"
    supplied_receipt = "a1b2c3d4e5f64abc8defa09012345678"
    monkeypatch.setattr(trust_log, "append_signed_decision", lambda *a, **k: None)
    intent = ExecutionIntent(
        execution_intent_id=supplied_intent,
        decision_id="dec-caller-supplied",
    )
    receipt = BindReceipt(
        bind_receipt_id=supplied_receipt,
        execution_intent_id=supplied_intent,
        decision_id=intent.decision_id,
    )
    generic_intent = redact_entry(build_execution_intent_trustlog_entry(intent))
    generic_receipt = redact_entry(build_bind_receipt_trustlog_entry(receipt.to_dict()))
    # The fixture must actually exercise an existing redaction rule.
    assert generic_intent["execution_intent_id"] != supplied_intent
    assert generic_receipt["bind_receipt_id"] != supplied_receipt
    public_append_intent(intent)
    public_append_receipt(receipt)
    rows = list(trust_log.iter_trust_log())
    assert len(rows) == 2
    assert (
        rows[0]["execution_intent_id"],
        rows[0]["execution_intent"]["execution_intent_id"],
        rows[1]["execution_intent_id"],
        rows[1]["bind_receipt_id"],
        rows[1]["bind_receipt"]["execution_intent_id"],
        rows[1]["bind_receipt"]["bind_receipt_id"],
    ) == (
        generic_intent["execution_intent_id"],
        generic_intent["execution_intent"]["execution_intent_id"],
        generic_receipt["execution_intent_id"],
        generic_receipt["bind_receipt_id"],
        generic_receipt["bind_receipt"]["execution_intent_id"],
        generic_receipt["bind_receipt"]["bind_receipt_id"],
    )


def test_generated_bind_origin_is_not_recreated_by_json_roundtrip(
    trustlog_env, monkeypatch,
) -> None:
    """An identical JSON value does not carry generation privilege."""
    import json
    from uuid import UUID

    from veritas_os.logging import trust_log
    from veritas_os.policy import bind_artifacts
    from veritas_os.policy.bind_core.normalizers import normalize_execution_intent

    generated_id = "b1b2c3d4e5f64abc8defa08012345678"
    monkeypatch.setattr(bind_artifacts, "uuid4", lambda: UUID(hex=generated_id))
    monkeypatch.setattr(trust_log, "append_signed_decision", lambda *a, **k: None)
    generated = ExecutionIntent(decision_id="dec-json-origin")
    decoded = json.loads(json.dumps(generated.to_dict()))
    reconstructed = normalize_execution_intent(decoded)
    assert decoded["execution_intent_id"] == generated_id
    assert hash_execution_intent(generated) == hash_execution_intent(reconstructed)
    first = append_execution_intent_trustlog(generated)
    second = append_execution_intent_trustlog(reconstructed)
    assert first["execution_intent_id"] == generated_id
    assert second["execution_intent_id"] != generated_id
    assert second["execution_intent"]["execution_intent_id"] != generated_id
