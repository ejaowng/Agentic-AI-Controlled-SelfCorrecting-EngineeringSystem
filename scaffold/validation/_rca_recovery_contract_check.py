#!/usr/bin/env python3
"""
Self-test for the RCA input/output CONTRACT on the evidence-recovery entries
(#2 PASS_UNRELIABLE / #5 INCONCLUSIVE) — complements _fsm_evidence_recovery_check.py
(which covers FSM routing) by exercising the REAL generator + REAL validator against
schema-complete synthetic artifacts.

Covers the Stage-3 review points:
  #1  a GENUINE condition #2 artifact (analyzer status=PASS/verdict=PASS, Verifier
      UNRELIABLE) is accepted by the complete RCA INPUT schema+validator WITHOUT
      rewriting the analyzer status to CONTINUE, and is VERIFIED against the real
      Verifier output. A forged accepted-PASS (verifier RELIABLE) or a missing
      verifier_result is rejected.
  #5  a GENUINE INCONCLUSIVE entry (analyzer INCONCLUSIVE, verifier INCONCLUSIVE) is
      accepted; a mismatched verifier result is rejected.
  recovery output: a RECOVERABLE RE_EXECUTE RCA output passes the OUTPUT validator;
      an unrecoverable/ill-formed RE_EXECUTE is rejected (Rule 7).
  legacy: a genuine FAIL entry (ANALYZER_FAIL) still validates (no regression) and
      needs no verifier_result.

Run:  python3 _rca_recovery_contract_check.py     (exit 0 = all pass, 1 = a failure)
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
GEN = HERE / "generate_test_rca_analyzer_input.py"
VAL = HERE / "validate_test_rca_analyzer.py"
RCA_EXAMPLE = HERE / "test-rca-analyzer-output.example.json"

FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def _mission(tmp: Path, name: str, *, analyzer_status: str, analyzer_verdict: str,
             verifier_verdict: str, verifier_vstatus: str) -> Path:
    m = tmp / name
    (m / "results").mkdir(parents=True, exist_ok=True)
    (m / "validation").mkdir(parents=True, exist_ok=True)
    (m / "mission.env").write_text('MAX_ITERATIONS="3"\n')
    (m / "results" / "results.json").write_text(json.dumps(
        {"status": analyzer_status, "verdict": analyzer_verdict, "iteration": 1}))
    (m / "results" / "test-execution-plan.json").write_text(json.dumps(
        {"iteration": 1, "environment_changes": [{"mo_name": "X", "attribute": "y", "after": "z"}]}))
    (m / "results" / "test-plan.json").write_text("{}")
    (m / "results" / "run.log").write_text("log data\n")
    (m / "results" / "test-verifier-output.json").write_text(json.dumps(
        {"analyzer_verdict": verifier_verdict, "verification_status": verifier_vstatus,
         "status": "PASS" if (verifier_verdict == "PASS" and verifier_vstatus == "RELIABLE") else "CONTINUE",
         "iteration": 1, "verified_claims": [], "failed_claims": [],
         "evidence_validation": "PASS" if verifier_vstatus == "RELIABLE" else "INCONCLUSIVE"}))
    return m


def _gen(m: Path) -> None:
    subprocess.run(["python3", str(GEN), "--mission-dir", str(m), "--iteration", "1"],
                   capture_output=True, text=True)


def _input_valid(m: Path, manifest: str = "validation/test-rca-analyzer-input.json") -> tuple[bool, str]:
    r = subprocess.run(["python3", str(VAL), "--mission-dir", str(m),
                        "--input", str(m / manifest), "--iteration", "1"],
                       capture_output=True, text=True)
    return r.returncode == 0, (r.stdout + r.stderr)


def _output_valid(m: Path, out_rel: str) -> tuple[bool, str]:
    r = subprocess.run(["python3", str(VAL), "--mission-dir", str(m),
                        "--output", str(m / out_rel), "--iteration", "1"],
                       capture_output=True, text=True)
    return r.returncode == 0, (r.stdout + r.stderr)


def _rca_recovery_output(m: Path, *, action: str, recoverable, stage: str,
                         with_fix: bool = True, classification: str = "FIXABLE") -> str:
    base = json.loads(RCA_EXAMPLE.read_text())
    base["root_cause"]["originating_stage"] = stage
    base["classification"] = classification
    if not with_fix:
        base["fix_suggestions"] = []
    base["recovery"] = {"action": action, "recoverable": recoverable,
                        "reason": "collection window missed the required measurement interval"}
    rel = "results/rca-output.json"
    (m / rel).write_text(json.dumps(base))
    return rel


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # --- #1 / #2: genuine condition #2 (analyzer PASS/PASS) accepted, verified ---
        m = _mission(tmp, "c2_ok", analyzer_status="PASS", analyzer_verdict="PASS",
                     verifier_verdict="PASS", verifier_vstatus="UNRELIABLE")
        _gen(m)
        d = json.loads((m / "validation/test-rca-analyzer-input.json").read_text())
        _expect(d.get("rca_trigger") == "PASS_UNRELIABLE" and d["analyzer_result"]["status"] == "PASS",
                "#2 generator keeps analyzer status=PASS (not rewritten) + trigger PASS_UNRELIABLE")
        _expect("verifier_result" in d and d["verifier_result"]["verification_status"] == "UNRELIABLE",
                "#2 generator attaches the real Verifier result (UNRELIABLE)")
        ok, out = _input_valid(m)
        _expect(ok, "#2 genuine PASS/PASS artifact is INPUT_VALID (no status rewrite needed)")

        # --- #2 forged: verifier actually RELIABLE -> REJECT ---
        m = _mission(tmp, "c2_forged", analyzer_status="PASS", analyzer_verdict="PASS",
                     verifier_verdict="PASS", verifier_vstatus="RELIABLE")
        _gen(m)
        ok, out = _input_valid(m)
        _expect(not ok and "PASS_UNRELIABLE" in out,
                "#2 forged (verifier RELIABLE) is INPUT_INVALID (accepted PASS cannot enter RCA)")

        # --- #2 missing verifier_result -> REJECT ---
        m = _mission(tmp, "c2_novr", analyzer_status="PASS", analyzer_verdict="PASS",
                     verifier_verdict="PASS", verifier_vstatus="UNRELIABLE")
        _gen(m)
        d = json.loads((m / "validation/test-rca-analyzer-input.json").read_text())
        d.pop("verifier_result", None)
        (m / "validation/novr.json").write_text(json.dumps(d))
        ok, out = _input_valid(m, "validation/novr.json")
        _expect(not ok, "#2 without verifier_result is INPUT_INVALID (entry must be verified)")

        # --- #5: genuine INCONCLUSIVE accepted ---
        m = _mission(tmp, "c5_ok", analyzer_status="CONTINUE", analyzer_verdict="INCONCLUSIVE",
                     verifier_verdict="INCONCLUSIVE", verifier_vstatus="INCONCLUSIVE")
        _gen(m)
        ok, out = _input_valid(m)
        _expect(ok, "#5 genuine INCONCLUSIVE artifact is INPUT_VALID")

        # --- #5 mismatched verifier (RELIABLE) -> REJECT ---
        m = _mission(tmp, "c5_bad", analyzer_status="CONTINUE", analyzer_verdict="INCONCLUSIVE",
                     verifier_verdict="INCONCLUSIVE", verifier_vstatus="RELIABLE")
        _gen(m)
        ok, out = _input_valid(m)
        _expect(not ok, "#5 with verifier verification_status!=INCONCLUSIVE is INPUT_INVALID")

        # --- legacy FAIL still valid, no verifier_result required ---
        m = _mission(tmp, "fail_ok", analyzer_status="CONTINUE", analyzer_verdict="FAIL",
                     verifier_verdict="FAIL", verifier_vstatus="UNRELIABLE")
        _gen(m)
        d = json.loads((m / "validation/test-rca-analyzer-input.json").read_text())
        _expect(d.get("rca_trigger") == "ANALYZER_FAIL" and "verifier_result" not in d,
                "legacy FAIL -> ANALYZER_FAIL, no verifier_result attached")
        ok, out = _input_valid(m)
        _expect(ok, "legacy FAIL entry is INPUT_VALID (backward compatible)")

        # --- recovery OUTPUT: recoverable RE_EXECUTE passes ---
        m = _mission(tmp, "rec_ok", analyzer_status="CONTINUE", analyzer_verdict="INCONCLUSIVE",
                     verifier_verdict="INCONCLUSIVE", verifier_vstatus="INCONCLUSIVE")
        rel = _rca_recovery_output(m, action="RE_EXECUTE", recoverable=True, stage="CODER")
        ok, out = _output_valid(m, rel)
        _expect(ok, "recoverable RE_EXECUTE RCA output is OUTPUT PASS")

        # --- recovery OUTPUT: RE_EXECUTE but recoverable=false -> REJECT (Rule 7) ---
        rel = _rca_recovery_output(m, action="RE_EXECUTE", recoverable=False, stage="CODER")
        ok, out = _output_valid(m, rel)
        _expect(not ok and "Rule 7" in out,
                "RE_EXECUTE with recoverable=false is OUTPUT REJECT (Rule 7)")

        # --- recovery OUTPUT: RE_EXECUTE on a non-execution stage -> REJECT (Rule 7) ---
        rel = _rca_recovery_output(m, action="RE_EXECUTE", recoverable=True, stage="NODE")
        ok, out = _output_valid(m, rel)
        _expect(not ok and "Rule 7" in out,
                "RE_EXECUTE on originating_stage=NODE is OUTPUT REJECT (Rule 7)")

        # --- recovery OUTPUT: RE_EXECUTE with no fix plan -> REJECT (Rule 7) ---
        rel = _rca_recovery_output(m, action="RE_EXECUTE", recoverable=True, stage="CODER", with_fix=False)
        ok, out = _output_valid(m, rel)
        _expect(not ok and "Rule 7" in out,
                "RE_EXECUTE with no fix_suggestion is OUTPUT REJECT (Rule 7)")

    print()
    if FAILURES:
        print(f"=== {len(FAILURES)} RCA recovery-contract case(s) FAILED ===")
        return 1
    print("=== all RCA recovery-contract cases passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
