#!/usr/bin/env python3
"""Offline preflight for a frozen synthetic TrustLog cross-host rehearsal.

Validating a plan is not executing it, authenticating its author, checking
the host, proving independent administration, or granting any authority.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from typing import Any

FORMAT = "trustlog-cross-host-rehearsal-plan/v1"
MAX_PLAN_BYTES = 16384
MAX_JSON_DEPTH = 16
_SHA = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
_ROLES = ("verifier", "custody", "clock_provider", "status_provider")
_KEYS = ("root", "custody", "witness", "clock", "status")
_PINS = ("receipt_sha256", "transition_sha256", "genesis_sha256", "epoch_sha256",
         "clock_policy_sha256", "status_policy_sha256", "server_leaf_sha256",
         "server_ca_sha256", "client_leaf_sha256", "client_ca_sha256")
_INPUTS = ("snapshot", "witness", "verifier_history", "verifier_epoch_source",
           "verifier_epoch_retained", "custody_history", "custody_epoch_source",
           "custody_epoch_retained")
SCENARIOS = {
    "active": "ACCEPT",
    "second_status_revoked": "REFUSE",
    "status_provider_unavailable": "REFUSE",
    "clock_provider_unavailable": "REFUSE",
    "replayed_status": "REFUSE",
    "wrong_server_pin": "REFUSE",
    "unlisted_client": "REFUSE",
    "custody_history_rollback": "REFUSE",
    "epoch_history_divergence": "REFUSE",
    "transport_interruption": "REFUSE",
    "slow_response": "REFUSE",
    "fresh_session_after_recovery": "ACCEPT",
}
_CAPTURE = (
    "source_identity", "host_role_observations", "trust_provisioning",
    "signed_provider_artifacts", "challenge_and_elapsed_observations",
    "pre_post_input_hashes", "expected_actual_verdicts",
    "transport_and_cleanup", "independently_retained_evidence",
)


class PlanError(ValueError):
    """The preflight input is not the exact supported plan."""


def canonical_plan(value: Any) -> bytes:
    """Canonical ASCII representation; an external digest binds exact bytes."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise PlanError("duplicate_plan_field")
        result[key] = value
    return result


def _constant(_value: str) -> Any:
    raise PlanError("invalid_plan_constant")


def _shape(value: Any, keys: tuple[str, ...]) -> bool:
    return type(value) is dict and set(value) == set(keys)


def _digest(value: Any) -> bool:
    return type(value) is str and _SHA.fullmatch(value) is not None and value != "0" * 64


def _label(value: Any) -> bool:
    return type(value) is str and _LABEL.fullmatch(value) is not None


