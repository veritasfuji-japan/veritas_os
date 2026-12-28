"""Read-only aggregate of the previously mandatory T3A--T3D5 gates.

This index binds the exact retained reports and checkout. It is not an
independent runtime attestation, a release gate override or an authority.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from xml.etree import ElementTree

PARENT = "763e3631fdf1f863361e3947f53f302bb146fa33"
PARENT_ARTIFACT = "0e6ab4830539104327ef32c6424ff34a6947e0b397ed19931b556de8cda9de88"
ROSTER = "c586919c6dbcb005c6d88d0b3a53cbf163603e8dd1e7984a83cc5a943d84f7b1"
SOURCE_PATHS = "9fb00d930f03eff608d1b3c96e35d4ba016fd6bcdcdf7b54d5551793d8f0e3f8"
GROUPS = {
    "t3a": ("active", "second_custody_status_revoked"),
    "t3b": ("active", "second_custody_status_revoked"),
    "t3c": ("active", "second_custody_status_revoked"),
    "t3d1": ("clock_provider_unavailable", "status_provider_unavailable"),
    "t3d2": ("replayed_status", "wrong_server_pin", "unlisted_client"),
    "t3d3": ("custody_history_rollback", "epoch_history_divergence"),
    "t3d4": ("transport_interruption", "slow_response"),
    "t3d5": ("fresh_session_after_recovery",),
}
FIXED = {
    "active": "ACCEPT", "second_status_revoked": "REFUSE",
    "status_provider_unavailable": "REFUSE", "clock_provider_unavailable": "REFUSE",
    "replayed_status": "REFUSE", "wrong_server_pin": "REFUSE", "unlisted_client": "REFUSE",
    "custody_history_rollback": "REFUSE", "epoch_history_divergence": "REFUSE",
    "transport_interruption": "REFUSE", "slow_response": "REFUSE",
    "fresh_session_after_recovery": "ACCEPT",
}
COUNTS = {"t3a": 14, "t3b": 14, "t3c": 14, "t3d1": 1, "t3d2": 6,
          "t3d3": 10, "t3d4": 10, "t3d5": 13}
FILES = {"cross-host-preflight-tests.xml", "pytest.log", "installed-packages.json",
         "dependency-manifest.sha256", "source.commit", "source.sha256"} | {
             group + "-synthetic-transcripts.json" for group in GROUPS}
INDEX = "t3d6-fixed-scenario-index.json"
EXTRA_SOURCE = ("scripts/validation/trustlog_t3d_evidence_index_v1.py",
                ".github/workflows/trustlog-cross-host-preflight.yml", "pyproject.toml")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(raw):
    return sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def unique(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def decode(raw):
    value = json.loads(raw, object_pairs_hook=unique)
    require(canonical(value) == raw, "noncanonical transcript")
    return value


def source_inventory(files):
    entries = {}
    for line in files["source.sha256"].decode("ascii").splitlines():
        sha, path = line.split(maxsplit=1)
        require(re.fullmatch(r"[0-9a-f]{64}", sha) and path not in entries, "source entry")
        require(not Path(path).is_absolute() and ".." not in Path(path).parts, "source path")
        entries[path] = sha
    require(len(entries) == 60 and digest(canonical(sorted(entries))) == SOURCE_PATHS,
            "fixed source inventory changed")
    return entries


def assemble(files, source):
    """Structural index only; caller must verify checkout and prior crypto gates."""
    require(set(files) == FILES, "report inventory changed")
    require(re.fullmatch(r"[0-9a-f]{40}", source) and
            files["source.commit"] == (source + "\n").encode("ascii"), "source commit mismatch")
    sources = source_inventory(files)
    cases = list(ElementTree.fromstring(files["cross-host-preflight-tests.xml"]).iter("testcase"))
    roster = sorted([c.get("classname"), c.get("name")] for c in cases)
    require(len(roster) == len({tuple(x) for x in roster}) == 817 and
            digest(canonical(roster)) == ROSTER, "fixed test roster changed")
    require(all(c.find(tag) is None for c in cases for tag in ("failure", "error", "skipped")),
            "nonpassing test")
    props = {}
    for case in cases:
        for p in case.findall("properties/property"):
            name = p.get("name")
            if name in {g + "_synthetic_transcript" for g in GROUPS}:
                row = decode(p.get("value").encode("ascii"))
                group = name.split("_", 1)[0]
                key = (group, row["scenario"])
                require(key not in props, "duplicate transcript property")
                props[key] = (row, [case.get("classname"), case.get("name")])
    require(set(props) == {(g, s) for g, names in GROUPS.items() for s in names},
            "transcript property inventory changed")
    matrix, summaries, requests, nonces, challenges = {}, {}, set(), set(), set()
    received_total = generated_total = failed_requests = process_exits = 0

    def request(raw):
        req = decode(raw.encode("ascii"))
        sha = digest(raw.encode("ascii"))
        require(sha not in requests and req["challenge"] not in challenges and req["nonce"] not in nonces,
                "duplicate request/challenge/nonce across reports")
        requests.add(sha)
        challenges.add(req["challenge"])
        nonces.add(req["nonce"])
        return sha

    def phase(row, process):
        nonlocal received_total, generated_total, failed_requests, process_exits
        require(row["execution_authority"] is row["independent_administration_verified"] is False,
                "row authority escalation")
        plan = decode(row["plan"].encode("ascii"))
        require(plan["source_commit"] == source and plan["scenarios"] == FIXED, "plan scope mismatch")
        require(digest(row["plan"].encode("ascii")) == row["plan_sha256"] and
                digest(row["manifest"].encode("ascii")) == row["manifest_sha256"], "plan or manifest hash")
        require(len(row["source_bindings"]) == (15 if process else 14) and
                all(sources.get(k) == v for k, v in row["source_bindings"].items()), "source binding mismatch")
        received = len(row["transcripts"])
        require(received == len(row["returned"]), "receipt count mismatch")
        if process:
            require(row["same_host_same_user_fixture"] is row["input_hashes_unchanged"] is True,
                    "process scope mismatch")
            require(set(row["processes"]) == {"clock", "status", "custody", "verifier"} and
                    all(p["exit_code"] == 0 for p in row["processes"].values()), "process exit mismatch")
            process_exits += 4
        else:
            require("processes" not in row, "reference profile counted as process proof")
        ids = [request(item["request"]) for item in row["transcripts"]]
        generated = int("generated_fault" in row)
        if generated:
            require(row["failed_response_accepted"] is False, "failed response counted as accepted")
            ids.append(request(row["generated_fault"]["request"]))
        for fault in row.get("transport_faults", []):
            request(fault["request"])
            failed_requests += 1
        received_total += received
        generated_total += generated
        return received, generated, ids

    for group, names in GROUPS.items():
        filename = group + "-synthetic-transcripts.json"
        raw = files[filename]
        report = decode(raw)
        require(report["format"] == "trustlog-" + group + "-synthetic-evidence/v1" and
                report["source_commit"] == source and set(report["scenarios"]) == set(names),
                "report scope mismatch")
        require(report["execution_authority"] is report["independent_administration_verified"] is
                report["cross_host_rehearsal_executed"] is False, "report authority escalation")
        require(report["receipt_signature_and_binding_rechecked"] is report["native_signature_rechecked"] is True,
                "prior crypto gate absent")
        group_received = group_generated = 0
        for scenario in names:
            row = report["scenarios"][scenario]
            original, test_id = props[(group, scenario)]
            require(row == original, "report differs from JUnit property")
            require(row["scenario"] == scenario, "scenario key mismatch")
            if group == "t3d5":
                require(row["execution_authority"] is row["independent_administration_verified"] is False and
                        row["same_host_same_user_fixture"] is True, "recovery scope mismatch")
                failed, fresh = row["failed"], row["fresh"]
                require(failed["scenario"] == "transport_interruption" and fresh["scenario"] == "active" and
                        failed["verdict"] == "REFUSE" and fresh["verdict"] == "ACCEPT", "recovery phase mismatch")
                a, b, ids = phase(failed, True)
                c, d, fresh_ids = phase(fresh, True)
                require((a, b, c, d) == (5, 1, 8, 0), "recovery evidence counts")
                received, generated, ids = a + c, b + d, ids + fresh_ids
                require(set(row["restart_refusals"]) == {"clock", "status"}, "restart roles")
                for restart in row["restart_refusals"].values():
                    require(restart["error"] == "provider_session_already_used" and
                            restart["exit_code"] == 0 and restart["listener_yielded"] is False and
                            restart["observations"] == 0, "restart result")
                    process_exits += 1
                verdict = fresh["verdict"]
                reason = "old_session_refused_fresh_session_accepted"
            else:
                received, generated, ids = phase(row, group not in ("t3a", "t3b"))
                verdict = row.get("verdict")
                reason = {
                    "active": "all_required_checks_passed",
                    "second_custody_status_revoked": "signed_revoked_status",
                    "clock_provider_unavailable": "ConnectionRefusedError",
                    "status_provider_unavailable": "ConnectionRefusedError",
                    "replayed_status": "epoch_status_binding_mismatch",
                    "wrong_server_pin": "custody_server_pin_mismatch",
                    "unlisted_client": "custody_client_not_allowed",
                    "custody_history_rollback": "current_pin_mismatch",
                    "epoch_history_divergence": "trust_epoch_current_pin_mismatch",
                    "transport_interruption": "provider_frame_incomplete",
                    "slow_response": "TimeoutError",
                }[scenario]
            group_received += received
            group_generated += generated
            if group not in ("t3a", "t3b"):
                fixed = "second_status_revoked" if scenario == "second_custody_status_revoked" else scenario
                require(fixed not in matrix and verdict == FIXED[fixed], "fixed scenario verdict mismatch")
                matrix[fixed] = {"expected": FIXED[fixed], "actual": verdict,
                    "fixture_scenario": scenario, "report": filename, "row_sha256": digest(canonical(row)),
                    "test_id": test_id, "received_receipts": received,
                    "generated_unaccepted_receipts": generated, "request_sha256": ids,
                    "diagnostic_class": reason}
        require(group_received == report["receipt_count"] == COUNTS[group] and
                group_generated == report.get("provider_generated_unaccepted_receipts", 0), "group receipt count")
        summaries[group] = {"report": filename, "sha256": digest(raw), "received": group_received,
                            "generated_unaccepted": group_generated}
    require(set(matrix) == set(FIXED), "fixed scenario coverage incomplete")
    require((received_total, generated_total, failed_requests, len(requests), process_exits) ==
            (82, 3, 2, 87, 54), "aggregate counts changed")
    require(sum(x["received_receipts"] for x in matrix.values()) == 54, "reference receipt double count")
    return {"format": "trustlog-t3d6-fixed-scenario-index/v1", "source_commit": source,
            "parent_candidate": PARENT, "parent_artifact_sha256": PARENT_ARTIFACT,
            "test_roster_sha256": ROSTER, "test_count": 817,
            "source_manifest_path_count": 60, "source_manifest_path_set_sha256": SOURCE_PATHS,
            "reports": {k: {"sha256": digest(v), "size": len(v)} for k, v in sorted(files.items())},
            "groups": summaries, "fixed_scenarios": matrix, "fixed_scenario_count": 12,
            "expected_accept": 2, "expected_refuse": 10,
            "received_receipts": received_total, "reference_received_receipts": 28,
            "four_process_received_receipts": 54, "generated_unaccepted_receipts": generated_total,
            "failed_unsigned_requests": failed_requests, "unique_request_challenge_nonce_count": len(requests),
            "child_exit_records": process_exits, "synthetic_fixed_scenario_matrix_verified": True,
            "cross_host_rehearsal_executed": False, "independent_administration_verified": False,
            "independent_runtime_attestation": False, "external_immutable_storage_verified": False,
            "execution_authority": False, "merge_authorized": False, "t4_execution_authorized": False}


def negative_controls(files, source):
    """Exercise actual index checks on copies, never alter original reports."""
    mutations = {}
    mutations["missing_report"] = {k: v for k, v in files.items() if k != "t3d5-synthetic-transcripts.json"}
    def changed(name, change):
        data = decode(files[name])
        change(data)
        return dict(files, **{name: canonical(data)})
    mutations["wrong_verdict"] = changed("t3c-synthetic-transcripts.json",
        lambda v: v["scenarios"]["active"].update(verdict="REFUSE"))
    mutations["authority_escalation"] = changed("t3d5-synthetic-transcripts.json",
        lambda v: v.update(execution_authority=True))
    mutations["receipt_conflation"] = changed("t3d4-synthetic-transcripts.json",
        lambda v: v.update(receipt_count=12))
    tree = ElementTree.fromstring(files["cross-host-preflight-tests.xml"])
    next(tree.iter("testcase")).set("name", "substituted-test")
    mutations["same_count_changed_test"] = dict(files, **{
        "cross-host-preflight-tests.xml": ElementTree.tostring(tree)})
    lines = files["source.sha256"].splitlines()
    lines[0] = lines[0].split(maxsplit=1)[0] + b"  substituted.py"
    mutations["same_count_changed_source_path"] = dict(files, **{
        "source.sha256": b"\n".join(lines) + b"\n"})
    result = {}
    for name, altered in mutations.items():
        try:
            assemble(altered, source)
        except ValueError as exc:
            result[name] = str(exc)
        else:
            raise ValueError("negative control accepted: " + name)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=Path, required=True)
    parser.add_argument("--source", required=True)
    args = parser.parse_args()
    repo = Path.cwd()
    files = {p.name: p.read_bytes() for p in args.reports.iterdir() if p.is_file()}
    require(not (args.reports / INDEX).exists(), "index already exists")
    index = assemble(files, args.source)
    require(subprocess.check_output(["git", "rev-parse", "HEAD"]).decode().strip() == args.source,
            "checkout mismatch")
    sources = source_inventory(files)
    for name in EXTRA_SOURCE:
        require(name not in sources, "unexpected extra source overlap")
        sources[name] = digest((repo / name).read_bytes())
    for name, sha in sources.items():
        raw = (repo / name).read_bytes()
        git_raw = subprocess.check_output(["git", "show", args.source + ":" + name])
        require(raw == git_raw and digest(raw) == sha, "Git source mismatch: " + name)
    require(files["dependency-manifest.sha256"] ==
            (sources["pyproject.toml"] + "  pyproject.toml\n").encode("ascii"), "dependency manifest mismatch")
    index["checkout_source_hashes"] = sources
    index["checkout_source_count"] = len(sources)
    index["index_negative_controls"] = negative_controls(files, args.source)
    with (args.reports / INDEX).open("xb") as out:
        out.write(canonical(index))
    print("T3D6 fixed matrix: 12/12; roster 817/817; Git sources 63/63; index negatives 6/6")


if __name__ == "__main__":
    main()
