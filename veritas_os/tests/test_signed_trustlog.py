from __future__ import annotations

import base64
import json
from datetime import timezone

from fastapi.testclient import TestClient
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import veritas_os.api.server as server
from veritas_os.audit import trustlog_signed
from veritas_os.audit.trustlog_verify import verify_witness_ledger


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("VERITAS_API_KEY", "test-key")
    return TestClient(server.app)


def test_append_and_verify_signed_trustlog(monkeypatch, tmp_path):
    log_path = tmp_path / "trustlog.jsonl"
    private_key = tmp_path / "keys" / "priv.key"
    public_key = tmp_path / "keys" / "pub.key"

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", private_key)
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", public_key)

    entry = trustlog_signed.append_signed_decision({"request_id": "r1", "decision": "allow"})

    assert entry["decision_id"]
    assert entry["payload_hash"]
    assert entry["signer_type"] == "file"
    assert entry["signer_key_id"]
    assert trustlog_signed.verify_signature(entry) is True

    verify_result = trustlog_signed.verify_trustlog_chain(path=log_path)
    assert verify_result["ok"] is True
    assert verify_result["entries_checked"] == 1

    verified = trustlog_signed.verify_trustlog_chain(
        path=log_path, target_payload_hash=entry["payload_hash"],
    )
    assert verified["target_payload_verified"] is True

    changed = {**entry["decision_payload"], "decision": "reject"}
    from veritas_os.security.hash import sha256_of_canonical_json

    unrelated = trustlog_signed.verify_trustlog_chain(
        path=log_path, target_payload_hash=sha256_of_canonical_json(changed),
    )
    assert unrelated["ok"] is True
    assert unrelated["target_payload_verified"] is False


def test_detect_tampering(monkeypatch, tmp_path):
    log_path = tmp_path / "trustlog.jsonl"
    private_key = tmp_path / "keys" / "priv.key"
    public_key = tmp_path / "keys" / "pub.key"

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", private_key)
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", public_key)

    trustlog_signed.append_signed_decision({"request_id": "r1", "decision": "allow"})

    lines = log_path.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    first["decision_payload"]["decision"] = "reject"
    log_path.write_text(json.dumps(first, ensure_ascii=False) + "\n", encoding="utf-8")

    tamper_result = trustlog_signed.detect_tampering(path=log_path)
    assert tamper_result["tampered"] is True
    assert tamper_result["issues"]


def test_trustlog_verify_and_export_api(client, monkeypatch, tmp_path):
    log_path = tmp_path / "trustlog.jsonl"
    private_key = tmp_path / "keys" / "priv.key"
    public_key = tmp_path / "keys" / "pub.key"

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", private_key)
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", public_key)

    trustlog_signed.append_signed_decision({"request_id": "r-api", "decision": "allow"})

    verify_resp = client.get("/v1/trustlog/verify", headers={"X-API-Key": "test-key"})
    assert verify_resp.status_code == 200
    verification = verify_resp.json()
    assert verification["ok"] is True
    assert verification["summary"]["mirror_verification"]["status"] == "unverified"

    export_resp = client.get("/v1/trustlog/export", headers={"X-API-Key": "test-key"})
    assert export_resp.status_code == 200
    body = export_resp.json()
    assert body["count"] == 1
    assert body["entries"][0]["decision_payload"]["request_id"] == "r-api"


def test_worm_mirror_and_verify_metadata(monkeypatch, tmp_path):
    log_path = tmp_path / "trustlog.jsonl"
    mirror_path = tmp_path / "worm" / "trustlog_mirror.jsonl"
    private_key = tmp_path / "keys" / "priv.key"
    public_key = tmp_path / "keys" / "pub.key"

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", private_key)
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", public_key)
    monkeypatch.setenv("VERITAS_TRUSTLOG_WORM_MIRROR_PATH", str(mirror_path))

    entry = trustlog_signed.append_signed_decision(
        {"request_id": "r-worm", "decision": "allow"}
    )

    assert entry["worm_mirror"]["configured"] is True
    assert entry["worm_mirror"]["ok"] is True
    assert mirror_path.exists()

    verify_result = trustlog_signed.verify_trustlog_chain(path=log_path)
    assert verify_result["ok"] is True
    assert verify_result["worm_mirror"]["configured"] is True
    assert verify_result["worm_mirror"]["exists"] is True
    assert verify_result["worm_mirror"]["entries"] == 1
    assert verify_result["summary"]["mirror_verification"]["status"] == "unverified"
    assert verify_result["key_management"]["public_key_present"] is True
    assert verify_result["key_management"]["signer_type"] == "file"
    assert verify_result["key_management"]["signer_key_id"]


def test_worm_hard_fail_mode_raises_when_mirror_write_fails(monkeypatch, tmp_path):
    log_path = tmp_path / "trustlog.jsonl"
    private_key = tmp_path / "keys" / "priv.key"
    public_key = tmp_path / "keys" / "pub.key"
    read_only_dir = tmp_path / "mirror_dir"
    read_only_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", private_key)
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", public_key)
    monkeypatch.setenv("VERITAS_TRUSTLOG_WORM_MIRROR_PATH", str(read_only_dir))
    monkeypatch.setenv("VERITAS_TRUSTLOG_WORM_HARD_FAIL", "1")

    with pytest.raises(trustlog_signed.SignedTrustLogWriteError, match="worm_mirror_write_failed"):
        trustlog_signed.append_signed_decision({"request_id": "r-hard-fail", "decision": "allow"})


