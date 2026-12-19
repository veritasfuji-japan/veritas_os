"""Offline frozen-plan contract; no host/credential/network actions."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json

import pytest

from scripts.validation import trustlog_cross_host_preflight_v1 as preflight


def _sha(label):
    return sha256(label.encode()).hexdigest()


@pytest.fixture
def plan():
    pins = {name: _sha(name) for name in preflight._PINS}
    pins["epoch_sha256"] = pins["genesis_sha256"]
    inputs = {name: _sha(name) for name in preflight._INPUTS}
    inputs["verifier_epoch_retained"] = inputs["verifier_epoch_source"]
    for suffix in ("history", "epoch_source", "epoch_retained"):
        inputs["custody_" + suffix] = inputs["verifier_" + suffix]
    return {
        "format": preflight.FORMAT, "session_id": "local-rehearsal-01",
        "source_commit": "a" * 40, "deployment_id": "synthetic-d", "ledger_id": "synthetic-l",
        "synthetic_only": True, "topology": "private_tunnel_to_loopback",
        "roles": {
            role: {"host_label": "host-" + role, "admin_label": "same-operator"}
            for role in preflight._ROLES
        },
        "key_sha256": {role: _sha(role) for role in preflight._KEYS},
        "pins": pins, "sequence": 2, "epoch": 1, "input_sha256": inputs,
        "scenarios": dict(preflight.SCENARIOS), "capture": list(preflight._CAPTURE),
    }


def _validate(plan):
    raw = preflight.canonical_plan(plan)
    return preflight.validate_plan(raw, sha256(raw).hexdigest())


def test_plan_valid_is_not_execution_or_independence(plan):
    report = _validate(plan)
    assert report["verdict"] == "PLAN_VALID_EXECUTION_NOT_PERFORMED"
    assert report["plan_valid"] and report["planned_scenarios"] == 12
    for field in ("host_identity_verified", "input_files_verified",
                  "independent_administration_verified", "independent_clock_authenticated",
                  "live_revocation_verified", "cross_host_rehearsal_executed",
                  "execution_authority"):
        assert report[field] is False


def test_changed_bytes_refused_even_when_semantically_valid(plan):
    original = preflight.canonical_plan(plan)
    changed = preflight.canonical_plan(plan | {"session_id": "changed"})
    with pytest.raises(preflight.PlanError, match="plan_pin_mismatch"):
        preflight.validate_plan(changed, sha256(original).hexdigest())


@pytest.mark.parametrize("pin", ["", "0" * 64, "A" * 64, True])
def test_external_pin_required(plan, pin):
    with pytest.raises(preflight.PlanError, match="external_plan_pin_required"):
        preflight.validate_plan(preflight.canonical_plan(plan), pin)


@pytest.mark.parametrize("raw,reason", [
    (b'{"format":1,"format":2}', "duplicate_plan_field"),
    (b'{"x":NaN}', "invalid_plan_constant"),
    (b' { "x":1 }', "plan_not_canonical"),
    (b'{' , "plan_json_invalid"),
    (b"x" * (preflight.MAX_PLAN_BYTES + 1), "plan_size_invalid"),
])
def test_strict_bounded_json(raw, reason):
    with pytest.raises(preflight.PlanError, match=reason):
        preflight.validate_plan(raw, sha256(raw).hexdigest())


@pytest.mark.parametrize("scenario,reason", [
    ("extra_field", "plan_fields_invalid"),
    ("missing_field", "plan_fields_invalid"),
    ("production", "plan_scope_invalid"),
    ("public_listener", "plan_scope_invalid"),
    ("invalid_commit", "plan_scope_invalid"),
    ("bool_sequence", "plan_scope_invalid"),
    ("epoch_overflow", "plan_scope_invalid"),
    ("same_host", "distinct_host_labels_required"),
    ("missing_role", "plan_roles_invalid"),
    ("duplicate_key", "plan_key_roles_not_distinct"),
    ("missing_pin", "plan_pins_invalid"),
    ("same_tls_leaf", "plan_tls_leaf_roles_not_distinct"),
    ("same_tls_ca", "plan_tls_ca_roles_not_distinct"),
    ("genesis_mismatch", "plan_genesis_pin_mismatch"),
    ("missing_input", "plan_inputs_invalid"),
    ("rollback_copy", "plan_initial_copy_mismatch"),
    ("epoch_copy_mismatch", "plan_initial_epoch_copy_mismatch"),
    ("downgrade_expected", "plan_evidence_contract_invalid"),
    ("missing_scenario", "plan_evidence_contract_invalid"),
    ("missing_capture", "plan_evidence_contract_invalid"),
])
def test_plan_rejects_incomplete_or_downgraded_contract(plan, scenario, reason):
    changed = deepcopy(plan)
    if scenario == "extra_field":
        changed["private_key"] = "forbidden"
    elif scenario == "missing_field":
        del changed["ledger_id"]
    elif scenario == "production":
        changed["synthetic_only"] = False
    elif scenario == "public_listener":
        changed["topology"] = "public"
    elif scenario == "invalid_commit":
        changed["source_commit"] = "main"
    elif scenario == "bool_sequence":
        changed["sequence"] = True
    elif scenario == "epoch_overflow":
        changed["epoch"] = 129
    elif scenario == "same_host":
        changed["roles"]["custody"]["host_label"] = changed["roles"]["verifier"]["host_label"]
    elif scenario == "missing_role":
        del changed["roles"]["clock_provider"]
    elif scenario == "duplicate_key":
        changed["key_sha256"]["status"] = changed["key_sha256"]["clock"]
    elif scenario == "missing_pin":
        del changed["pins"]["server_leaf_sha256"]
    elif scenario == "same_tls_leaf":
        changed["pins"]["client_leaf_sha256"] = changed["pins"]["server_leaf_sha256"]
    elif scenario == "same_tls_ca":
        changed["pins"]["client_ca_sha256"] = changed["pins"]["server_ca_sha256"]
    elif scenario == "genesis_mismatch":
        changed["pins"]["epoch_sha256"] = _sha("different")
    elif scenario == "missing_input":
        del changed["input_sha256"]["snapshot"]
    elif scenario == "rollback_copy":
        changed["input_sha256"]["custody_history"] = _sha("old")
    elif scenario == "epoch_copy_mismatch":
        for role in ("verifier", "custody"):
            changed["input_sha256"][role + "_epoch_retained"] = _sha("different")
    elif scenario == "downgrade_expected":
        changed["scenarios"]["second_status_revoked"] = "ACCEPT"
    elif scenario == "missing_scenario":
        del changed["scenarios"]["transport_interruption"]
    elif scenario == "missing_capture":
        changed["capture"].remove("transport_and_cleanup")
    else:
        pytest.fail("unknown case")
    with pytest.raises(preflight.PlanError, match=reason):
        _validate(changed)


@pytest.mark.parametrize("valid", [True, False])
def test_cli_result_and_no_overwrite(plan, tmp_path, monkeypatch, capsys, valid):
    raw = preflight.canonical_plan(plan)
    path = tmp_path / "plan.json"
    path.write_bytes(raw)
    pin = sha256(raw).hexdigest() if valid else _sha("wrong")
    monkeypatch.setattr("sys.argv", ["preflight", "--plan", str(path), "--expected-sha256", pin])
    assert preflight.main() == (0 if valid else 2)
    report = json.loads(capsys.readouterr().out)
    assert report["plan_valid"] is valid
    assert report["execution_authority"] is False
    assert report["cross_host_rehearsal_executed"] is False
    assert path.read_bytes() == raw


@pytest.mark.parametrize("raw,reason", [
    (b"", "plan_size_invalid"),
    (b"\xff", "plan_json_invalid"),
    (b"[" * 2000 + b"]" * 2000, "plan_json_depth_exceeded"),
    (b'{"nested":{"key":1,"key":2}}', "duplicate_plan_field"),
])
def test_additional_malformed_plan_boundaries(raw, reason):
    with pytest.raises(preflight.PlanError, match=reason):
        preflight.validate_plan(raw, sha256(raw).hexdigest())


def test_zero_source_commit_refused(plan):
    plan["source_commit"] = "0" * 40
    with pytest.raises(preflight.PlanError, match="plan_scope_invalid"):
        _validate(plan)


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_cli_refuses_nonfile(tmp_path, monkeypatch, capsys, kind):
    path = tmp_path / "plan.json"
    if kind == "directory":
        path.mkdir()
    monkeypatch.setattr("sys.argv", [
        "preflight", "--plan", str(path), "--expected-sha256", _sha("pin")
    ])
    assert preflight.main() == 2
    report = json.loads(capsys.readouterr().out)
    assert report["plan_valid"] is False
    assert report["execution_authority"] is False
    assert report["cross_host_rehearsal_executed"] is False


@pytest.mark.parametrize("kind", ["array", "object", "mixed"])
@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_json_depth_boundary(kind, offset):
    depth = preflight.MAX_JSON_DEPTH + offset
    value = None
    for index in range(depth):
        if kind == "array" or (kind == "mixed" and index % 2 == 0):
            value = [value]
        else:
            value = {"a": value}
    raw = preflight.canonical_plan(value)
    if offset <= 0:
        preflight._check_json_depth(raw)
        reason = "plan_fields_invalid"
    else:
        reason = "plan_json_depth_exceeded"
    with pytest.raises(preflight.PlanError, match=reason):
        preflight.validate_plan(raw, sha256(raw).hexdigest())


@pytest.mark.parametrize("value", [
    "[" * 100,
    "}" * 100,
    '"' + "[" * 100,
    "\\" + "{" * 100,
    '\\"' + "[" * 100,
])
def test_json_depth_ignores_quoted_content(value):
    raw = preflight.canonical_plan({"value": value})
    preflight._check_json_depth(raw)
    with pytest.raises(preflight.PlanError, match="plan_fields_invalid"):
        preflight.validate_plan(raw, sha256(raw).hexdigest())


def test_cli_refuses_depth_overflow(tmp_path, monkeypatch, capsys):
    depth = preflight.MAX_JSON_DEPTH + 1
    raw = b"[" * depth + b"]" * depth
    path = tmp_path / "plan.json"
    path.write_bytes(raw)
    monkeypatch.setattr("sys.argv", [
        "preflight", "--plan", str(path),
        "--expected-sha256", sha256(raw).hexdigest(),
    ])
    assert preflight.main() == 2
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == "PLAN_REFUSED"
    assert report["execution_authority"] is False
    assert report["cross_host_rehearsal_executed"] is False
    assert path.read_bytes() == raw
