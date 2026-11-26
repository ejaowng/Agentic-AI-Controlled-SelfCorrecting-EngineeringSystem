#!/usr/bin/env python3
"""
_cmd_execution_integrity_check.py — offline regression suite for the Stage-2
command-execution INTEGRITY correction (Option B).

NO live network: the moshell executor is STUBBED (subloop_driver.MOSHELL_EXECUTOR)
so the exact command the driver would submit is captured and no SSH/moshell runs.
Feature-independent: generic synthetic MOs; no cell/parameter-specific logic.

Proves, by driving subloop_driver.main() end-to-end through a temp mission:
  1. APPROVED command: the command C1/C2 approved == the command the executor
     received == the command recorded (coder.command and execution.executed_command).
     The fixed read-only preamble (lt all / !sleep) precedes it and contains no
     state-changing verb; the single operational line is exactly the approved command.
  2. Untrusted feedback rejected: invoking the moshell driver with --exec-out/--exit
     is refused (exit 2) and records NOTHING — the old bypass is closed with no fallback.
  3. C2 rejection prevents execution: a denied command never calls the executor and
     is recorded as a REJECTED, executed=false row (C2 policy unchanged).
  4. Successful execution records correct evidence: stdout excerpt + exit 0 + success.
  5. SSH/executor failure (nonzero exit) is recorded as an executed row with that
     exit code and NOT counted successful.
  6. Retry/history/metrics preserved: a corrected retry takes the next sequence;
     both the rejected row and the retry survive (append-only); metrics dedup holds.
  7. RDT unaffected: record_rdt_step.py still records on rdt_log, NOT_APPLICABLE,
     without touching the moshell executor or security validator.

Run: python3 _cmd_execution_integrity_check.py   (exit 0 = all pass, 1 = a failure)
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DRV = HERE / "subloop_driver.py"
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
    (d / "results" / "allowed_mos.json").write_text(json.dumps({
        "mos": [{"mo_id": "NRCellDU=CELL_A", "role": "SCell",
                 "allowed_operations": ["READ", "MODIFY"]}],
        "parameters": [{"parameter": "cellBarred", "allowed_values": ["BARRED", "NOT_BARRED"]}],
    }))


def _load_driver(d: Path):
    """Fresh import of subloop_driver with MISSION_DIR pointed at the temp mission,
    so its module-global R resolves there and MOSHELL_EXECUTOR can be stubbed."""
    os.environ["MISSION_DIR"] = str(d)
    spec = importlib.util.spec_from_file_location(f"drv_{d.name}_{os.getpid()}_{id(d)}", DRV)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _history(d: Path) -> list[dict]:
    p = d / "results" / "command_history_attempt_1.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []


def _metrics(d: Path) -> dict:
    return json.loads((d / "results" / "command_history_attempt_1.jsonl").parent.joinpath("metrics.json").read_text())


def _write_contract(d: Path, name: str, obj: dict) -> str:
    p = d / name
    p.write_text(json.dumps(obj))
    return str(p)


def _run_main(drv, argv, executor=None):
    """Call drv.main() with a patched sys.argv and optional stubbed executor.
    Returns (exit_code|None, captured_commands). SystemExit is caught."""
    captured = []

    def _stub(node_ip, mos_body):
        captured.append((node_ip, mos_body))
        return ("OK stub output\nSet 0 MOs\n", 0)

    drv.MOSHELL_EXECUTOR = executor or _stub
    old_argv = sys.argv
    sys.argv = ["subloop_driver.py", *argv]
    rc = None
    try:
        drv.main()
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code in (None, "") else 1)
    finally:
        sys.argv = old_argv
    return rc, captured


# --------------------------------------------------------------------------- #
def test_approved_equals_executed_equals_recorded():
    print("\n--- 1: approved == executed == recorded (+ fixed read-only preamble) ---")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td); _seed(d); drv = _load_driver(d)
        cmd = "get NRCellDU=CELL_A cellBarred"
        c = _write_contract(d, "c1.json", {
            "command": cmd, "execution_intent": "verify_state", "target_milestone": "M1",
            "expected_observation": "NOT_BARRED", "affected_mos": ["NRCellDU=CELL_A"], "reason": "read"})
        rc, captured = _run_main(drv, ["1", "1", c, "M1"])
        _expect(rc in (None, 0), f"driver completed the gate+execute+record cycle (rc={rc})")
        _expect(len(captured) == 1, "executor was called exactly once")
        node_ip, mos_body = captured[0]
        lines = [l for l in mos_body.splitlines() if l.strip()]
        _expect(lines[0] == "lt all", "fixed preamble leads with read-only 'lt all'")
        _expect(lines[-1] == cmd, "the ONLY operational line submitted == the approved command")
        # preamble carries no state-changing verb
        state_verbs = ("set", "cr", "delete", "del", "action", "acc", "bl", "deb", "createmo", "deletemo")
        preamble = lines[:-1]
        _expect(all(not any(p.lower().startswith(v + " ") or p.lower() == v for v in state_verbs) for p in preamble),
                "preamble contains no state-changing moshell verb")
        hist = _history(d)
        ex = [r for r in hist if r["execution"]["executed"] is True]
        _expect(len(ex) == 1, "exactly one executed row recorded")
        row = ex[0]
        _expect(row["coder"]["command"] == cmd, "recorded coder.command == approved command")
        _expect(row["execution"]["executed_command"] == cmd,
                "recorded execution.executed_command == approved command (submitted by the driver)")
        _expect(row["coder"]["command"] == row["execution"]["executed_command"] == lines[-1],
                "approved == executed == recorded (all three identical)")


def test_untrusted_feedback_rejected():
    print("\n--- 2: untrusted --exec-out/--exit feedback is rejected, nothing recorded ---")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td); _seed(d); drv = _load_driver(d)
        out = d / "fake.out"; out.write_text("stdout from some OTHER command: set NRCellDU=CELL_A cellBarred BARRED\n")
        c = _write_contract(d, "c2.json", {
            "command": "get NRCellDU=CELL_A cellBarred", "execution_intent": "verify_state",
            "target_milestone": "M1", "expected_observation": "state read", "affected_mos": ["NRCellDU=CELL_A"], "reason": "read"})
        called = []
        rc, _ = _run_main(drv, ["1", "1", c, "M1", "--exec-out", str(out), "--exit", "0"],
                          executor=lambda n, b: (called.append(1), ("x", 0))[1])
        _expect(rc == 2, f"driver REJECTS caller-supplied --exec-out/--exit (exit 2; got {rc})")
        _expect(not called, "executor was NOT called on the rejected feedback path")
        _expect(_history(d) == [], "nothing was recorded for the rejected feedback path (no fallback)")
        # --exit alone is equally refused
        rc2, _ = _run_main(drv, ["1", "1", c, "M1", "--exit", "0"])
        _expect(rc2 == 2, "driver also rejects a bare --exit (exit 2)")
        _expect(_history(d) == [], "still nothing recorded")


def test_c2_rejection_prevents_execution():
    print("\n--- 3: C2 rejection prevents execution (policy unchanged) ---")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td); _seed(d); drv = _load_driver(d)
        # delete is a denied verb -> C2 REJECTED
        c = _write_contract(d, "c3.json", {
            "command": "delete NRCellDU=CELL_A", "execution_intent": "modify_state",
            "target_milestone": "M1", "expected_observation": "state read", "affected_mos": ["NRCellDU=CELL_A"], "reason": "x"})
        called = []
        rc, _ = _run_main(drv, ["1", "1", c, "M1"],
                          executor=lambda n, b: (called.append(1), ("x", 0))[1])
        _expect(rc == 4, f"C2 REJECTED -> hard stop exit 4 (got {rc})")
        _expect(not called, "executor NEVER called when C2 rejects")
        hist = _history(d)
        _expect(len(hist) == 1 and hist[0]["security"]["status"] == "REJECTED"
                and hist[0]["execution"]["executed"] is False,
                "C2-rejected command recorded as REJECTED, executed=false (not executed)")


def test_success_records_evidence():
    print("\n--- 4: successful execution records correct evidence ---")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td); _seed(d); drv = _load_driver(d)
        c = _write_contract(d, "c4.json", {
            "command": "get NRCellDU=CELL_A cellBarred", "execution_intent": "verify_state",
            "target_milestone": "M1", "expected_observation": "state read", "affected_mos": ["NRCellDU=CELL_A"], "reason": "r"})
        rc, _ = _run_main(drv, ["1", "1", c, "M1"],
                          executor=lambda n, b: ("cellBarred = NOT_BARRED\nTotal: 1\n", 0))
        _expect(rc in (None, 0), "driver completed on success")
        row = [r for r in _history(d) if r["execution"]["executed"]][0]
        _expect("cellBarred = NOT_BARRED" in row["execution"]["stdout_excerpt"],
                "executor stdout captured into the recorded row")
        _expect(row["execution"]["exit_code"] == 0, "exit_code 0 recorded")
        m = _metrics(d)
        c1 = [x for x in m["command_loop"]["attempts"][0]["commands"] if x["command_index"] == 1][0]
        _expect(c1["success"] is True, "metrics counts the successful execution")


def test_executor_failure_recorded():
    print("\n--- 5: SSH/executor nonzero exit is recorded, not counted successful ---")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td); _seed(d); drv = _load_driver(d)
        c = _write_contract(d, "c5.json", {
            "command": "get NRCellDU=CELL_A cellBarred", "execution_intent": "verify_state",
            "target_milestone": "M1", "expected_observation": "state read", "affected_mos": ["NRCellDU=CELL_A"], "reason": "r"})
        rc, _ = _run_main(drv, ["1", "1", c, "M1"],
                          executor=lambda n, b: ("ssh: connect to host ... Connection timed out\n", 255))
        _expect(rc in (None, 0), "driver still completes the record step on executor failure")
        row = [r for r in _history(d) if r["sequence"] == 1 and r["execution"]["executed"]][0]
        _expect(row["execution"]["exit_code"] == 255, "nonzero executor exit recorded")
        _expect("Connection timed out" in row["execution"]["stdout_excerpt"], "failure output captured")
        _expect(row["execution"]["executed_command"] == "get NRCellDU=CELL_A cellBarred",
                "executed_command still recorded for a failed execution")
        m = _metrics(d)
        c1 = [x for x in m["command_loop"]["attempts"][0]["commands"] if x["command_index"] == 1][0]
        _expect(c1["success"] is False, "failed execution NOT counted successful")


def test_retry_history_preserved():
    print("\n--- 6: retry / append-only history / metrics dedup preserved ---")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td); _seed(d); drv = _load_driver(d)
        # seq1: a C2-rejected command (unknown verb) -> rejected row
        bad = _write_contract(d, "bad.json", {
            "command": "frobnicate NRCellDU=CELL_A", "execution_intent": "verify_state",
            "target_milestone": "M1", "expected_observation": "state read", "affected_mos": ["NRCellDU=CELL_A"], "reason": "x"})
        _run_main(drv, ["1", "1", bad, "M1"], executor=lambda n, b: ("x", 0))
        hist_path = d / "results" / "command_history_attempt_1.jsonl"
        rej_before = [l for l in hist_path.read_text().splitlines() if json.loads(l)["sequence"] == 1][0]
        nseq = drv.next_sequence(str(d / "results"), 1)
        _expect(nseq == 2, f"next_sequence() returns 2 after a recorded seq 1 (got {nseq})")
        # seq2: corrected retry, executes cleanly
        good = _write_contract(d, "good.json", {
            "command": "get NRCellDU=CELL_A cellBarred", "execution_intent": "verify_state",
            "target_milestone": "M1", "expected_observation": "state read", "affected_mos": ["NRCellDU=CELL_A"], "reason": "fixed"})
        _run_main(drv, ["1", str(nseq), good, "M1"], executor=lambda n, b: ("ok\n", 0))
        rej_after = [l for l in hist_path.read_text().splitlines() if json.loads(l)["sequence"] == 1][0]
        _expect(rej_before == rej_after, "append-only: the rejected seq-1 line is byte-identical after the retry")
        hist = _history(d)
        _expect(sorted(r["sequence"] for r in hist) == [1, 2], "both the rejection (1) and retry (2) survive")
        _expect([r for r in hist if r["sequence"] == 1][0]["security"]["status"] == "REJECTED",
                "the rejection row is unchanged")
        m = _metrics(d)
        idxs = sorted(c["command_index"] for c in m["command_loop"]["attempts"][0]["commands"])
        _expect(idxs == [1, 2], f"metrics has one entry per sequence [1,2] (got {idxs})")
        att = m["command_loop"]["attempts"][0]
        _expect(att["total_commands"] == 2 and att["successful_commands"] == 1,
                "metrics: 2 total, 1 successful (seq1 rejected) — no double-count")


def test_rdt_unaffected():
    print("\n--- 7: RDT rdt_log recorder unaffected ---")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td); _seed(d)
        out = d / "s.out"; out.write_text("log stopped")
        env = dict(os.environ, MISSION_DIR=str(d))
        r = subprocess.run(["python3", str(REC), "1", "1", "M1", "teardown",
                            "--command", "stop_log.py 2001:db8::1", "--observation", "o",
                            "--exec-out", str(out), "--exit", "0", "--strict"],
                           capture_output=True, text=True, env=env)
        _expect(r.returncode == 0, "record_rdt_step.py records a known skill step (exit 0)")
        hist = _history(d)
        _expect(hist and hist[0]["channel"] == "rdt_log"
                and hist[0]["security"]["status"] == "NOT_APPLICABLE",
                "rdt_log row with security.status=NOT_APPLICABLE (RDT channel still a recorder)")
        # record_rdt_step still accepts --exec-out/--exit: the moshell-channel
        # rejection does NOT leak into the non-moshell RDT recorder.
        _expect(hist[0]["execution"]["executed"] is True,
                "RDT step still accepts its own stdout/exit (moshell rejection is scoped, not global)")


def main() -> int:
    test_approved_equals_executed_equals_recorded()
    test_untrusted_feedback_rejected()
    test_c2_rejection_prevents_execution()
    test_success_records_evidence()
    test_executor_failure_recorded()
    test_retry_history_preserved()
    test_rdt_unaffected()
    print()
    if FAILURES:
        print(f"=== {len(FAILURES)} case(s) FAILED ===")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("=== all command-execution-integrity cases passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