def test_resume_publisher_retries_required_local_mirror_without_duplicates(monkeypatch, tmp_path):
    from contextlib import nullcontext

    from veritas_os.core import shared_halt_audit
    from veritas_os.logging import paths, trust_log
    from veritas_os.logging.encryption import encrypt

    native = tmp_path / "trust_log.jsonl"
    signed = tmp_path / "trustlog.jsonl"
    mirror = tmp_path / "mirror.jsonl"
    mirror.mkdir()
    monkeypatch.setattr(paths, "LOG_JSONL", native)
    monkeypatch.setattr(trust_log, "LOG_DIR", tmp_path)
    monkeypatch.setattr(trust_log, "LOG_JSONL", native)
    monkeypatch.setattr(trust_log, "LOG_JSON", tmp_path / "trust_log.json")
    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", signed)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", tmp_path / "private.key")
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", tmp_path / "public.key")
    monkeypatch.setenv("VERITAS_TRUSTLOG_MIRROR_BACKEND", "local")
    monkeypatch.setenv("VERITAS_TRUSTLOG_WORM_MIRROR_PATH", str(mirror))
    monkeypatch.setenv("VERITAS_TRUSTLOG_WORM_HARD_FAIL", "1")
    monkeypatch.setenv("VERITAS_DEPLOYMENT_ID", "fixture-deployment")
    encrypted = encrypt(json.dumps([
        {"kind": "governance.execution_intent", "request_id": "fixture-request"},
        {"kind": "governance.bind_receipt", "request_id": "fixture-request"},
    ]))

    class Outbox:
        published = False
        retries = 0

        def execute(self, statement, _params):
            if "SELECT halt_id" in statement:
                return self
            if "SET next_attempt_at" in statement:
                self.retries += 1
            elif "SET published_at" in statement:
                self.published = True
            else:
                pytest.fail(f"Unexpected outbox statement: {statement}")
            return None

        def fetchone(self):
            if not self.published:
                return "fixture-halt", "fixture-receipt", encrypted
            return None

    outbox = Outbox()
    monkeypatch.setattr(shared_halt_audit.shared_halt, "transaction", lambda: nullcontext(outbox))
    assert shared_halt_audit.publish_next_resume_audit()
    assert outbox.retries == 1
    assert not outbox.published
    assert mirror.is_dir()
    first_signed = signed.read_bytes()
    assert len(first_signed.splitlines()) == 1

    mirror.rmdir()
    assert shared_halt_audit.publish_next_resume_audit()
    assert outbox.published
    assert signed.read_bytes().startswith(first_signed)
    assert mirror.read_bytes() == signed.read_bytes()
    assert len(mirror.read_bytes().splitlines()) == 2
    assert len(list(trust_log.iter_trust_log())) == 2

    # A lost outbox commit must not append either record again.
    outbox.published = False
    assert shared_halt_audit.publish_next_resume_audit()
    assert outbox.published
    assert mirror.read_bytes() == signed.read_bytes()
    assert len(mirror.read_bytes().splitlines()) == 2
    assert len(list(trust_log.iter_trust_log())) == 2


