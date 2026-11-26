"""
Self-test for record_rdt_step.py (Option 1 — RDT/UE/log recorder, not a gate).

Asserts that:
  * an RDT/log step is recorded on the 'rdt_log' channel with
    security.status == 'NOT_APPLICABLE' (recorded, never gated),
  * the history record is STRUCTURALLY identical to a moshell record
    (same top-level keys: sequence/timestamp/milestone/coder/security/integrity/execution),
  * metrics aggregate uniformly with moshell commands,
  * the shared moshell Command Security Validator is NOT invoked by this path
    (Option 1 introduces no new authorization path),
  * an unrecognized script is still recorded (soft advisory, never blocks).

Run:  python3 _rdt_recorder_check.py     (exit 0 = all pass, 1 = a failure)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REC = HERE / "record_rdt_step.py"

FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def _seed(d: Path) -> None:
    (d / "results").mkdir(parents=True, exist_ok=True)
    (d / "mission.env").write_text('WORKFLOW_ID="T"\n')
    (d / "results" / "metrics.json").write_text(json.dumps({
        "command_loop": {"total_commands": 0, "successful_commands": 0,
                         "execution_success_rate": None,
                         "attempts": [{"attempt": 1, "commands": [], "total_commands": 0,
                                       "successful_commands": 0, "attempt_success_rate": None}]}
    }))


def _rec(d: Path, seq: int, intent: str, command: str, exit_code: int = 0) -> subprocess.CompletedProcess:
    env = dict(os.environ, MISSION_DIR=str(d))
    out = d / f"out{seq}.txt"
    out.write_text("stdout sample")
    return subprocess.run(
        ["python3", str(REC), "1", str(seq), "M4_Logging_UE_Traffic", intent,
         "--command", command, "--observation", "obs", "--exec-out", str(out), "--exit", str(exit_code)],
        capture_output=True, text=True, env=env,
    )


def _history(d: Path) -> list[dict]:
    p = d / "results" / "command_history_attempt_1.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        _seed(d)

        r = _rec(d, 1, "setup", "start_log.py $NODE_IP CRGNB $MISSION_DIR")
        _expect(r.returncode == 0, "recorder exits 0 for a known skill step")
        _rec(d, 2, "observe", "run_on_rdt.py $RDT_HOST $RDT_USER $RDT_PASSWORD results/scriptB_traffic.ps1")
        _rec(d, 3, "teardown", "stop_log.py $NODE_IP")

        hist = _history(d)
        _expect(len(hist) == 3, "three steps recorded")
        rec0 = hist[0]
        _expect(rec0.get("channel") == "rdt_log", "channel == rdt_log")
        _expect(rec0["security"]["status"] == "NOT_APPLICABLE",
                "security.status == NOT_APPLICABLE (recorded, not gated)")
        _expect(rec0["coder"]["affected_mos"] == [], "affected_mos is empty for an rdt_log step")

        # Structural parity with a moshell record (same top-level keys).
        expected_keys = {"sequence", "timestamp", "milestone", "coder", "security", "integrity", "execution"}
        _expect(expected_keys.issubset(set(rec0.keys())),
                "history record has the same top-level keys as a moshell record")

        # Metrics aggregated uniformly.
        m = json.loads((d / "results" / "metrics.json").read_text())
        cl = m["command_loop"]
        _expect(cl["total_commands"] == 3 and cl["successful_commands"] == 3,
                "metrics aggregate the 3 rdt_log steps (3/3)")

        # A failing step is counted as not-successful.
        _rec(d, 4, "observe", "run_on_rdt.py $RDT_HOST $RDT_USER $RDT_PASSWORD s.ps1", exit_code=1)
        m = json.loads((d / "results" / "metrics.json").read_text())
        _expect(m["command_loop"]["total_commands"] == 4 and m["command_loop"]["successful_commands"] == 3,
                "a failed step (exit=1) is recorded but not counted successful")

        # Unrecognized script: still recorded (soft advisory, no block).
        r2 = _rec(d, 5, "setup", "my_custom_helper.py --do-thing")
        _expect(r2.returncode == 0 and "advisory" in (r2.stderr or ""),
                "unrecognized script recorded with a soft advisory (never blocks)")

        # Option 1 invariant: the recorder must NOT invoke the moshell security
        # validator (no new auth path). Check for an actual import/exec, not mere
        # textual mention (the docstring explains it deliberately does NOT touch it).
        src_lines = [ln for ln in REC.read_text().splitlines()
                     if not ln.lstrip().startswith("#")]
        imports_validator = any(("import" in ln and "validate_command_security" in ln)
                                for ln in src_lines)
        execs_subprocess = any(("subprocess" in ln or "importlib" in ln or "compute_checks(" in ln)
                               for ln in src_lines)
        _expect(not imports_validator and not execs_subprocess,
                "recorder does NOT import/exec the moshell security validator (no new auth path)")

    print()
    if FAILURES:
        print(f"=== {len(FAILURES)} rdt-recorder case(s) FAILED ===")
        return 1
    print("=== all rdt-recorder cases passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
