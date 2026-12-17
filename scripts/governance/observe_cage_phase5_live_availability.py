"""Read-only point-in-time metadata observation; never an offline fallback."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from scripts.governance import verify_cage_baseline_transition as tr

AVAILABLE = "METADATA_AVAILABLE_NOT_BYTES_VERIFIED"


def expected_records():
    transition, candidate, old, observation = tr.load_transition()
    records = {}
    for phase, record in {"legacy_5A": old["phases"]["5A"], **candidate["phases"]}.items():
        head = record["workflow_head_sha"] if phase == "5A" else record["pr_head_sha"]
        run = {"id": record["workflow_run_id"], "head_sha": head,
               "repository_id": 1097218297, "head_repository_id": 1097218297}
        records[phase] = {"id": record["artifact_id"], "name": record["artifact_name"],
                          "digest": record["artifact_digest"], "workflow_run": run}
        if phase == "5A":
            records[phase]["size_in_bytes"] = record["archive_size_bytes"]
        elif phase != "legacy_5A":
            records[phase]["size_in_bytes"] = observation["records"][phase]["size_in_bytes"]
    for role, record in transition["artifacts"].items():
        records[role] = {"id": record["artifact_id"], "name": record["name"],
                         "digest": record["digest"], "size_in_bytes": record["size_in_bytes"],
                         "workflow_run": record["workflow_run"]}
    return records


def classify(http_status, actual, expected):
    if http_status == 404:
        return "HTTP_404_UNAVAILABLE"
    if http_status == 410:
        return "HTTP_410_GONE"
    if http_status is None:
        return "TRANSPORT_ERROR"
    if http_status != 200:
        return "HTTP_ERROR"
    if not isinstance(actual, dict):
        return "INVALID_METADATA"
    if any(actual.get(k) != v for k, v in expected.items() if k != "workflow_run"):
        return "METADATA_MISMATCH"
    run = actual.get("workflow_run")
    if not isinstance(run, dict) or any(run.get(k) != v for k, v in expected["workflow_run"].items()):
        return "METADATA_MISMATCH"
    if actual.get("expired") is True:
        return "EXPIRED_METADATA"
    if actual.get("expired") is not False:
        return "INVALID_METADATA"
    return AVAILABLE


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def get_metadata(repo, aid, token):
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/actions/artifacts/{aid}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "veritas-cage-custody-audit"},
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as response:
            data = response.read(65537)
            try:
                actual = json.loads(data) if len(data) <= 65536 else None
            except (ValueError, UnicodeError):
                actual = None
            return response.status, actual
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, OSError):
        return None, None


def observe(records, fetch):
    results = {}
    for role, expected in records.items():
        status, actual = fetch(expected["id"])
        result = {"artifact_id": expected["id"], "http_status": status,
                  "status": classify(status, actual, expected)}
        if result["status"] in (AVAILABLE, "EXPIRED_METADATA"):
            result["expires_at"] = actual.get("expires_at")
        results[role] = result
    return {
        "format_version": "veritas-cage-live-availability-observation/v1",
        "scope": "LIVE_METADATA_ONLY_NOT_ARCHIVE_VERIFICATION",
        "candidate_metadata_available": all(x["status"] == AVAILABLE
                                             for k, x in results.items() if k != "legacy_5A"),
        "legacy_live_gate_satisfied": False,
        "private_custody_verified": False,
        "phase5e_review_ready": False,
        "execution_authority": False,
        "activation_status": tr.BLOCKED,
        "artifacts": results,
    }


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    if repo != tr.rb.REPOSITORY:
        raise SystemExit("unexpected repository")
    token = os.environ["GH_TOKEN"]
    result = observe(expected_records(), lambda aid: get_metadata(repo, aid, token))
    result["github_run_id"] = os.environ["GITHUB_RUN_ID"]
    result["github_sha"] = os.environ["GITHUB_SHA"]
    result["github_run_attempt"] = os.environ["GITHUB_RUN_ATTEMPT"]
    path = Path("live-availability-reports/observation.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write("\n")
    print("Candidate/supporting metadata available:", result["candidate_metadata_available"])
    return 0 if result["candidate_metadata_available"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