@pytest.mark.parametrize("mirror_mode", ["single_entry_objects", "sealed_segments"])
@pytest.mark.parametrize("fail_second_put", [False, True])
def test_resume_publisher_waits_for_s3_objects(monkeypatch, tmp_path, mirror_mode, fail_second_put):
    from contextlib import nullcontext
    from datetime import timedelta
    from io import BytesIO
    from unittest.mock import Mock

    from veritas_os.audit.storage_mirror import S3ObjectLockMirror
    from veritas_os.core import shared_halt_audit
    from veritas_os.logging import paths, trust_log
    from veritas_os.logging.encryption import encrypt

    native = tmp_path / "trust_log.jsonl"
    signed = tmp_path / "trustlog.jsonl"
    monkeypatch.setattr(paths, "LOG_JSONL", native)
    monkeypatch.setattr(trust_log, "LOG_DIR", tmp_path)
    monkeypatch.setattr(trust_log, "LOG_JSONL", native)
    monkeypatch.setattr(trust_log, "LOG_JSON", tmp_path / "trust_log.json")
    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", signed)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", tmp_path / "private.key")
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", tmp_path / "public.key")
    monkeypatch.setenv("VERITAS_TRUSTLOG_MIRROR_BACKEND", "s3_object_lock")
    if mirror_mode == "single_entry_objects":
        monkeypatch.delenv("VERITAS_TRUSTLOG_S3_MIRROR_MODE", raising=False)
    else:
        monkeypatch.setenv("VERITAS_TRUSTLOG_S3_MIRROR_MODE", mirror_mode)
    monkeypatch.setenv("VERITAS_DEPLOYMENT_ID", "fixture-deployment")
    encrypted = encrypt(json.dumps([
        {"kind": "governance.execution_intent", "request_id": "fixture-request"},
        {"kind": "governance.bind_receipt", "request_id": "fixture-request"},
    ]))
    objects = {}
    retention = {}
    attempts = []

    class AlreadyExists(Exception):
        response = {"ResponseMetadata": {"HTTPStatusCode": 412}}

    class FakeS3:
        def put_object(
            self, *, Key, Body, IfNoneMatch, ContentType,
            ObjectLockMode, ObjectLockRetainUntilDate, **_kwargs,
        ):
            assert IfNoneMatch == "*"
            attempts.append(Key)
            if Key in objects:
                raise AlreadyExists
            if fail_second_put and len(objects) == 1:
                raise OSError("fixture second object unavailable")
            objects[Key] = Body
            retention[Key] = {
                "ObjectLockMode": ObjectLockMode,
                "ObjectLockRetainUntilDate": ObjectLockRetainUntilDate,
            }
            return {"VersionId": "fixture-version"}

        def get_object(self, *, Bucket, Key):
            assert Bucket == "fixture-bucket"
            return {
                "Body": BytesIO(objects[Key]), "VersionId": "fixture-version", **retention[Key],
            }

    def build_mirror(**_kwargs):
        return S3ObjectLockMirror(
            bucket="fixture-bucket",
            prefix="audit",
            mirror_mode=mirror_mode,
            segment_max_entries=100,
            object_lock_mode="COMPLIANCE",
            retention_days=30,
            s3_client=FakeS3(),
        )

    outbox = Mock()
    statements = []

    def execute(statement, _params):
        if "SELECT halt_id" in statement:
            return outbox
        if "SET published_at" in statement:
            assert len(objects) == (4 if mirror_mode == "sealed_segments" else 2)
            statements.append("published")
        elif "SET next_attempt_at" in statement:
            statements.append("retry")
        else:
            pytest.fail(f"Unexpected outbox statement: {statement}")

    outbox.execute.side_effect = execute
    outbox.fetchone.return_value = "fixture-halt", "fixture-receipt", encrypted
    monkeypatch.setattr(trustlog_signed, "build_storage_mirror", build_mirror)
    monkeypatch.setattr(shared_halt_audit.shared_halt, "transaction", lambda: nullcontext(outbox))
    observe_latency = Mock()
    record_failure = Mock()
    monkeypatch.setattr(trustlog_signed, "observe_trustlog_mirror_latency", observe_latency)
    monkeypatch.setattr(trustlog_signed, "record_trustlog_mirror_failure", record_failure)

    assert shared_halt_audit.publish_next_resume_audit()
    initial_publications = 1 if fail_second_put and mirror_mode == "sealed_segments" else 2
    assert observe_latency.call_count == initial_publications
    for observation in observe_latency.call_args_list:
        assert observation.args[0] == "s3_object_lock"
        assert observation.args[1] >= 0
    if fail_second_put:
        record_failure.assert_called_once_with(
            "s3_object_lock", "OSError: fixture second object unavailable",
        )
        assert statements == ["retry"]
        assert len(objects) == 1
        first_key, original = next(iter(objects.items()))
        partial_ledger = signed.read_bytes()
        assert partial_ledger.splitlines(keepends=True)[0] == original

        fail_second_put = False
        assert shared_halt_audit.publish_next_resume_audit()
        assert statements == ["retry", "published"]
        assert observe_latency.call_count == initial_publications + 2
        assert record_failure.call_count == 1
        assert attempts[0] == attempts[2] == first_key
        assert attempts[1] == attempts[3]
        assert objects[first_key] == original
        assert signed.read_bytes().startswith(partial_ledger)
    else:
        assert statements == ["published"]
        record_failure.assert_not_called()

    ledger = signed.read_bytes()
    assert len(ledger.splitlines()) == len(list(trust_log.iter_trust_log())) == 2
    if mirror_mode == "single_entry_objects":
        assert set(objects.values()) == set(ledger.splitlines(keepends=True))
        assert all(key.startswith("audit/trustlog/entries/resume-v1/") for key in objects)
    for key, body in objects.items():
        if key.endswith(".json"):
            manifest = json.loads(body)
            segment_key, manifest_key = manifest["object_keys_written"]
            assert manifest_key == key
            assert manifest["entry_count"] == 1
            assert objects[segment_key] in ledger.splitlines(keepends=True)

    # A lost outbox update must reuse both confirmed object pairs without signing again.
    before = objects.copy()
    with monkeypatch.context() as retry:
        retry.setattr(
            trustlog_signed, "_resolve_signer",
            Mock(side_effect=OSError("fixture signer unavailable")),
        )
        assert shared_halt_audit.publish_next_resume_audit()
    assert statements[-2:] == ["published", "published"]
    assert objects == before
    assert signed.read_bytes() == ledger

    # The outbox must wait if an object has insufficient or unverifiable retention.
    first_key, second_key = tuple(objects)[:2]
    for key, field, value in (
        (first_key, "ObjectLockMode", "GOVERNANCE"),
        (second_key, "ObjectLockRetainUntilDate", None),
        (
            second_key,
            "ObjectLockRetainUntilDate",
            retention[second_key]["ObjectLockRetainUntilDate"] - timedelta(days=1),
        ),
    ):
        original = retention[key][field]
        retention[key][field] = value
        assert shared_halt_audit.publish_next_resume_audit()
        assert statements[-1] == "retry"
        retention[key][field] = original

    assert shared_halt_audit.publish_next_resume_audit()
    assert statements[-1] == "published"
    assert objects == before

    # Conflicting bytes at a publication identity must remain unpublished.
    segment_key = next(key for key in objects if key.endswith(".jsonl"))
    objects[segment_key] = b"unexpected object"
    assert shared_halt_audit.publish_next_resume_audit()
    assert statements[-1] == "retry"
    assert objects[segment_key] == b"unexpected object"
    assert signed.read_bytes() == ledger


