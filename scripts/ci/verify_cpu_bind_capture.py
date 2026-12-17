"""Exercise the same synthetic live-decision capture in the CPU test image.

Emit only bounded diagnostics, never the captured decision, environment,
exception message, subprocess output, or ephemeral credentials.
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in {"without-human", "with-human"}:
        return 2
    mode = sys.argv[1]
    stage = "import"
    report = {"mode": mode, "result": "FAIL"}
    try:
        # The test environment is network-isolated and uses synthetic keys.
        # Keep raw application output out of CI logs and uploaded reports.
        with open(os.devnull, "w", encoding="utf-8") as sink:
            with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                from veritas_os.tests.helpers.live_decision_capture import capture

                stage = "capture"
                with tempfile.TemporaryDirectory(prefix="cpu-bind-capture-") as directory:
                    output = Path(directory) / "capture.json"
                    capture(output, required_human_approval=mode == "with-human")
                    stage = "validate"
                    captured = json.loads(output.read_text(encoding="utf-8"))
                    assert captured["pipeline_ok"] is True
                    assert captured["canonical_decision_artifact"]
                    assert captured["candidate"]
                    calls = captured["infrastructure_calls"]
                    assert calls and all(value > 0 for value in calls.values())
        report.update(result="PASS", pipeline_ok=True, controlled_infrastructure_observed=True)
    except Exception as exc:
        report.update(
            stage=stage,
            error_type=type(exc).__name__,
            frames=[
                {"file": Path(frame.filename).name, "line": frame.lineno, "function": frame.name}
                for frame in traceback.extract_tb(exc.__traceback__)[-12:]
            ],
        )
        if isinstance(exc, ModuleNotFoundError):
            name = exc.name
            if isinstance(name, str) and all(part.isidentifier() for part in name.split(".")):
                report["missing_module"] = name
        # No exception text: HTTP errors and startup failures can contain secrets.
    print(json.dumps(report, sort_keys=True))
    return 0 if report["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
