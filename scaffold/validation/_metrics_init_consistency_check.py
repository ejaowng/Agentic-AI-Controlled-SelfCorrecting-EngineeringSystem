#!/usr/bin/env python3
"""
W3 regression: feature-independent command-loop metrics INITIALIZATION +
count-CONSISTENCY. No live network, no mission mutation.

Exercises the REAL code paths:
  * subloop_driver._metrics  (moshell channel)
  * record_rdt_step._metrics (rdt_log channel)
  * validate_metrics.consistency_findings (passive validator)

Cases (all required by the Stage-2 request):
  1  Missing current attempt -> auto-initialized, no StopIteration (both channels).
  2  Existing current attempt -> preserved, no duplication.
  3  Repeated metrics update -> no duplicate attempt and no duplicate command entry.
  4  Rejected command (exit_code=null) -> recorded success=false.
  5  Empty commands[] with non-zero totals -> consistency finding emitted.
  6  Valid metrics -> no NEW finding from the empty-commands rule.
  7  Passive validator still exits 0 (observes, never blocks).

Run: python3 _metrics_init_consistency_check.py   (exit 0 all pass, 1 a failure)
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

FAILS = 0


def _ok(name, cond, detail=""):
    global FAILS
    print(("[PASS] " if cond else "[FAIL] ") + name + ("" if cond else f" :: {detail}"))
    if not cond:
        FAILS += 1


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _seed_metrics(mission: Path, attempts):
    """Write a minimal metrics.json with the given command_loop.attempts list."""
    (mission / "results").mkdir(parents=True, exist_ok=True)
    m = {"workflow": {"workflow_id": "T"},
         "command_loop": {"total_commands": 0, "successful_commands": 0,
                          "execution_success_rate": None, "attempts": attempts}}
    (mission / "results" / "metrics.json").write_text(json.dumps(m), encoding="utf-8")


def _read_metrics(mission: Path) -> dict:
    return json.loads((mission / "results" / "metrics.json").read_text())


def _contract(intent="observe"):
    return {"command": "lt all", "execution_intent": intent,
            "target_milestone": "M1", "expected_observation": "x",
            "affected_mos": [], "reason": "r"}


def main() -> int:
    # --- load the REAL modules under test, with MISSION_DIR pointed at a temp dir ---
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # subloop_driver resolves MISSION/R at import time from $MISSION_DIR.
        mission_sd = tmp / "sd_mission"
        (mission_sd).mkdir(parents=True, exist_ok=True)
        (mission_sd / "mission.env").write_text("X=1\n", encoding="utf-8")
        os.environ["MISSION_DIR"] = str(mission_sd)
        sd = _load_module("subloop_driver_uut", str(HERE / "subloop_driver.py"))

        rr = _load_module("record_rdt_step_uut", str(HERE / "record_rdt_step.py"))
        vm = _load_module("validate_metrics_uut", str(HERE / "validate_metrics.py"))

        # ---------------------------------------------------------------- #
        # Case 1: MISSING current attempt -> auto-init, no StopIteration (subloop)
        # ---------------------------------------------------------------- #
        _seed_metrics(mission_sd, attempts=[])  # no attempt 1
        raised = False
        try:
            sd._metrics(1, 1, _contract(), executed=True, exit_code=0)
        except StopIteration:
            raised = True
        m = _read_metrics(mission_sd)
        att1 = [a for a in m["command_loop"]["attempts"] if a["attempt"] == 1]
        _ok("1 subloop: missing attempt auto-initialized, no StopIteration",
            not raised and len(att1) == 1 and att1[0]["total_commands"] == 1
            and att1[0]["commands"][0]["command_index"] == 1, json.dumps(m["command_loop"]))

        # Case 1b: MISSING current attempt -> auto-init (rdt_log channel)
        mission_rr = tmp / "rr_mission"
        _seed_metrics(mission_rr, attempts=[])
        results_dir = str(mission_rr / "results")
        raised = False
        try:
            rr._metrics(results_dir, 1, 5, "collect_evidence", executed=True, exit_code=0)
        except StopIteration:
            raised = True
        m = _read_metrics(mission_rr)
        att1 = [a for a in m["command_loop"]["attempts"] if a["attempt"] == 1]
        _ok("1b rdt_log: missing attempt auto-initialized, no StopIteration",
            not raised and len(att1) == 1 and att1[0]["total_commands"] == 1, json.dumps(m["command_loop"]))

        # ---------------------------------------------------------------- #
        # Case 2: EXISTING current attempt preserved without duplication
        # ---------------------------------------------------------------- #
        _seed_metrics(mission_sd, attempts=[{
            "attempt": 1,
            "commands": [{"command_index": 1, "command_intent": "observe",
                          "exit_code": 0, "success": True, "timestamp": "t"}],
            "total_commands": 1, "successful_commands": 1, "attempt_success_rate": 1.0}])
        sd._metrics(1, 2, _contract("verify_state"), executed=True, exit_code=0)
        m = _read_metrics(mission_sd)
        atts = [a for a in m["command_loop"]["attempts"] if a["attempt"] == 1]
        idxs = sorted(c["command_index"] for c in atts[0]["commands"]) if atts else []
        _ok("2 existing attempt preserved, seq 1 kept + seq 2 added, single attempt",
            len(atts) == 1 and idxs == [1, 2], json.dumps(m["command_loop"]))

        # ---------------------------------------------------------------- #
        # Case 3: REPEATED update of the SAME sequence -> no dup attempt/command
        # ---------------------------------------------------------------- #
        sd._metrics(1, 2, _contract("verify_state"), executed=True, exit_code=0)  # repeat seq 2
        m = _read_metrics(mission_sd)
        atts = [a for a in m["command_loop"]["attempts"] if a["attempt"] == 1]
        seq2 = [c for c in atts[0]["commands"] if c["command_index"] == 2]
        _ok("3 repeated same-seq update: no duplicate attempt, no duplicate command",
            len(atts) == 1 and len(seq2) == 1 and atts[0]["total_commands"] == 2,
            json.dumps(m["command_loop"]))

        # ---------------------------------------------------------------- #
        # Case 4: REJECTED command exit_code=None -> success=false recorded
        # ---------------------------------------------------------------- #
        _seed_metrics(mission_sd, attempts=[])
        sd._metrics(1, 1, _contract(), executed=False, exit_code=None)
        m = _read_metrics(mission_sd)
        c = m["command_loop"]["attempts"][0]["commands"][0]
        _ok("4 rejected (exit_code=null) recorded success=false",
            c["exit_code"] is None and c["success"] is False
            and m["command_loop"]["attempts"][0]["successful_commands"] == 0, json.dumps(c))

        # ---------------------------------------------------------------- #
        # Case 5: EMPTY commands[] with non-zero totals -> consistency finding
        # ---------------------------------------------------------------- #
        data_bad = {"command_loop": {"total_commands": 7, "successful_commands": 7,
                    "execution_success_rate": 1.0,
                    "attempts": [{"attempt": 3, "commands": [],
                                  "total_commands": 7, "successful_commands": 7,
                                  "attempt_success_rate": 1.0}]}}
        findings = vm.consistency_findings(data_bad)
        _ok("5 empty commands[] with non-zero totals -> consistency finding",
            any("commands[] is empty but" in f for f in findings), str(findings))

        # ---------------------------------------------------------------- #
        # Case 6: VALID metrics -> NO empty-commands finding
        # ---------------------------------------------------------------- #
        data_ok = {"command_loop": {"total_commands": 1, "successful_commands": 1,
                   "execution_success_rate": 1.0,
                   "attempts": [{"attempt": 1,
                                 "commands": [{"command_index": 1, "command_intent": "observe",
                                               "exit_code": 0, "success": True, "timestamp": "t"}],
                                 "total_commands": 1, "successful_commands": 1,
                                 "attempt_success_rate": 1.0}]}}
        findings_ok = vm.consistency_findings(data_ok)
        _ok("6 valid metrics -> no empty-commands finding",
            not any("commands[] is empty but" in f for f in findings_ok), str(findings_ok))

        # Case 6b: a genuinely empty attempt (0 totals, no commands) -> NO finding
        data_empty0 = {"command_loop": {"total_commands": 0, "successful_commands": 0,
                       "execution_success_rate": None,
                       "attempts": [{"attempt": 1, "commands": [],
                                     "total_commands": 0, "successful_commands": 0,
                                     "attempt_success_rate": None}]}}
        findings_e0 = vm.consistency_findings(data_empty0)
        _ok("6b empty attempt with zero totals -> no empty-commands finding",
            not any("commands[] is empty but" in f for f in findings_e0), str(findings_e0))

        # ---------------------------------------------------------------- #
        # Case 7: passive validator still exits 0 on the inconsistent file
        # ---------------------------------------------------------------- #
        mv = tmp / "vmission"
        _seed_metrics(mv, attempts=data_bad["command_loop"]["attempts"])
        # mirror top-level totals so only the empty-commands rule is under test
        mm = _read_metrics(mv)
        mm["command_loop"]["total_commands"] = 7
        mm["command_loop"]["successful_commands"] = 7
        mm["command_loop"]["execution_success_rate"] = 1.0
        (mv / "results" / "metrics.json").write_text(json.dumps(mm), encoding="utf-8")
        import subprocess
        r = subprocess.run([sys.executable, str(HERE / "validate_metrics.py"),
                            "--validate", "--metrics", str(mv / "results" / "metrics.json")],
                           capture_output=True, text=True)
        _ok("7 passive validator still exits 0 on inconsistent metrics",
            r.returncode == 0 and "commands[] is empty but" in r.stdout,
            f"rc={r.returncode}\n{r.stdout}\n{r.stderr}")

    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED")
        return 1
    print("all W3 metrics init+consistency cases PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