@pytest.mark.parametrize("retry_second", [True, False])
def test_required_local_mirror_restores_ledger_order(monkeypatch, tmp_path, retry_second):
    ledger = tmp_path / "trustlog.jsonl"
    mirror = tmp_path / "mirror.jsonl"
    mirror.mkdir()
    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", ledger)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", tmp_path / "private.key")
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", tmp_path / "public.key")
    monkeypatch.setenv("VERITAS_TRUSTLOG_MIRROR_BACKEND", "local")
    monkeypatch.setenv("VERITAS_TRUSTLOG_WORM_MIRROR_PATH", str(mirror))
    monkeypatch.setenv("VERITAS_TRUSTLOG_WORM_HARD_FAIL", "1")

    first = {"request_id": "first"}
    second = {"request_id": "second"}
    with pytest.raises(trustlog_signed.SignedTrustLogWriteError):
        trustlog_signed.append_signed_decision(first, retry_local_mirror=True)
    mirror.rmdir()

    # A subsequent publication can run while the outbox delays the first retry.
    trustlog_signed.append_signed_decision(second, retry_local_mirror=retry_second)
    assert mirror.read_bytes() == ledger.read_bytes()
    assert trustlog_signed.verify_trustlog_chain(path=mirror)["ok"] is True

    trustlog_signed.append_signed_decision(first, retry_local_mirror=True)
    assert mirror.read_bytes() == ledger.read_bytes()
    assert len(mirror.read_bytes().splitlines()) == 2

    # Divergent append-only history must remain available for operator review.
    mirror.write_bytes(b"unexpected\n")
    with pytest.raises(trustlog_signed.SignedTrustLogWriteError, match="worm_mirror_prefix_mismatch"):
        trustlog_signed.append_signed_decision(first, retry_local_mirror=True)
    assert mirror.read_bytes() == b"unexpected\n"
    assert len(ledger.read_bytes().splitlines()) == 2


@pytest.mark.parametrize("matches_ledger", [True, False])
def test_required_local_mirror_recovers_partial_utf8_tail(monkeypatch, tmp_path, matches_ledger):
    ledger = tmp_path / "trustlog.jsonl"
    mirror = tmp_path / "mirror.jsonl"
    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", ledger)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", tmp_path / "private.key")
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", tmp_path / "public.key")
    monkeypatch.setenv("VERITAS_TRUSTLOG_MIRROR_BACKEND", "local")
    monkeypatch.setenv("VERITAS_TRUSTLOG_WORM_MIRROR_PATH", str(mirror))
    monkeypatch.setenv("VERITAS_TRUSTLOG_WORM_HARD_FAIL", "1")

    first = {"request_id": "first"}
    second = {"request_id": "監査"}
    for entry in (first, second):
        trustlog_signed.append_signed_decision(entry, retry_local_mirror=True)

    expected = ledger.read_bytes()
    marker = "監".encode()
    end = expected.index(marker) + 1
    partial = expected[:end]
    if not matches_ledger:
        partial = partial[:-1] + b"x"
    mirror.write_bytes(partial)

    if matches_ledger:
        trustlog_signed.append_signed_decision(second, retry_local_mirror=True)
        trustlog_signed.append_signed_decision(second, retry_local_mirror=True)
        assert mirror.read_bytes() == expected
        assert trustlog_signed.verify_trustlog_chain(path=mirror)["ok"] is True
    else:
        with pytest.raises(trustlog_signed.SignedTrustLogWriteError, match="worm_mirror_prefix_mismatch"):
            trustlog_signed.append_signed_decision(second, retry_local_mirror=True)
        assert mirror.read_bytes() == partial
    assert ledger.read_bytes() == expected


def test_local_transparency_backend_returns_structured_receipt(monkeypatch, tmp_path):
    """Local spool backend persists a normalized anchor receipt."""
    log_path = tmp_path / "trustlog.jsonl"
    anchor_path = tmp_path / "anchor_spool.jsonl"

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setenv("VERITAS_TRUSTLOG_ANCHOR_BACKEND", "local")
    monkeypatch.setenv("VERITAS_TRUSTLOG_TRANSPARENCY_LOG_PATH", str(anchor_path))

    entry = trustlog_signed.append_signed_decision({"request_id": "r-anchor-local"})

    assert entry["anchor_backend"] == "local"
    assert entry["anchor_status"] == "anchored"
    assert isinstance(entry["anchor_receipt"], dict)
    assert entry["anchor_receipt"]["receipt_location"] == str(anchor_path)
    assert entry["anchor_receipt"]["receipt_payload_hash"]
    assert anchor_path.exists()


