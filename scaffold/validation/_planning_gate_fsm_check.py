#!/usr/bin/env python3
"""
Focused FSM-level regression for the Step-4 narrow correction:
the PLANNING -> CODING transition now re-runs validate_test_planner.py --output.

Cases (Step-4 narrow #8):
  1. Valid plan + PASS(CONTINUE) envelope        -> advances to CODING.
  2. Invalid plan + forged CONTINUE envelope     -> REJECT (no advance).
  3. Confident semantic CONTRADICTED + forged env-> REJECT (no advance).
  4. Unchanged plan (bound CONSISTENT, pre-stamped)-> advance with NO new model call.
  5. STOP envelope                               -> not gate-blocked (routes to STOP).

Builds a throwaway mission from the real one's valid plan artifacts, forces FSM
state to PLANNING, and drives fsm.py advance. A stub SEMANTIC_EVAL_CLI counts
model calls. No live network, no real model.
Run: python3 _planning_gate_fsm_check.py  (exit 0 all pass, 1 fail).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCAFFOLD = HERE.parent
FSM = SCAFFOLD / "workflow" / "fsm.py"
REPO = SCAFFOLD.parent


def _resolve_src_mission() -> Path:
    """Resolve a REAL mission whose valid plan artifacts we clone for the fixture.

    The harness used to hardcode a mission name ("NR Preemptive Mobility
    Management - 3 - Test1") that no longer exists, so _mk_mission copied nothing
    and the PLANNING required-artifact check failed at setup. Resolve the CURRENT
    mission robustly instead (test-only; changes no production logic):
      1. missions/active (the symlink the switcher maintains), else
      2. the single mission under missions/ if there is exactly one, else
      3. the first mission directory containing results/test-plan.json.
    """
    missions = REPO / "missions"
    active = missions / "active"
    if active.exists() and (active / "results" / "test-plan.json").exists():
        return active.resolve()
    candidates = [p for p in sorted(missions.iterdir())
                  if p.is_dir() and p.name != "active"] if missions.exists() else []
    for p in candidates:
        if (p / "results" / "test-plan.json").exists():
            return p
    # Last resort: return active (tests will surface a clear missing-artifact error).
    return active


SRC_MISSION = _resolve_src_mission()
PASS = 0
FAIL = 0


def _expect(cond, label, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}  {extra}")


STUB = ('import os,sys,json\n'
        'cf=os.environ.get("COUNT_FILE")\n'
        'open(cf,"a").write("1") if cf else None\n'
        'v=os.environ.get("STUB_VERDICT","CONSISTENT");c=float(os.environ.get("STUB_CONF","0.9"))\n'
        'sys.stdin.read()\n'
        'st="CONTRADICTED" if v in ("CONTRADICTED","UNSAFE") else ("UNSUPPORTED" if v=="UNSUPPORTED" else "OK")\n'
        'print(json.dumps({"semantic_verdict":v,"confidence":c,'
        '"dimension_findings":[{"dimension":"REQUIREMENT_COVERAGE","status":st,"rationale":"stub"}],'
        '"contradictions":(["c"] if v in ("CONTRADICTED","UNSAFE") else []),'
        '"unsupported_items":(["u"] if v=="UNSUPPORTED" else []),"reasoning_summary":"s"}))\n')


def _mk_mission(dst: Path):
    (dst / "results" / "planner-quality").mkdir(parents=True, exist_ok=True)
    (dst / "validation").mkdir(parents=True, exist_ok=True)
    (dst / "state" / "checkpoints").mkdir(parents=True, exist_ok=True)
    # copy the real valid plan artifacts + inputs
    for rel in ["results/test-plan.json", "results/test-plan.md", "results/allowed_mos.json",
                "results/milestone_state.json", "results/metrics.json",
                "results/active_plan.json", "original_test_plan.json",
                "results/memory/planner-retrieved.json",
                "results/planner-quality/planner-final-quality.json",
                "results/planner-quality/candidate_1.json",
                "feature.md", "TestGoal.md", "mission.env",
                "validation/feature-requirements.json", "validation/feature-extraction.json"]:
        s = SRC_MISSION / rel
        if s.exists():
            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(s, dst / rel)
    # also the two snapshots are resolved via ../../networkNodes (shared) — untouched.

    # The cloned milestone_state.json comes from a (possibly finished) real run,
    # so its current_milestone_index / completed[] may already be ADVANCED. The
    # planner OUTPUT gate requires a PLANNER-HANDOFF state (index 0, empty
    # completed[]) — Case 1 ("valid plan -> advances to CODING") models exactly
    # that handoff. Reset it to the handoff baseline (test-only; the plan content
    # itself is untouched). Preserves the original Case-1 intent of a VALID plan.
    ms_path = dst / "results" / "milestone_state.json"
    if ms_path.exists():
        try:
            ms = json.loads(ms_path.read_text())
            if isinstance(ms, dict):
                ms["current_milestone_index"] = 0
                ms["completed"] = []
                ms_path.write_text(json.dumps(ms, indent=2))
        except (ValueError, OSError):
            pass

    # The FSM also enforces the episodic-memory retrieval artifact when the cloned
    # metrics says memory.available=true (an ORTHOGONAL gate, not what this test
    # targets). Satisfy it feature-independently: if the planner retrieval artifact
    # was cloned, keep available as-is; otherwise record the bank as unavailable
    # (the legitimate graceful-degradation path) so the memory gate does not block
    # the PLANNING->CODING gate-rerun this test exercises. No routing changes.
    met_path = dst / "results" / "metrics.json"
    have_retrieval = (dst / "results" / "memory" / "planner-retrieved.json").exists()
    if met_path.exists():
        try:
            met = json.loads(met_path.read_text())
            if isinstance(met, dict) and not have_retrieval:
                met.setdefault("memory", {})
                met["memory"]["available"] = False
                met_path.write_text(json.dumps(met, indent=2))
        except (ValueError, OSError):
            pass


def _init_planning_state(dst: Path):
    """Write an FSM state already at PLANNING, iteration 1."""
    st = {
        "schema": "workflow-state/v1", "workflow_id": "TEST", "current_state": "PLANNING",
        "iteration": 1, "max_iterations": 3, "semantic_retry": 0, "max_validation_retries": 2,
        "reauthor_reruns": 0, "max_reauthor_reruns": 1, "transition_count": 1,
        "history": [], "agent_statuses": {"FEATURE_AUTHORING": "PASS"},
        "reliability": {}, "terminated": False, "verdict": None,
        "created_at": "t", "updated_at": "t",
    }
    (dst / "state" / "workflow-state.json").write_text(json.dumps(st, indent=2))


def _envelope(dst: Path, status: str):
    env = {"agent": "test-planner", "state": "PLANNING", "status": status, "iteration": 1,
           "artifacts": ["results/test-plan.json"],
           "evidence": [{"source": "self", "detail": "ok"}], "proposed_next_state": "CODING"}
    p = dst / "validation" / "test-planner-result.json"
    p.write_text(json.dumps(env))
    return p


def _advance(dst: Path, env_path: Path, env_extra: dict):
    e = dict(os.environ)
    e["MISSION_DIR"] = str(dst)
    e["REPO_ROOT"] = str(REPO)
    e.update(env_extra)
    return subprocess.run(
        [sys.executable, str(FSM), "--mission-dir", str(dst), "advance",
         "--from", "PLANNING", "--result", "validation/test-planner-result.json"],
        capture_output=True, text=True, env=e)


def _cur_state(dst: Path):
    return json.loads((dst / "state" / "workflow-state.json").read_text())["current_state"]


def main():
    global PASS, FAIL
    print("=== PLANNING->CODING gate-rerun FSM self-test ===")
    base = Path(tempfile.mkdtemp())
    stub = base / "stub.py"; stub.write_text(STUB)
    cf = base / "count.txt"

    # --- Case 1: valid plan + CONTINUE envelope, no CLI bound (UNAVAILABLE advisory) -> CODING
    d1 = base / "m1"; _mk_mission(d1); _init_planning_state(d1); _envelope(d1, "CONTINUE")
    r1 = _advance(d1, None, {"SEMANTIC_EVAL_CLI": ""})  # unbound -> UNAVAILABLE non-blocking
    _expect(r1.returncode == 0 and _cur_state(d1) == "CODING",
            "valid plan + CONTINUE -> advances to CODING", r1.stdout + r1.stderr)

    # --- Case 5: previously-valid plan transition remains valid (same as case 1, explicit).
    _expect(_cur_state(d1) == "CODING", "previously-valid plan -> transition remains valid")

    # --- Case 2: invalid plan + forged CONTINUE -> REJECT (no advance)
    d2 = base / "m2"; _mk_mission(d2); _init_planning_state(d2)
    bad = json.loads((d2 / "results/test-plan.json").read_text())
    # break a deterministic check: a mutating set on a wildcard MO (executability REJECT)
    bad["test_steps"].append({"step_id": "9.9", "action": "set NRCellDU=.*0001_11 cellBarred BARRED",
                              "expected_result": "x", "evidence": "y",
                              "mo_ref": "NRCellDU=.*0001_11"})
    (d2 / "results/test-plan.json").write_text(json.dumps(bad))
    _envelope(d2, "CONTINUE")
    r2 = _advance(d2, None, {"SEMANTIC_EVAL_CLI": ""})
    _expect(r2.returncode != 0 and _cur_state(d2) == "PLANNING",
            "invalid plan + forged CONTINUE -> REJECT, stays PLANNING", r2.stdout[-300:])

    # --- Case 3: confident semantic CONTRADICTED + forged CONTINUE -> REJECT
    d3 = base / "m3"; _mk_mission(d3); _init_planning_state(d3); _envelope(d3, "CONTINUE")
    r3 = _advance(d3, None, {"SEMANTIC_EVAL_CLI": f"{sys.executable} {stub}",
                             "SEMANTIC_EVAL_MODEL": "stub", "STUB_VERDICT": "CONTRADICTED",
                             "STUB_CONF": "0.95", "SEMANTIC_CONTRADICTION_THRESHOLD": "0.6",
                             "COUNT_FILE": str(cf)})
    _expect(r3.returncode != 0 and _cur_state(d3) == "PLANNING"
            and "plan-semantic" in (r3.stdout + r3.stderr),
            "confident CONTRADICTED + forged CONTINUE -> REJECT", r3.stdout[-300:])

    # --- Case 4: unchanged plan with a PRE-STAMPED bound CONSISTENT artifact -> no new model call
    d4 = base / "m4"; _mk_mission(d4); _init_planning_state(d4); _envelope(d4, "CONTINUE")
    # pre-stamp a bound CONSISTENT artifact matching the four current inputs
    sys.path.insert(0, str(HERE))
    import plan_semantic_evaluator as pse
    fmd = (d4 / "feature.md").read_text()
    req = (d4 / "validation/feature-requirements.json").read_text() if (d4 / "validation/feature-requirements.json").exists() else ""
    tg = (d4 / "TestGoal.md").read_text() if (d4 / "TestGoal.md").exists() else ""
    plan = (d4 / "results/test-plan.json").read_text()
    stamped = {"status": "EVALUATED", "semantic_verdict": "CONSISTENT", "confidence": 0.9,
               "dimension_findings": [{"dimension": "REQUIREMENT_COVERAGE", "status": "OK", "rationale": "ok"}],
               "evaluator_version": {"model": "stub"}, "evaluated_at": "t",
               "feature_md_sha256": pse.text_sha256(fmd), "requirements_sha256": pse.text_sha256(req),
               "test_goal_sha256": pse.text_sha256(tg), "plan_sha256": pse.text_sha256(plan)}
    (d4 / "results/plan-semantic-evaluation.json").write_text(json.dumps(stamped))
    cf.write_text("")
    r4 = _advance(d4, None, {"SEMANTIC_EVAL_CLI": f"{sys.executable} {stub}",
                             "SEMANTIC_EVAL_MODEL": "stub", "STUB_VERDICT": "CONSISTENT",
                             "COUNT_FILE": str(cf)})
    calls = len(cf.read_text()) if cf.exists() else 0
    _expect(r4.returncode == 0 and _cur_state(d4) == "CODING" and calls == 0,
            "unchanged plan (bound CONSISTENT) -> advance, NO new model call", f"rc={r4.returncode} calls={calls} {r4.stdout[-200:]}")

    # --- Case 6: STOP envelope -> not gate-blocked (routes to STOP)
    d5 = base / "m5"; _mk_mission(d5); _init_planning_state(d5)
    # even with a broken plan, STOP must not be gate-blocked
    bad5 = json.loads((d5 / "results/test-plan.json").read_text())
    bad5["test_steps"].append({"step_id": "9.9", "action": "set NRCellDU=.*x cellBarred BARRED",
                               "expected_result": "x", "evidence": "y", "mo_ref": "NRCellDU=.*x"})
    (d5 / "results/test-plan.json").write_text(json.dumps(bad5))
    _envelope(d5, "STOP")
    r5 = _advance(d5, None, {"SEMANTIC_EVAL_CLI": ""})
    _expect(r5.returncode == 0 and _cur_state(d5) == "STOP",
            "STOP envelope -> not gate-blocked, routes to STOP", r5.stdout[-200:])

    print(f"\n=== PLANNING gate-rerun FSM self-test: {PASS} passed, {FAIL} failed ===")
    shutil.rmtree(base, ignore_errors=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
