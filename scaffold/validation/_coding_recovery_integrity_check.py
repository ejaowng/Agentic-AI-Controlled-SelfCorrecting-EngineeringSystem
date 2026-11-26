#!/usr/bin/env python3
"""
Focused offline test for Stage-2 Findings 2 & 3 (no live node/RDT).

Finding 2 — skill execution recording:
  * an authorized skill op is RECORDED via record_rdt_step.py on the rdt_log channel
    with security.status == NOT_APPLICABLE (never a fabricated APPROVED),
  * --strict refuses an unrecognized/arbitrary command (cannot bypass C2 or skill auth),
  * the skill recorder never routes through the moshell security validator.

Finding 3 — history & retry integrity (via subloop_driver.py helpers):
  * an APPROVED moshell command recorded via the two-call pattern (gate-only then
    exec-feed) collapses to ONE history row and ONE metrics entry (no double-count),
  * a REJECTED moshell record is preserved (executed=false),
  * next_sequence() hands out the NEXT number so a corrected retry keeps BOTH the
    original rejection and the retry (no deletion / no overwrite),
  * history and metrics stay consistent without any manual reconstruction.

Run: python3 _coding_recovery_integrity_check.py   (exit 0 = all pass, 1 = a failure)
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
REC = HERE / "record_rdt_step.py"
DRV = HERE / "subloop_driver.py"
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
        "mos": [{"mo_id": "NRCellDU=CELL_A", "role": "PCell",
                 "allowed_operations": ["READ", "MODIFY"]}],
        "parameters": [{"parameter": "cellBarred", "allowed_values": ["BARRED", "NOT_BARRED"]}],
    }))


def _load_driver(d: Path):
    """Import subloop_driver with MISSION_DIR pointed at the temp mission so its
    module-global R (results dir) resolves there."""
    os.environ["MISSION_DIR"] = str(d)
    spec = importlib.util.spec_from_file_location(f"drv_{d.name}", DRV)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _history(d: Path) -> list[dict]:
    p = d / "results" / "command_history_attempt_1.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []


def _metrics(d: Path) -> dict:
    return json.loads((d / "results" / "metrics.json").read_text())


# --------------------------------------------------------------------------- #
# Finding 3 — driver history/metrics integrity
# --------------------------------------------------------------------------- #
def test_finding3() -> None:
    print("\n--- Finding 3: history & retry integrity ---")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        _seed(d)
        drv = _load_driver(d)

        approved = {"status": "APPROVED", "checks": {"dangerous_command": "PASS"}, "violations": []}
        integ = {"status": "OBSERVED", "alignment": "HIGH", "quality_score": 1.0, "checks": {}}
        contract1 = {"command": "get NRCellDU=CELL_A cellBarred", "execution_intent": "verify_state",
                     "target_milestone": "M1", "expected_observation": "", "affected_mos": ["NRCellDU=CELL_A"],
                     "reason": "read"}

        # Two-call pattern for seq 1: gate-only (executed=False) then exec-feed (executed=True).
        drv._record(1, 1, "M1", contract1, approved, integ, executed=False, exit_code=None)
        drv._metrics(1, 1, contract1, executed=False, exit_code=None)
        drv._record(1, 1, "M1", contract1, approved, integ, executed=True, exit_code=0)
        drv._metrics(1, 1, contract1, executed=True, exit_code=0)

        hist = _history(d)
        seq1 = [r for r in hist if r["sequence"] == 1]
        _expect(len(seq1) == 2, "approved command: BOTH gate and execution events preserved for seq 1 (append-only)")
        _expect(any(r["execution"]["executed"] is False for r in seq1)
                and any(r["execution"]["executed"] is True for r in seq1),
                "approved command: seq 1 keeps the pre-exec (executed=false) AND the executed row")
        m = _metrics(d)
        s1m = [c for c in m["command_loop"]["attempts"][0]["commands"] if c["command_index"] == 1]
        _expect(len(s1m) == 1 and s1m[0]["success"] is True,
                "approved command: exactly ONE metrics entry for seq 1, counted success (metrics dedup)")

        # Rejected moshell command at the NEXT sequence; REJECTED path records executed=False.
        nseq = drv.next_sequence(os.path.join(str(d), "results"), 1)
        _expect(nseq == 2, "next_sequence() returns 2 after seq 1")
        rejected = {"status": "REJECTED", "checks": {"dangerous_command": "FAIL"},
                    "violations": [{"code": "UNKNOWN_COMMAND", "detail": "bad"}]}
        contract2 = {"command": "get NRCellDU=.*CELL_A admin|barred", "execution_intent": "verify_state",
                     "target_milestone": "M1", "expected_observation": "", "affected_mos": ["NRCellDU=CELL_A"],
                     "reason": "malformed"}
        drv._record(1, nseq, "M1", contract2, rejected, {"status": "OBSERVED"}, executed=False, exit_code=None)
        drv._metrics(1, nseq, contract2, executed=False, exit_code=None)

        hist = _history(d)
        rej = [r for r in hist if r["sequence"] == 2]
        _expect(len(rej) == 1 and rej[0]["security"]["status"] == "REJECTED"
                and rej[0]["execution"]["executed"] is False,
                "rejected command: preserved as a REJECTED, executed=false row")

        # Capture the raw rejection line BEFORE the retry to prove append-only immutability.
        hist_path = d / "results" / "command_history_attempt_1.jsonl"
        rej_line_before = [l for l in hist_path.read_text().splitlines()
                           if l.strip() and json.loads(l)["sequence"] == 2][0]

        # Corrected retry takes the NEXT sequence (3); BOTH rejection (2) and retry (3) survive.
        nseq2 = drv.next_sequence(os.path.join(str(d), "results"), 1)
        _expect(nseq2 == 3, "next_sequence() returns 3 for the corrected retry (no reuse of 2)")
        contract3 = {"command": "get NRCellDU=CELL_A cellBarred", "execution_intent": "verify_state",
                     "target_milestone": "M1", "expected_observation": "", "affected_mos": ["NRCellDU=CELL_A"],
                     "reason": "fixed retry"}
        drv._record(1, nseq2, "M1", contract3, approved, integ, executed=False, exit_code=None)
        drv._metrics(1, nseq2, contract3, executed=False, exit_code=None)
        drv._record(1, nseq2, "M1", contract3, approved, integ, executed=True, exit_code=0)
        drv._metrics(1, nseq2, contract3, executed=True, exit_code=0)

        rej_line_after = [l for l in hist_path.read_text().splitlines()
                          if l.strip() and json.loads(l)["sequence"] == 2][0]
        _expect(rej_line_before == rej_line_after,
                "append-only: the rejection line is byte-identical before and after later writes (not rewritten)")

        hist = _history(d)
        seqs = sorted(r["sequence"] for r in hist)
        # Append-only: seq1 has 2 events, seq2 has 1 (rejected), seq3 has 2 events.
        _expect(seqs == [1, 1, 2, 3, 3], f"append-only history keeps every event; sequences == [1,1,2,3,3] (got {seqs})")
        rej_still = [r for r in hist if r["sequence"] == 2]
        _expect(len(rej_still) == 1 and rej_still[0]["security"]["status"] == "REJECTED",
                "rejection event (seq 2) still present and unmodified after the retry")
        _expect(sum(1 for r in hist if r["sequence"] == 3) == 2,
                "retry seq 3 keeps both its gate and execution events")

        # History/metrics consistency without manual reconstruction.
        m = _metrics(d)
        att = m["command_loop"]["attempts"][0]
        idxs = sorted(c["command_index"] for c in att["commands"])
        _expect(idxs == [1, 2, 3], f"metrics has one entry per sequence [1,2,3] (got {idxs})")
        _expect(att["total_commands"] == 3 and att["successful_commands"] == 2,
                "metrics: 3 total, 2 successful (seq 2 rejected/not executed) — no double-count")
        exec_rows = sum(1 for r in hist if r["execution"]["executed"] is True)
        succ = att["successful_commands"]
        _expect(exec_rows == succ,
                "history executed-row count equals metrics successful count (consistent)")


# --------------------------------------------------------------------------- #
# Finding 2 — skill recording path
# --------------------------------------------------------------------------- #
def _rec(d: Path, seq: int, intent: str, command: str, extra=None, exit_code: int = 0):
    env = dict(os.environ, MISSION_DIR=str(d))
    out = d / f"out{seq}.txt"
    out.write_text("stdout sample")
    args = ["python3", str(REC), "1", str(seq), "M4", intent, "--command", command,
            "--observation", "obs", "--exec-out", str(out), "--exit", str(exit_code)]
    if extra:
        args += extra
    return subprocess.run(args, capture_output=True, text=True, env=env)


def test_finding2() -> None:
    print("\n--- Finding 2: authorized skill recording ---")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        _seed(d)

        r = _rec(d, 1, "teardown", "stop_log.py 2001:db8::1")
        _expect(r.returncode == 0, "authorized skill (stop_log.py) recorded, exit 0")
        hist = _history(d)
        _expect(hist and hist[0]["channel"] == "rdt_log"
                and hist[0]["security"]["status"] == "NOT_APPLICABLE",
                "skill op recorded on rdt_log with security.status=NOT_APPLICABLE (no fabricated APPROVED)")
        _expect(all(r0["security"]["status"] != "APPROVED" for r0 in hist),
                "no skill record carries a fabricated APPROVED status")

        # --strict refuses an arbitrary/unrecognized command (cannot bypass C2/skill auth).
        r2 = _rec(d, 2, "modify_state", "rm -rf /; set NRCellDU=CELL_A cellBarred BARRED", extra=["--strict"])
        _expect(r2.returncode == 3, "strict mode REFUSES an unrecognized/arbitrary command (exit 3)")
        hist_after = _history(d)
        _expect(len(hist_after) == 1, "refused command wrote NOTHING to history (still 1 row)")

        # Non-strict default still soft-advises (backward compatible with existing self-test).
        r3 = _rec(d, 3, "setup", "my_helper.py --do")
        _expect(r3.returncode == 0 and "advisory" in (r3.stderr or ""),
                "default (non-strict) soft-advises an unrecognized script (backward compatible)")

        # Recorder does not import/exec the moshell security validator (mirror the
        # existing _rdt_recorder_check: look for real import/exec, not mere mention
        # in the docstring which deliberately states it does NOT touch it).
        src = [ln for ln in REC.read_text().splitlines() if not ln.lstrip().startswith("#")]
        imports_validator = any("import" in ln and "validate_command_security" in ln for ln in src)
        execs_validator = any("compute_checks(" in ln or "subprocess" in ln or "importlib" in ln for ln in src)
        _expect(not imports_validator and not execs_validator,
                "skill recorder never routes through the moshell security validator")


def main() -> int:
    test_finding3()
    test_finding2()
    print()
    if FAILURES:
        print(f"=== {len(FAILURES)} case(s) FAILED ===")
        return 1
    print("=== all coding-recovery-integrity cases passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