def test_noop_transparency_backend_returns_structured_receipt(monkeypatch, tmp_path):
    """No-op backend reports skipped status and does not require spool path."""
    log_path = tmp_path / "trustlog.jsonl"
    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setenv("VERITAS_TRUSTLOG_ANCHOR_BACKEND", "noop")
    monkeypatch.delenv("VERITAS_TRUSTLOG_TRANSPARENCY_LOG_PATH", raising=False)

    entry = trustlog_signed.append_signed_decision({"request_id": "r-anchor-noop"})

    assert entry["anchor_backend"] == "noop"
    assert entry["anchor_status"] == "skipped"
    assert entry["anchor_receipt"]["receipt_location"] is None
    assert entry["anchor_receipt"]["receipt_payload_hash"] is None


def test_transparency_backend_exception_handled(monkeypatch, tmp_path):
    """Backend exceptions are converted into failed anchor receipts."""
    log_path = tmp_path / "trustlog.jsonl"
    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setenv("VERITAS_TRUSTLOG_ANCHOR_BACKEND", "local")
    monkeypatch.setenv(
        "VERITAS_TRUSTLOG_TRANSPARENCY_LOG_PATH",
        str(tmp_path / "anchor_spool.jsonl"),
    )

    original_append = trustlog_signed._append_line

    def _fail_anchor(path, line):
        if str(path).endswith("anchor_spool.jsonl"):
            raise OSError("anchor unavailable")
        original_append(path, line)

    monkeypatch.setattr(trustlog_signed, "_append_line", _fail_anchor)
    entry = trustlog_signed.append_signed_decision({"request_id": "r-anchor-failure"})

    assert entry["anchor_status"] == "failed"
    assert entry["anchor_receipt"]["error"].startswith("OSError:")


def test_anchor_receipt_structure_verified(monkeypatch, tmp_path):
    """Witness verification validates anchor receipt structure when present."""
    log_path = tmp_path / "trustlog.jsonl"
    anchor_path = tmp_path / "anchor_spool.jsonl"
    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setenv("VERITAS_TRUSTLOG_ANCHOR_BACKEND", "local")
    monkeypatch.setenv("VERITAS_TRUSTLOG_TRANSPARENCY_LOG_PATH", str(anchor_path))

    entry = trustlog_signed.append_signed_decision({"request_id": "r-anchor-verify"})
    result = verify_witness_ledger([entry], trustlog_signed.verify_signature)
    reasons = [err["reason"] for err in result["detailed_errors"]]
    assert "anchor_receipt_invalid_anchored_hash" not in reasons
    assert "anchor_receipt_missing" not in reasons

    bad_entry = dict(entry)
    bad_entry["anchor_receipt"] = dict(entry["anchor_receipt"])
    bad_entry["anchor_receipt"]["anchored_hash"] = "not-a-sha256"
    bad_result = verify_witness_ledger([bad_entry], trustlog_signed.verify_signature)
    reasons = [err["reason"] for err in bad_result["detailed_errors"]]
    assert "anchor_receipt_invalid_anchored_hash" in reasons


def test_aws_kms_signer_backend(monkeypatch, tmp_path):
    class FakeKmsClient:
        def __init__(self):
            self.private_key = Ed25519PrivateKey.generate()
            self.key_id = "arn:aws:kms:us-east-1:111122223333:key/example"

        def sign(self, *, KeyId, Message, MessageType, SigningAlgorithm):
            assert KeyId == self.key_id
            assert MessageType == "RAW"
            assert SigningAlgorithm == "EDDSA"
            return {"Signature": self.private_key.sign(Message)}

        def get_public_key(self, *, KeyId):
            assert KeyId == self.key_id
            public_der = self.private_key.public_key().public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            return {"PublicKey": public_der}

    class FakeBoto3:
        def __init__(self, client):
            self._client = client

        def client(self, service_name):
            assert service_name == "kms"
            return self._client

    log_path = tmp_path / "trustlog.jsonl"
    fake_kms = FakeKmsClient()
    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setenv("VERITAS_TRUSTLOG_SIGNER_BACKEND", "aws_kms")
    monkeypatch.setenv("VERITAS_TRUSTLOG_KMS_KEY_ID", fake_kms.key_id)
    monkeypatch.setattr(
        "veritas_os.security.signing.importlib.import_module",
        lambda module_name: FakeBoto3(fake_kms),
    )

    entry = trustlog_signed.append_signed_decision({"request_id": "r-kms", "decision": "allow"})
    assert entry["signer_type"] == "aws_kms"
    assert entry["signer_key_id"] == fake_kms.key_id
    assert trustlog_signed.verify_signature(entry) is True


