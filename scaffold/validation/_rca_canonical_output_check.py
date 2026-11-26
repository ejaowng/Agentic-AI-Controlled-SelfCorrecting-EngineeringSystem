"""
Self-test for the RCA canonical-output fix.

Confirmed defect (Stage 1): the RCA agent wrote its output under a non-canonical
filename (results/test-rca-analyzer-output.json). The OUTPUT validator accepted it
and the FSM then read the canonical results/rca-output.json, found it absent, and
fell through to FIX_VALIDATION — silently defeating the FEATURE_MD ->
FEATURE_AUTHORING route.

Two minimal protections are exercised here against the REAL validator + REAL FSM:
  * validate_test_rca_analyzer.py --output rejects any non-canonical filename.
  * fsm.py cmd_advance rejects an RCA CONTINUE whose canonical output is missing,
    without mutating state.

Cases (mapped to the Stage 2 task list):
  1. Canonical RCA output                       -> OUTPUT validator PASS.
  2. Non-canonical RCA output                   -> OUTPUT validator REJECT.
  3. Missing canonical RCA output on CONTINUE   -> FSM-REJECT; state unchanged.
  4. Valid FEATURE_MD, iteration < MAX          -> FEATURE_AUTHORING, iteration N+1.
  5. Valid non-FEATURE_MD fixable RCA           -> FIX_VALIDATION (unchanged).
  6. Iteration limit reached (FEATURE_MD)       -> TICKET (terminal routing unchanged).
Plus regressions that MUST stay unchanged:
  * recoverable RE_EXECUTE                      -> CODING (re-execution route intact).
  * RCA STOP with a final report               -> TICKET (STOP route intact).

Run:  python3 _rca_canonical_output_check.py     (exit 0 = all pass, 1 = a failure)
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FSM = HERE.parent / "workflow" / "fsm.py"
VAL = HERE / "validate_test_rca_analyzer.py"

# Artifacts every state the harness visits needs to leave (existence/non-empty).
_PLACEHOLDERS = [
    "results/test-plan.md", "results/test-plan.json", "original_test_plan.json",
    "results/active_plan.json", "results/allowed_mos.json", "results/milestone_state.json",
    "results/test-execution-plan.json", "results/results.json",
]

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


def _state(mission: Path) -> dict:
    return json.loads((mission / "state" / "workflow-state.json").read_text())


def _advance(mission: Path, frm: str, agent, state: str, status: str) -> subprocess.CompletedProcess:
    it = _state(mission)["iteration"]
    fname = agent if agent else "STOP"
    p = mission / "validation" / f"{fname}-result.json"
    p.write_text(json.dumps({
        "agent": agent, "state": state, "status": status, "iteration": it,
        "artifacts": ["results/x"], "evidence": [{"source": "t", "detail": "t"}],
    }))
    return _run(mission, "advance", "--from", frm, "--result", f"validation/{fname}-result.json")


def _rca_output_dict(iteration: int, max_iter: int, *, stage: str,
                     recover: bool = False, classification: str = "FIXABLE") -> dict:
    """A SCHEMA-COMPLETE RCA output the OUTPUT gate accepts.

    FEATURE_MD needs a named feature_md_deficiency + CONFIRMED/OBSERVED evidence +
    non-LOW/UNKNOWN confidence (Rule 6); the recovery branch needs a CODER/ENVIRONMENT
    stage + fix plan (Rule 7). The generic case uses PLANNER (a fixable Fix-Gate route).
    """
    strong_ev = [{"category": "OBSERVED", "source": "run.log",
                  "location": "window", "observation": "the required events are absent from the captured window"}]
    out = {
        "status": "CONTINUE", "iteration": iteration, "max_iterations": max_iter,
        "classification": classification,
        "failure": {"description": "the mandatory criterion was not demonstrated in the trace",
                    "evidence": list(strong_ev)},
        "hypotheses": [{"id": "H1", "description": "the captured window did not span the decision point",
                        "status": "CONFIRMED", "evidence": list(strong_ev)}],
        "root_cause": {"description": "the measurement/attribution points at a specific stage",
                       "confidence": "MEDIUM", "confirmed_hypothesis_id": "H1",
                       "originating_stage": stage, "evidence": list(strong_ev)},
        "fix_suggestions": [{"action": "adjust the next attempt to capture the required evidence",
                             "reason": "H1: the window missed the decision point",
                             "expected_effect": "the required events become observable",
                             "risk": "LOW", "references": "H1"}],
    }
    if stage == "FEATURE_MD":
        out["root_cause"]["feature_md_deficiency"] = (
            "feature.md's Logging Sequence selects a window that structurally omits the "
            "attach-time signalling the Verification Criteria require"
        )
    if recover:
        out["recovery"] = {"action": "RE_EXECUTE", "recoverable": True,
                           "reason": "a collection-window gap re-execution can plausibly recover"}
    return out


def _setup_at_rca(tmp: Path, name: str, *, max_iter: int = 3, iteration: int = 1) -> Path:
    """Create a mission positioned at RCA (test-only fixture, like the sibling
    FSM checks — repositions state directly to the one transition under test)."""
    mission = tmp / name
    (mission / "results").mkdir(parents=True, exist_ok=True)
    (mission / "validation").mkdir(parents=True, exist_ok=True)
    (mission / "mission.env").write_text('WORKFLOW_ID="T"\nMAX_ITERATIONS="%d"\n' % max_iter)
    _run(mission, "init", "--max-iterations", str(max_iter), "--workflow-id", "T")
    for f in _PLACEHOLDERS:
        (mission / f).write_text("{}")
    (mission / "results" / f"command_history_attempt_{iteration}.jsonl").write_text('{"c":1}\n')
    st_path = mission / "state" / "workflow-state.json"
    st = json.loads(st_path.read_text())
    st["current_state"] = "RCA"
    st["iteration"] = iteration
    st_path.write_text(json.dumps(st, indent=2))
    return mission


def _validate_output(mission: Path, rel: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["python3", str(VAL), "--mission-dir", str(mission),
         "--output", str(mission / rel), "--iteration", "1"],
        capture_output=True, text=True,
    )


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # ---- Case 1: canonical RCA output -> OUTPUT validator PASS ----
        m = _setup_at_rca(tmp, "val_canon", iteration=1)
        (m / "results" / "rca-output.json").write_text(
            json.dumps(_rca_output_dict(1, 3, stage="PLANNER")))
        r = _validate_output(m, "results/rca-output.json")
        _expect(r.returncode == 0, "1. canonical results/rca-output.json -> OUTPUT validator PASS")

        # ---- Case 2: non-canonical RCA output -> OUTPUT validator REJECT ----
        (m / "results" / "test-rca-analyzer-output.json").write_text(
            json.dumps(_rca_output_dict(1, 3, stage="PLANNER")))
        r = _validate_output(m, "results/test-rca-analyzer-output.json")
        _expect(r.returncode == 1 and "canonical" in (r.stdout + r.stderr),
                "2. non-canonical results/test-rca-analyzer-output.json -> OUTPUT validator REJECT")

        # ---- Case 3: missing canonical output on CONTINUE -> FSM-REJECT, state unchanged ----
        m = _setup_at_rca(tmp, "fsm_missing", iteration=1)
        # deliberately write ONLY the non-canonical name (no results/rca-output.json)
        (m / "results" / "test-rca-analyzer-output.json").write_text(
            json.dumps(_rca_output_dict(1, 3, stage="FEATURE_MD")))
        before = _state(m)
        r = _advance(m, "RCA", "test-rca-analyzer", "RCA", "CONTINUE")
        after = _state(m)
        _expect(r.returncode != 0 and "rca-output.json" in (r.stdout + r.stderr),
                "3. missing canonical output on CONTINUE -> FSM-REJECT")
        _expect(after["current_state"] == before["current_state"] == "RCA"
                and after["iteration"] == before["iteration"]
                and after["transition_count"] == before["transition_count"],
                "3. FSM-REJECT leaves state unchanged (no advance)")

        # ---- Case 4: valid FEATURE_MD, iteration < MAX -> FEATURE_AUTHORING, N+1 ----
        m = _setup_at_rca(tmp, "feat_md", max_iter=3, iteration=1)
        (m / "results" / "rca-output.json").write_text(
            json.dumps(_rca_output_dict(1, 3, stage="FEATURE_MD")))
        n_before = _state(m)["iteration"]
        r = _advance(m, "RCA", "test-rca-analyzer", "RCA", "CONTINUE")
        st = _state(m)
        _expect(r.returncode == 0 and st["current_state"] == "FEATURE_AUTHORING",
                "4. valid FEATURE_MD (N<MAX) -> FEATURE_AUTHORING")
        _expect(st["iteration"] == n_before + 1,
                "4. FEATURE_MD re-author increments the shared engineering iteration N+1")

        # ---- Case 5: valid non-FEATURE_MD fixable RCA -> FIX_VALIDATION (unchanged) ----
        m = _setup_at_rca(tmp, "fixable", max_iter=3, iteration=1)
        (m / "results" / "rca-output.json").write_text(
            json.dumps(_rca_output_dict(1, 3, stage="PLANNER")))
        r = _advance(m, "RCA", "test-rca-analyzer", "RCA", "CONTINUE")
        st = _state(m)
        _expect(r.returncode == 0 and st["current_state"] == "FIX_VALIDATION",
                "5. valid non-FEATURE_MD fixable RCA -> FIX_VALIDATION (route unchanged)")

        # ---- Case 6: iteration limit reached (FEATURE_MD) -> TICKET (terminal routing unchanged) ----
        m = _setup_at_rca(tmp, "feat_md_exhausted", max_iter=3, iteration=3)
        (m / "results" / "rca-output.json").write_text(
            json.dumps(_rca_output_dict(3, 3, stage="FEATURE_MD")))
        r = _advance(m, "RCA", "test-rca-analyzer", "RCA", "CONTINUE")
        st = _state(m)
        _expect(r.returncode == 0 and st["current_state"] == "TICKET",
                "6. FEATURE_MD at iteration==MAX -> TICKET (budget-bounded, unchanged)")

        # ---- Regression: recoverable RE_EXECUTE -> CODING (re-execution route intact) ----
        m = _setup_at_rca(tmp, "recover", max_iter=3, iteration=1)
        (m / "results" / "rca-output.json").write_text(
            json.dumps(_rca_output_dict(1, 3, stage="CODER", recover=True)))
        n_before = _state(m)["iteration"]
        r = _advance(m, "RCA", "test-rca-analyzer", "RCA", "CONTINUE")
        st = _state(m)
        _expect(r.returncode == 0 and st["current_state"] == "CODING"
                and st["iteration"] == n_before + 1,
                "regression: recoverable RE_EXECUTE -> CODING, N+1 (re-execution route intact)")

        # ---- Regression: RCA STOP with a final report -> TICKET (STOP route intact) ----
        m = _setup_at_rca(tmp, "stop", max_iter=3, iteration=3)
        (m / "results" / "rca-report.md").write_text("final rca report\n")
        stop_out = _rca_output_dict(3, 3, stage="UNKNOWN")
        stop_out["status"] = "STOP"
        stop_out["terminal_reason"] = "final iteration reached with no safe fix"
        stop_out["final_rca_report"] = {"path": "results/rca-report.md", "generated": True}
        (m / "results" / "rca-output.json").write_text(json.dumps(stop_out))
        r = _advance(m, "RCA", "test-rca-analyzer", "RCA", "STOP")
        st = _state(m)
        _expect(r.returncode == 0 and st["current_state"] == "TICKET",
                "regression: RCA STOP (final report present) -> TICKET (STOP route intact)")

    print()
    if FAILURES:
        print(f"=== {len(FAILURES)} RCA canonical-output case(s) FAILED ===")
        return 1
    print("=== all RCA canonical-output cases passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
