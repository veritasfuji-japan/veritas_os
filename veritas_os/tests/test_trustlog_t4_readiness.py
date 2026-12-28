"""T4 readiness controls are separate from the frozen T3 817-case roster."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.validation import trustlog_t4_readiness_v1 as t4


def index():
    return {"format": "trustlog-t3d6-fixed-scenario-index/v1",
            "source_commit": t4.TESTED_COMMIT, "test_count": 817, "fixed_scenario_count": 12,
            "checkout_source_count": 63, "received_receipts": 82,
            "generated_unaccepted_receipts": 3, "synthetic_fixed_scenario_matrix_verified": True,
            "fixed_scenarios": {k: {"expected": v, "actual": v} for k, v in t4.FIXED.items()},
            "checkout_source_hashes": {f"file-{i}.py": "a" * 64 for i in range(63)},
            **dict.fromkeys(("execution_authority", "merge_authorized", "t4_execution_authorized",
                            "cross_host_rehearsal_executed", "independent_administration_verified",
                            "independent_runtime_attestation", "external_immutable_storage_verified"), False)}


def test_index_structure_only():
    assert len(t4.validate_index(index())) == 63


@pytest.mark.parametrize("mutation", ["wrong_source", "wrong_verdict", "missing_case",
                                      "authority", "source_traversal", "wrong_count"])
def test_index_negative(mutation):
    obj = index()
    if mutation == "wrong_source":
        obj["source_commit"] = t4.BASELINE_HEAD
    elif mutation == "wrong_verdict":
        obj["fixed_scenarios"]["active"]["actual"] = "REFUSE"
    elif mutation == "missing_case":
        del obj["fixed_scenarios"]["active"]
    elif mutation == "authority":
        obj["t4_execution_authorized"] = True
    elif mutation == "source_traversal":
        obj["checkout_source_hashes"]["../unsafe"] = obj["checkout_source_hashes"].pop("file-0.py")
    else:
        obj["test_count"] = 816
    with pytest.raises(t4.ReadinessError):
        t4.validate_index(obj)


def test_exact_archive_pin_before_zip_parse():
    with pytest.raises(t4.ReadinessError, match="archive_pin_mismatch"):
        t4.verify_archive(b"not a zip")


def test_duplicate_json_refused():
    with pytest.raises(t4.ReadinessError, match="duplicate_json_key"):
        t4.decode(b'{"a":1,"a":2}')


def test_symlink_refused(tmp_path):
    target = tmp_path / "original"
    target.write_bytes(b"test")
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(OSError):
        t4.read_regular(link, 8)


def test_hardlink_refused(tmp_path):
    target = tmp_path / "original"
    target.write_bytes(b"test")
    link = tmp_path / "link"
    link.hardlink_to(target)
    with pytest.raises(t4.ReadinessError, match="file_type_or_size"):
        t4.read_regular(link, 8)


def test_clean_refuses_candidate_head(tmp_path):
    with patch.object(t4, "git", side_effect=[str(tmp_path).encode() + b"\n",
                                             t4.BASELINE_HEAD.encode() + b"\n"]):
        with pytest.raises(t4.ReadinessError, match="checkout_mismatch"):
            t4.clean(tmp_path, t4.TESTED_COMMIT)


def test_report_cannot_authorize_even_when_prerequisites_present(tmp_path):
    archive = tmp_path / "archive"
    archive.write_bytes(b"fixture")
    with patch.object(t4, "verify_archive", return_value={"source": "a" * 64}), \
         patch.object(t4, "verify_checkout"), \
         patch.object(t4, "environment", return_value={"basic_prerequisites_present": True}):
        report = t4.report(archive, tmp_path, "mac")
    assert report["verdict"] == "LOCAL_PREFLIGHT_RECORDED_EXECUTION_NOT_PERFORMED"
    for name in ("execution_authority", "t4_execution_authorized", "merge_authorized",
                 "network_verified", "cross_host_rehearsal_executed", "host_identity_verified"):
        assert report[name] is False