def test_verify_signature_uses_entry_signer_metadata(monkeypatch):
    class FakeKmsClient:
        def __init__(self):
            self.private_key = Ed25519PrivateKey.generate()
            self.key_id = "arn:aws:kms:us-east-1:111122223333:key/verify"

        def sign(self, *, KeyId, Message, MessageType, SigningAlgorithm):
            assert KeyId == self.key_id
            assert MessageType == "RAW"
            assert SigningAlgorithm == "EDDSA"
            return {"Signature": self.private_key.sign(Message)}

        def get_public_key(self, *, KeyId):
            assert KeyId == self.key_id
            public_der = self.private_key.public_key().public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            return {"PublicKey": public_der}

    class FakeBoto3:
        def __init__(self, client):
            self._client = client

        def client(self, service_name):
            assert service_name == "kms"
            return self._client

    fake_kms = FakeKmsClient()
    monkeypatch.setenv("VERITAS_TRUSTLOG_SIGNER_BACKEND", "file")
    monkeypatch.setattr(
        "veritas_os.security.signing.importlib.import_module",
        lambda module_name: FakeBoto3(fake_kms),
    )

    payload_hash = "ab" * 32
    signature = fake_kms.sign(
        KeyId=fake_kms.key_id,
        Message=payload_hash.encode("utf-8"),
        MessageType="RAW",
        SigningAlgorithm="EDDSA",
    )["Signature"]
    entry = {
        "payload_hash": payload_hash,
        "signature": base64.urlsafe_b64encode(signature).decode("ascii"),
        "signer_type": "aws_kms",
        "signer_key_id": fake_kms.key_id,
    }
    assert trustlog_signed.verify_signature(entry) is True


def test_aws_kms_signer_requires_key_id(monkeypatch, tmp_path):
    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", tmp_path / "trustlog.jsonl")
    monkeypatch.setenv("VERITAS_TRUSTLOG_SIGNER_BACKEND", "aws_kms")
    monkeypatch.delenv("VERITAS_TRUSTLOG_KMS_KEY_ID", raising=False)

    with pytest.raises(trustlog_signed.SignedTrustLogWriteError, match="signed trust log append failed"):
        trustlog_signed.append_signed_decision({"request_id": "r-kms-missing", "decision": "allow"})


def test_local_mirror_backend_metadata(monkeypatch, tmp_path):
    log_path = tmp_path / "trustlog.jsonl"
    mirror_path = tmp_path / "worm" / "trustlog_mirror.jsonl"
    private_key = tmp_path / "keys" / "priv.key"
    public_key = tmp_path / "keys" / "pub.key"

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", private_key)
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", public_key)
    monkeypatch.setenv("VERITAS_TRUSTLOG_MIRROR_BACKEND", "local")
    monkeypatch.setenv("VERITAS_TRUSTLOG_WORM_MIRROR_PATH", str(mirror_path))

    entry = trustlog_signed.append_signed_decision({"request_id": "r-local-mirror", "decision": "allow"})
    assert entry["mirror_backend"] == "local"
    assert entry["mirror_receipt"] == {}


def test_s3_object_lock_mirror_backend(monkeypatch, tmp_path):
    class FakeS3Client:
        def __init__(self) -> None:
            self.calls = []

        def put_object(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "VersionId": "v1",
                "ETag": "\"etag123\"",
            }

    class FakeBoto3:
        def __init__(self, client):
            self._client = client

        def client(self, service_name, **kwargs):
            assert service_name == "s3"
            assert kwargs["region_name"] == "us-east-1"
            return self._client

    log_path = tmp_path / "trustlog.jsonl"
    private_key = tmp_path / "keys" / "priv.key"
    public_key = tmp_path / "keys" / "pub.key"
    fake_s3 = FakeS3Client()

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", private_key)
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", public_key)
    monkeypatch.setenv("VERITAS_TRUSTLOG_MIRROR_BACKEND", "s3_object_lock")
    monkeypatch.setenv("VERITAS_TRUSTLOG_S3_BUCKET", "trustlog-bucket")
    monkeypatch.setenv("VERITAS_TRUSTLOG_S3_PREFIX", "audit/worm")
    monkeypatch.setenv("VERITAS_TRUSTLOG_S3_REGION", "us-east-1")
    monkeypatch.setenv("VERITAS_TRUSTLOG_S3_OBJECT_LOCK_MODE", "GOVERNANCE")
    monkeypatch.setenv("VERITAS_TRUSTLOG_S3_RETENTION_DAYS", "30")
    monkeypatch.setattr(
        "veritas_os.audit.storage_mirror.importlib.import_module",
        lambda module_name: FakeBoto3(fake_s3),
    )

    entry = trustlog_signed.append_signed_decision({"request_id": "r-s3-mirror", "decision": "allow"})

    assert entry["mirror_backend"] == "s3_object_lock"
    assert entry["mirror_receipt"]["bucket"] == "trustlog-bucket"
    assert entry["mirror_receipt"]["version_id"] == "v1"
    assert entry["mirror_receipt"]["etag"] == "\"etag123\""
    assert entry["mirror_receipt"]["retention_mode"] == "GOVERNANCE"
    assert entry["mirror_receipt"]["retain_until_date"]
    assert fake_s3.calls
    assert "ObjectLockRetainUntilDate" in fake_s3.calls[0]
    assert fake_s3.calls[0]["ObjectLockMode"] == "GOVERNANCE"
    assert fake_s3.calls[0]["ObjectLockRetainUntilDate"].tzinfo == timezone.utc
    assert entry["mirror_receipt"]["retain_until_date"] == (
        fake_s3.calls[0]["ObjectLockRetainUntilDate"].isoformat().replace("+00:00", "Z")
    )
    assert fake_s3.calls[0]["ObjectLockRetainUntilDate"].microsecond == 0

    verify_result = trustlog_signed.verify_trustlog_chain(path=log_path)
    assert verify_result["worm_mirror"]["backend"] == "s3_object_lock"
    assert verify_result["worm_mirror"]["configured"] is True


