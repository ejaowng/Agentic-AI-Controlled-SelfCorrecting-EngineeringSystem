#!/usr/bin/env python3
"""
Self-test for F2 — workflow identity initialization in results/metrics.json.

Confirmed defect: run.sh seeds results/metrics.json by copying
validation/metrics.example.json, and the memory --sync-metrics step only
refreshes metrics.memory.*. Nothing then corrects the workflow block's identity,
so a finished run could carry the EXAMPLE identity (observed in a live IPCA_Test1
run: workflow_id="nr-preemptive-mobility-management-3-test1",
started_at="2026-09-25T22:30:00-05:00").

The fix (fsm.py::_stamp_metrics_identity, invoked by cmd_init and the
`fsm.py stamp-metrics` subcommand that run.sh calls after seeding metrics.json)
stamps the AUTHORITATIVE live identity while:
  * touching ONLY workflow.workflow_id and workflow.started_at,
  * correcting workflow_id to the live mission id every time,
  * setting started_at to the real init time ONLY when missing/null or still the
    example placeholder (so a genuine earlier start time is PRESERVED on
    resume/reinit),
  * never modifying metrics.memory.* or any other block.

Cases:
  1. Fresh init from the shipped example metrics -> workflow_id corrected,
     started_at replaced (was the example placeholder), memory block preserved.
  2. Resume (no init call) -> metrics identity UNCHANGED (only init/stamp touch it).
  3. Reinit of an existing mission with a GENUINE started_at -> started_at
     PRESERVED, workflow_id re-corrected even if it had drifted.
  4. Missing/empty metrics.json at init -> no crash, no file created by the stamp.
  5. Unrelated metrics fields (analyzer, command_loop, memory, semantic_eval) are
     byte-for-byte preserved across the stamp.

Run:  python3 _metrics_identity_check.py     (exit 0 = all pass, 1 = a failure)
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FSM = HERE.parent / "workflow" / "fsm.py"
EXAMPLE = HERE / "metrics.example.json"

EXAMPLE_WID = "nr-preemptive-mobility-management-3-test1"
EXAMPLE_STARTED = "2026-09-25T22:30:00-05:00"

FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def _run(mission: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["python3", str(FSM), "--mission-dir", str(mission), *args],
        capture_output=True, text=True,
    )


def _metrics(mission: Path) -> dict:
    return json.loads((mission / "results" / "metrics.json").read_text())


def _seed_example(mission: Path) -> None:
    (mission / "results").mkdir(parents=True, exist_ok=True)
    shutil.copy(EXAMPLE, mission / "results" / "metrics.json")


def _init(mission: Path, wid: str) -> subprocess.CompletedProcess:
    return _run(mission, "init", "--max-iterations", "3", "--workflow-id", wid)


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # ---- Case 1: fresh init from the shipped example ----
        m = tmp / "fresh"
        (m).mkdir(parents=True, exist_ok=True)
        _seed_example(m)
        before = _metrics(m)
        _expect(before["workflow"]["workflow_id"] == EXAMPLE_WID
                and before["workflow"]["started_at"] == EXAMPLE_STARTED,
                "1. precondition: seeded metrics carries the example identity")
        mem_before = json.dumps(before.get("memory"), sort_keys=True)
        _init(m, "Fresh_Test1")
        after = _metrics(m)
        _expect(after["workflow"]["workflow_id"] == "Fresh_Test1",
                "1. fresh init corrects workflow_id to the live mission id")
        _expect(after["workflow"]["started_at"] not in (EXAMPLE_STARTED, None, ""),
                "1. fresh init replaces the example started_at with a real timestamp")
        _expect(json.dumps(after.get("memory"), sort_keys=True) == mem_before,
                "1. fresh init preserves metrics.memory.* unchanged")

        # ---- Case 2: resume does NOT touch the metrics identity ----
        # Mutate started_at to a sentinel, run `resume`, confirm it is untouched.
        met = _metrics(m)
        met["workflow"]["started_at"] = "SENTINEL_RESUME"
        (m / "results" / "metrics.json").write_text(json.dumps(met, indent=2))
        _run(m, "resume")
        _expect(_metrics(m)["workflow"]["started_at"] == "SENTINEL_RESUME",
                "2. resume leaves the metrics identity unchanged")

        # ---- Case 3: reinit with a GENUINE started_at -> preserved; wid re-corrected ----
        m3 = tmp / "reinit"
        (m3).mkdir(parents=True, exist_ok=True)
        _seed_example(m3)
        _init(m3, "Reinit_Test1")  # first init: real started_at stamped
        met = _metrics(m3)
        genuine = "2026-11-09T08:00:00-06:00"
        met["workflow"]["started_at"] = genuine
        met["workflow"]["workflow_id"] = "DRIFTED_WRONG"
        (m3 / "results" / "metrics.json").write_text(json.dumps(met, indent=2))
        _init(m3, "Reinit_Test1")  # reinit of the SAME mission
        after = _metrics(m3)
        _expect(after["workflow"]["started_at"] == genuine,
                "3. reinit PRESERVES a genuine earlier started_at")
        _expect(after["workflow"]["workflow_id"] == "Reinit_Test1",
                "3. reinit re-corrects a drifted workflow_id to the live mission id")

        # ---- Case 4: missing metrics.json at init -> no crash, stamp is a no-op ----
        m4 = tmp / "nometrics"
        (m4 / "results").mkdir(parents=True, exist_ok=True)
        r = _init(m4, "NoMetrics_Test1")
        _expect(r.returncode == 0, "4. init with no metrics.json succeeds (stamp no-op, no crash)")
        _expect(not (m4 / "results" / "metrics.json").exists(),
                "4. stamp does not fabricate a metrics.json when absent")
        # explicit stamp-metrics subcommand is also a safe no-op here
        r = _run(m4, "stamp-metrics")
        _expect(r.returncode == 0, "4. stamp-metrics subcommand is a safe no-op when metrics absent")

        # ---- Case 5: unrelated blocks preserved byte-for-byte across the stamp ----
        m5 = tmp / "preserve"
        (m5).mkdir(parents=True, exist_ok=True)
        _seed_example(m5)
        # populate representative non-identity blocks with sentinels
        met = _metrics(m5)
        met["analyzer"]["suggested_verdict"] = "FAIL"
        met["command_loop"]["total_commands"] = 42
        met["memory"]["available"] = True
        met["semantic_eval"]["status"] = "UNAVAILABLE"
        snapshot = {k: json.dumps(met[k], sort_keys=True)
                    for k in ("analyzer", "command_loop", "memory", "semantic_eval")}
        (m5 / "results" / "metrics.json").write_text(json.dumps(met, indent=2))
        _init(m5, "Preserve_Test1")
        after = _metrics(m5)
        for k, v in snapshot.items():
            _expect(json.dumps(after.get(k), sort_keys=True) == v,
                    f"5. metrics['{k}'] preserved byte-for-byte across the identity stamp")
        _expect(after["workflow"]["workflow_id"] == "Preserve_Test1",
                "5. workflow_id still corrected alongside preserved blocks")

    print()
    if FAILURES:
        print(f"=== {len(FAILURES)} metrics-identity case(s) FAILED ===")
        return 1
    print("=== all metrics-identity cases passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