def _number(value: Any, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _check_json_depth(raw: bytes) -> None:
    """Bound structural nesting before parsing, independent of Python recursion."""
    depth = 0
    in_string = False
    escaped = False
    for byte in raw:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 92:  # backslash
                escaped = True
            elif byte == 34:  # quote
                in_string = False
        elif byte == 34:
            in_string = True
        elif byte in (91, 123):  # [ {
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise PlanError("plan_json_depth_exceeded")
        elif byte in (93, 125):  # ] }
            depth -= 1
            if depth < 0:
                raise PlanError("plan_json_invalid")


def validate_plan(raw: bytes, expected_sha256: str) -> dict[str, Any]:
    """Validate exact externally pinned bytes; return no runtime trust seal."""
    if not _digest(expected_sha256):
        raise PlanError("external_plan_pin_required")
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_PLAN_BYTES:
        raise PlanError("plan_size_invalid")
    if sha256(raw).hexdigest() != expected_sha256:
        raise PlanError("plan_pin_mismatch")
    _check_json_depth(raw)
    try:
        plan = json.loads(raw, object_pairs_hook=_unique, parse_constant=_constant)
        if canonical_plan(plan) != raw:
            raise PlanError("plan_not_canonical")
    except (UnicodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, PlanError):
            raise
        raise PlanError("plan_json_invalid") from None
    fields = ("format", "session_id", "source_commit", "deployment_id", "ledger_id",
              "synthetic_only", "topology", "roles", "key_sha256", "pins",
              "sequence", "epoch", "input_sha256", "scenarios", "capture")
    if not _shape(plan, fields) or plan["format"] != FORMAT:
        raise PlanError("plan_fields_invalid")
    if (
        not all(_label(plan[k]) for k in ("session_id", "deployment_id", "ledger_id"))
        or type(plan["source_commit"]) is not str
        or not _COMMIT.fullmatch(plan["source_commit"])
        or plan["source_commit"] == "0" * 40
        or plan["synthetic_only"] is not True
        or plan["topology"] != "private_tunnel_to_loopback"
        or not _number(plan["sequence"], 1, 4096)
        or not _number(plan["epoch"], 1, 128)
    ):
        raise PlanError("plan_scope_invalid")
    roles = plan["roles"]
    if not _shape(roles, _ROLES) or any(
        not _shape(role, ("host_label", "admin_label"))
        or not _label(role["host_label"]) or not _label(role["admin_label"])
        for role in roles.values()
    ):
        raise PlanError("plan_roles_invalid")
    if roles["verifier"]["host_label"] == roles["custody"]["host_label"]:
        raise PlanError("distinct_host_labels_required")
    keys = plan["key_sha256"]
    if not _shape(keys, _KEYS) or not all(_digest(v) for v in keys.values()):
        raise PlanError("plan_keys_invalid")
    if len(set(keys.values())) != len(_KEYS):
        raise PlanError("plan_key_roles_not_distinct")
    pins = plan["pins"]
    if not _shape(pins, _PINS) or not all(_digest(v) for v in pins.values()):
        raise PlanError("plan_pins_invalid")
    if pins["server_leaf_sha256"] == pins["client_leaf_sha256"]:
        raise PlanError("plan_tls_leaf_roles_not_distinct")
    if pins["server_ca_sha256"] == pins["client_ca_sha256"]:
        raise PlanError("plan_tls_ca_roles_not_distinct")
    if plan["epoch"] == 1 and pins["genesis_sha256"] != pins["epoch_sha256"]:
        raise PlanError("plan_genesis_pin_mismatch")
    inputs = plan["input_sha256"]
    if not _shape(inputs, _INPUTS) or not all(_digest(v) for v in inputs.values()):
        raise PlanError("plan_inputs_invalid")
    # Clean provisioning must retain the same bytes on each side; this is
    # digest agreement in the plan, not evidence that the files were read.
    for suffix in ("history", "epoch_source", "epoch_retained"):
        if inputs["verifier_" + suffix] != inputs["custody_" + suffix]:
            raise PlanError("plan_initial_copy_mismatch")
    if inputs["verifier_epoch_source"] != inputs["verifier_epoch_retained"]:
        raise PlanError("plan_initial_epoch_copy_mismatch")
    if plan["scenarios"] != SCENARIOS or plan["capture"] != list(_CAPTURE):
        raise PlanError("plan_evidence_contract_invalid")
    return {
        "format": FORMAT, "plan_sha256": expected_sha256,
        "source_commit": plan["source_commit"],
        "plan_valid": True, "planned_scenarios": len(SCENARIOS),
        "verdict": "PLAN_VALID_EXECUTION_NOT_PERFORMED",
        "host_identity_verified": False, "input_files_verified": False,
        "independent_administration_verified": False,
        "independent_clock_authenticated": False, "live_revocation_verified": False,
        "cross_host_rehearsal_executed": False, "execution_authority": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True)
    args = parser.parse_args()
    try:
        if not args.plan.is_file():
            raise PlanError("plan_file_invalid")
        with args.plan.open("rb") as stream:
            raw = stream.read(MAX_PLAN_BYTES + 1)
        report = validate_plan(raw, args.expected_sha256)
    except (OSError, PlanError):
        print(json.dumps({"plan_valid": False, "verdict": "PLAN_REFUSED",
                          "cross_host_rehearsal_executed": False,
                          "execution_authority": False}, sort_keys=True))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