def test_append_signed_decision_emits_artifact_ref_when_enabled(monkeypatch, tmp_path):
    """Structured artifact_ref is emitted only when explicitly enabled."""
    log_path = tmp_path / "trustlog.jsonl"
    private_key = tmp_path / "keys" / "priv.key"
    public_key = tmp_path / "keys" / "pub.key"

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", private_key)
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", public_key)

    payload = {
        "request_id": "r-artifact-ref",
        "sha256": "a" * 64,
        "sha256_prev": None,
    }
    entry = trustlog_signed.append_signed_decision(
        payload,
        enable_artifact_ref=True,
    )

    assert "artifact_ref" in entry
    assert entry["artifact_ref"]["artifact_storage_backend"] == "trustlog_full_ledger"


def test_append_signed_decision_skips_artifact_ref_by_default(monkeypatch, tmp_path):
    """Default append path remains backward-compatible for direct callers."""
    log_path = tmp_path / "trustlog.jsonl"
    private_key = tmp_path / "keys" / "priv.key"
    public_key = tmp_path / "keys" / "pub.key"

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", private_key)
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", public_key)

    entry = trustlog_signed.append_signed_decision({"request_id": "r-default"})

    assert "artifact_ref" not in entry


def test_file_signer_metadata_population(monkeypatch, tmp_path):
    """File-backed signer emits normalized signer metadata by default."""
    log_path = tmp_path / "trustlog.jsonl"
    private_key = tmp_path / "keys" / "priv.key"
    public_key = tmp_path / "keys" / "pub.key"

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", private_key)
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", public_key)

    entry = trustlog_signed.append_signed_decision({"request_id": "r-file-meta"})
    meta = entry["signer_metadata"]

    assert meta["metadata_version"] == "v2"
    assert meta["signer_type"] == "file"
    assert meta["signer_key_id"] == entry["signer_key_id"]
    assert meta["signer_key_version"] == "unversioned"
    assert meta["signature_algorithm"] == "ed25519"
    assert isinstance(meta["public_key_fingerprint"], str)
    assert meta["signed_at"] == entry["timestamp"]
    assert meta["verification_policy_version"] == "trustlog_witness_v2"
    assert meta["fingerprint_missing"] is False


def test_aws_kms_signer_metadata_population(monkeypatch, tmp_path):
    """AWS KMS signer emits normalized metadata with explicit key-version semantics."""

    class FakeKmsClient:
        def __init__(self):
            self.private_key = Ed25519PrivateKey.generate()
            self.key_id = "arn:aws:kms:us-east-1:111122223333:key/meta"

        def sign(self, *, KeyId, Message, MessageType, SigningAlgorithm):
            assert KeyId == self.key_id
            assert MessageType == "RAW"
            assert SigningAlgorithm == "EDDSA"
            return {"Signature": self.private_key.sign(Message)}

        def get_public_key(self, *, KeyId):
            assert KeyId == self.key_id
            public_der = self.private_key.public_key().public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            return {"PublicKey": public_der}

    class FakeBoto3:
        def __init__(self, client):
            self._client = client

        def client(self, service_name):
            assert service_name == "kms"
            return self._client

    log_path = tmp_path / "trustlog.jsonl"
    fake_kms = FakeKmsClient()
    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setenv("VERITAS_TRUSTLOG_SIGNER_BACKEND", "aws_kms")
    monkeypatch.setenv("VERITAS_TRUSTLOG_KMS_KEY_ID", fake_kms.key_id)
    monkeypatch.setattr(
        "veritas_os.security.signing.importlib.import_module",
        lambda module_name: FakeBoto3(fake_kms),
    )

    entry = trustlog_signed.append_signed_decision({"request_id": "r-kms-meta"})
    meta = entry["signer_metadata"]
    assert meta["signer_type"] == "aws_kms"
    assert meta["signer_key_id"] == fake_kms.key_id
    assert meta["signer_key_version"] == "unknown"
    assert meta["signature_algorithm"] == "eddsa_ed25519"
    assert isinstance(meta["public_key_fingerprint"], str)
    assert meta["key_version_normalized"] is True


def test_legacy_entry_verification_without_signer_metadata(monkeypatch, tmp_path):
    """Legacy entries without signer_metadata remain verifiable."""
    log_path = tmp_path / "trustlog.jsonl"
    private_key = tmp_path / "keys" / "priv.key"
    public_key = tmp_path / "keys" / "pub.key"

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", log_path)
    monkeypatch.setattr(trustlog_signed, "PRIVATE_KEY_PATH", private_key)
    monkeypatch.setattr(trustlog_signed, "PUBLIC_KEY_PATH", public_key)

    entry = trustlog_signed.append_signed_decision({"request_id": "r-legacy"})
    del entry["signer_metadata"]
    log_path.write_text(json.dumps(entry, ensure_ascii=False) + "\n", encoding="utf-8")

    verify_result = trustlog_signed.verify_trustlog_chain(path=log_path)
    assert verify_result["ok"] is True


def test_rotated_key_verification_for_aws_kms_entries(monkeypatch, tmp_path):
    """Witness verification succeeds after KMS key rotation using per-entry metadata."""

    class RotatingFakeKmsClient:
        def __init__(self):
            self.private_by_key = {
                "arn:aws:kms:us-east-1:111122223333:key/old": Ed25519PrivateKey.generate(),
                "arn:aws:kms:us-east-1:111122223333:key/new": Ed25519PrivateKey.generate(),
            }

        def sign(self, *, KeyId, Message, MessageType, SigningAlgorithm):
            assert MessageType == "RAW"
            assert SigningAlgorithm == "EDDSA"
            private_key = self.private_by_key[KeyId]
            return {"Signature": private_key.sign(Message)}

        def get_public_key(self, *, KeyId):
            private_key = self.private_by_key[KeyId]
            public_der = private_key.public_key().public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            return {"PublicKey": public_der}

    class FakeBoto3:
        def __init__(self, client):
            self._client = client

        def client(self, service_name):
            assert service_name == "kms"
            return self._client

    fake_kms = RotatingFakeKmsClient()
    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", tmp_path / "trustlog.jsonl")
    monkeypatch.setenv("VERITAS_TRUSTLOG_SIGNER_BACKEND", "aws_kms")
    monkeypatch.setattr(
        "veritas_os.security.signing.importlib.import_module",
        lambda module_name: FakeBoto3(fake_kms),
    )

    monkeypatch.setenv("VERITAS_TRUSTLOG_KMS_KEY_ID", "arn:aws:kms:us-east-1:111122223333:key/old")
    trustlog_signed.append_signed_decision({"request_id": "r-old-key"})

    monkeypatch.setenv("VERITAS_TRUSTLOG_KMS_KEY_ID", "arn:aws:kms:us-east-1:111122223333:key/new")
    trustlog_signed.append_signed_decision({"request_id": "r-new-key"})

    verify_result = trustlog_signed.verify_trustlog_chain(path=tmp_path / "trustlog.jsonl")
    assert verify_result["ok"] is True
    assert verify_result["entries_checked"] == 2


def test_missing_fingerprint_fallback_behavior(monkeypatch, tmp_path):
    """Missing public-key fingerprint is explicitly represented in signer metadata."""

    class FakeSigner:
        signer_type = "file"

        def sign_payload_hash(self, payload_hash: str) -> str:
            return "ZmFrZV9zaWduYXR1cmU="

        def verify_payload_signature(self, payload_hash: str, signature_b64: str) -> bool:
            return True

        def signer_key_id(self) -> str:
            return "fallback-key-id"

        def signer_key_version(self) -> str:
            return "unversioned"

        def signature_algorithm(self) -> str:
            return "ed25519"

        def public_key_fingerprint(self):
            return None

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", tmp_path / "trustlog.jsonl")
    monkeypatch.setattr(trustlog_signed, "_resolve_signer", lambda ensure_local_keys=False: FakeSigner())

    entry = trustlog_signed.append_signed_decision({"request_id": "r-no-fp"})
    meta = entry["signer_metadata"]
    assert meta["public_key_fingerprint"] is None
    assert meta["fingerprint_missing"] is True


def test_legacy_signer_object_without_extended_metadata_methods(monkeypatch, tmp_path):
    """Backward compatibility: legacy signer doubles without new methods still work."""

    class LegacySigner:
        signer_type = "file"

        def sign_payload_hash(self, payload_hash: str) -> str:
            return "ZmFrZV9zaWduYXR1cmU="

        def verify_payload_signature(self, payload_hash: str, signature_b64: str) -> bool:
            return True

        def signer_key_id(self) -> str:
            return "legacy-key-id"

    monkeypatch.setattr(trustlog_signed, "SIGNED_TRUSTLOG_JSONL", tmp_path / "trustlog.jsonl")
    monkeypatch.setattr(trustlog_signed, "_resolve_signer", lambda ensure_local_keys=False: LegacySigner())

    entry = trustlog_signed.append_signed_decision({"request_id": "r-legacy-signer"})
    signer_metadata = entry["signer_metadata"]
    assert signer_metadata["signer_key_version"] == "unknown"
    assert signer_metadata["signature_algorithm"] == "unknown"
    assert signer_metadata["public_key_fingerprint"] is None
