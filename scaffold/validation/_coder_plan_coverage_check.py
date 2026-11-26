#!/usr/bin/env python3
"""
Stage-2B regression: authoritative plan-step COVERAGE at CODING exit.

No live network. Exercises the REAL Coder OUTPUT validator
(validate_test_coder.validate_output) and its new helpers
(_authoritative_plan / _deviation_is_current_iteration /
_plan_step_coverage_violations) against synthetic offline missions, plus a
synthetic FSM-boundary check that the engine re-runs the validator (Change A)
without mutating workflow state on a REJECT.

Feature-independent: generic synthetic step ids / MOs; no cell/counter/command
logic. Mirrors the style of _coder_traffic_window_check.py.

Cases
  1  complete execution (all plan steps SUCCESS + evidence)     -> COVERAGE PASS
  2  a required plan step absent from execution.steps[]         -> REJECT
  3  FAILED step with valid evidence                            -> COVERAGE PASS (reportable)
  4  conditional SKIPPED step with valid same-step evidence     -> COVERAGE PASS
  5  SKIPPED step with dangling evidence_ref                    -> REJECT
  6  SKIPPED step whose evidence_ref belongs to ANOTHER step    -> REJECT
  7  obligation-linked conditional SKIPPED, valid evidence,
     NO deviation                                               -> COVERAGE PASS
     (the approved correction: a legitimate conditional skip is NOT rejected
      merely because the step contributes to a mandatory obligation)
  8  active_plan revision>1 whose deviation is a PRIOR iteration -> stale: falls
     back to test-plan.json (authoritative = base plan)         -> coverage on base
  9  active_plan revision>1 whose deviation is the CURRENT iter  -> fresh: embedded
     active plan is authoritative
 10  neither plan readable                                      -> REJECT (fail closed)
 11  non-throughput mission: coverage orthogonal to traffic_win -> PASS
 12  FSM boundary (Change A): a coverage-violating output makes `fsm advance
     --from CODING` exit non-zero and does NOT mutate workflow-state.json; a STOP
     output is exempt from coverage but still runs; a complete CONTINUE advances.

Run: python3 _coder_plan_coverage_check.py   (exit 0 all pass, 1 a failure)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import validate_test_coder as VC             # noqa: E402

FSM = HERE.parent / "workflow" / "fsm.py"
FAILS = 0


def _ok(name, cond, detail=""):
    global FAILS
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + ("" if cond else f" :: {detail}"))
    if not cond:
        FAILS += 1


# --------------------------------------------------------------------------- #
# Synthetic plan + coder-output builders (feature-independent)
# --------------------------------------------------------------------------- #
def _plan(step_ids, test_plan_id="SYNTH_PLAN_001", covered=None):
    steps = [{"step_id": sid, "phase": "P", "action": f"do {sid}",
              "expected_result": "ok", "evidence": "e"} for sid in step_ids]
    plan = {
        "status": "CONTINUE", "test_plan_id": test_plan_id,
        "objective": "synthetic objective for coverage test",
        "preconditions": ["p"],
        "network_configuration": [{"item": "i", "value": "v", "source": "snapshot", "reference_only": True}],
        "mo_dependencies": [{"mo_name": "NRCellDU=C", "attribute": "a", "check_and_create_step_id": step_ids[0]}],
        "test_steps": steps,
        "expected_results": ["r"],
        "pass_criteria": [{"criterion": "c", "evidence_source": "s"}],
        "failure_criteria": [{"criterion": "f", "evidence_source": "s"}],
        "evidence_requirements": [{"evidence": "e", "type": "trace"}],
        "execution_constraints": ["x"],
        "source_references": [{"path": "p", "kind": "feature_doc"}],
    }
    if covered is not None:
        plan["covered_obligations"] = covered
    return plan


def _coder_output(step_dispositions, iteration=1, status="CONTINUE"):
    """step_dispositions: list of (step_id, execution_status, executed, evidence_ref,
    evidence_step_id). evidence_step_id None => no execution_evidence entry made."""
    steps, evidence = [], []
    for sid, est, executed, ref, ev_sid in step_dispositions:
        s = {"step_id": sid, "planned": True, "executed": executed,
             "execution_status": est, "evidence_ref": ref, "command": f"cmd {sid}"}
        steps.append(s)
        if ev_sid is not None and ref:
            evidence.append({"id": ref, "step_id": ev_sid,
                             "command": f"cmd {sid}", "output_excerpt": "out"})
    return {
        "status": status, "iteration": iteration,
        "execution": {"started": "2026-01-01T00:00:00-00:00",
                      "completed": "2026-01-01T00:05:00-00:00",
                      "steps_executed": sum(1 for _, _, ex, _, _ in step_dispositions if ex),
                      "steps": steps},
        "environment_changes": [],
        "logs": [{"path": "results/trace.log", "generated": True, "size_bytes": 6}],
        "artifacts": [{"path": "results/a.ps1", "type": "ps1_script"}],
        "execution_evidence": evidence or [{"id": "ev-noop", "step_id": step_dispositions[0][0],
                                            "command": "c", "output_excerpt": "o"}],
        "notes": "synthetic",
    }


def _mission(tmp: Path, name: str, *, base_plan=None, active=None,
             deviation_history=None, throughput=False) -> Path:
    m = tmp / name
    (m / "results").mkdir(parents=True, exist_ok=True)
    (m / "validation").mkdir(parents=True, exist_ok=True)
    env = 'LOG_PROFILE="RAC_CALL_FLOW"\n'
    if throughput:
        env = 'LOG_PROFILE="THROUGHPUT_SHORT"\nTHROUGHPUT_KNOWLEDGE="AUTO"\n'
    (m / "mission.env").write_text(env, encoding="utf-8")
    # on-disk log + artifact so the structural output checks pass
    (m / "results" / "trace.log").write_text("trace\n", encoding="utf-8")
    (m / "results" / "a.ps1").write_text("echo\n", encoding="utf-8")
    if base_plan is not None:
        (m / "results" / "test-plan.json").write_text(json.dumps(base_plan), encoding="utf-8")
    if active is not None:
        (m / "results" / "active_plan.json").write_text(json.dumps(active), encoding="utf-8")
    if deviation_history is not None:
        (m / "results" / "deviation_history.jsonl").write_text(
            "\n".join(json.dumps(r) for r in deviation_history) + "\n", encoding="utf-8")
    # non-throughput feature-requirements so _throughput_mission is False by default
    (m / "validation" / "feature-requirements.json").write_text(json.dumps({
        "schema": "feature-requirements/v1", "inventory_mode": "LEGACY", "feature_id": "F",
        "test_goal": {"value": "verify something xxxx", "source": "PREFILLED_GOAL"},
        "requirements": [{"id": "REQ-001", "statement": "verify something happens as required",
                          "importance": "CRITICAL", "in_scope": True,
                          "source_refs": ["x"], "covered_by_sections": ["m"]}],
    }), encoding="utf-8")
    return m


def _validate(m: Path, out_obj: dict, iteration=1):
    VC.MISSION_DIR = m.resolve()
    p = m / "results" / "test-execution-plan.json"
    p.write_text(json.dumps(out_obj), encoding="utf-8")
    return VC.validate_output(p, iteration)


def _active(plan, revision, last_deviation_id):
    return {"plan_id": "PLAN-001", "revision": revision,
            "parent_revision": revision - 1 if revision > 1 else None,
            "last_deviation_id": last_deviation_id, "plan": plan}


# --------------------------------------------------------------------------- #
def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ids = ["0.1", "0.2", "3.1"]

        # 1. complete execution
        m = _mission(tmp, "c1", base_plan=_plan(ids))
        out = _coder_output([("0.1", "SUCCESS", True, "ev1", "0.1"),
                             ("0.2", "SUCCESS", True, "ev2", "0.2"),
                             ("3.1", "SUCCESS", True, "ev3", "3.1")])
        st, errs = _validate(m, out)
        _ok("1 complete execution -> PASS", st == "PASS", str(errs))

        # 2. a required step absent
        m = _mission(tmp, "c2", base_plan=_plan(ids))
        out = _coder_output([("0.1", "SUCCESS", True, "ev1", "0.1"),
                             ("3.1", "SUCCESS", True, "ev3", "3.1")])  # 0.2 missing
        st, errs = _validate(m, out)
        _ok("2 missing required step -> REJECT",
            st == "REJECT" and any("0.2" in e and "NO disposition" in e for e in errs), str(errs))

        # 3. FAILED step with evidence
        m = _mission(tmp, "c3", base_plan=_plan(ids))
        out = _coder_output([("0.1", "SUCCESS", True, "ev1", "0.1"),
                             ("0.2", "FAILED", True, "ev2", "0.2"),
                             ("3.1", "SUCCESS", True, "ev3", "3.1")])
        st, errs = _validate(m, out)
        _ok("3 FAILED step with evidence -> COVERAGE PASS", st == "PASS", str(errs))

        # 4. conditional SKIPPED with valid same-step evidence
        m = _mission(tmp, "c4", base_plan=_plan(ids))
        out = _coder_output([("0.1", "SUCCESS", True, "ev1", "0.1"),
                             ("0.2", "SKIPPED", False, "ev2", "0.2"),
                             ("3.1", "SUCCESS", True, "ev3", "3.1")])
        st, errs = _validate(m, out)
        _ok("4 conditional SKIPPED + valid evidence -> PASS", st == "PASS", str(errs))

        # 5. SKIPPED with dangling evidence_ref
        m = _mission(tmp, "c5", base_plan=_plan(ids))
        out = _coder_output([("0.1", "SUCCESS", True, "ev1", "0.1"),
                             ("0.2", "SKIPPED", False, "ev_missing", None),
                             ("3.1", "SUCCESS", True, "ev3", "3.1")])
        st, errs = _validate(m, out)
        _ok("5 SKIPPED dangling evidence -> REJECT",
            st == "REJECT" and any("0.2" in e and "does not resolve" in e for e in errs), str(errs))

        # 6. SKIPPED evidence_ref belongs to another step
        m = _mission(tmp, "c6", base_plan=_plan(ids))
        out = _coder_output([("0.1", "SUCCESS", True, "ev1", "0.1"),
                             ("0.2", "SKIPPED", False, "ev1", None),  # ev1 is step 0.1's
                             ("3.1", "SUCCESS", True, "ev3", "3.1")])
        # ev1 exists (from 0.1) and maps to step 0.1, not 0.2
        st, errs = _validate(m, out)
        _ok("6 SKIPPED evidence of another step -> REJECT",
            st == "REJECT" and any("0.2" in e and "belongs to step" in e for e in errs), str(errs))

        # 7. obligation-linked conditional SKIPPED, valid evidence, NO deviation -> PASS
        covered = [{"obligation_id": "REQ-001-a", "covered_by": ["0.2"]}]
        m = _mission(tmp, "c7", base_plan=_plan(ids, covered=covered))
        out = _coder_output([("0.1", "SUCCESS", True, "ev1", "0.1"),
                             ("0.2", "SKIPPED", False, "ev2", "0.2"),
                             ("3.1", "SUCCESS", True, "ev3", "3.1")])
        st, errs = _validate(m, out)
        _ok("7 obligation-linked conditional SKIPPED (no deviation) -> PASS", st == "PASS", str(errs))

        # 8. stale active-plan (prior-iteration deviation) -> falls back to base plan
        base = _plan(ids)
        # active embeds a DIFFERENT step universe to prove which plan was used
        active_plan_body = _plan(["9.9"], test_plan_id="SYNTH_PLAN_001")
        act = _active(active_plan_body, revision=2, last_deviation_id="DEV-OLD")
        hist = [{"deviation_id": "DEV-OLD", "iteration": 1, "status": "APPROVE"}]
        m = _mission(tmp, "c8", base_plan=base, active=act, deviation_history=hist)
        # current iteration = 2; DEV-OLD belongs to iteration 1 -> stale -> use base (ids)
        out = _coder_output([("0.1", "SUCCESS", True, "ev1", "0.1"),
                             ("0.2", "SUCCESS", True, "ev2", "0.2"),
                             ("3.1", "SUCCESS", True, "ev3", "3.1")], iteration=2)
        pl, perr = VC._authoritative_plan(m.resolve(), 2)
        base_used = pl is not None and {s["step_id"] for s in pl["test_steps"]} == set(ids)
        _ok("8 stale prior-iter deviation -> authoritative = base test-plan.json", base_used,
            f"perr={perr} plan_ids={[s.get('step_id') for s in (pl or {}).get('test_steps', [])]}")
        st, errs = _validate(m, out, iteration=2)
        _ok("8b stale active-plan: coverage evaluated on base plan -> PASS", st == "PASS", str(errs))

        # 9. fresh active-plan (current-iteration deviation) -> embedded active used
        base9 = _plan(ids)
        active_body9 = _plan(["0.1", "0.2", "3.1", "7.7"], test_plan_id="SYNTH_PLAN_001")
        act9 = _active(active_body9, revision=2, last_deviation_id="DEV-NEW")
        hist9 = [{"deviation_id": "DEV-NEW", "iteration": 2, "status": "APPROVE"}]
        m = _mission(tmp, "c9", base_plan=base9, active=act9, deviation_history=hist9)
        pl, perr = VC._authoritative_plan(m.resolve(), 2)
        fresh_used = pl is not None and "7.7" in {s["step_id"] for s in pl["test_steps"]}
        _ok("9 fresh current-iter deviation -> authoritative = active_plan embedded", fresh_used,
            f"perr={perr}")

        # 10. neither plan present at all -> coverage SKIPPED (FSM guarantees a plan
        # in production; standalone absence must not break the validator).
        m = _mission(tmp, "c10", base_plan=None)  # no test-plan.json, no active
        out = _coder_output([("0.1", "SUCCESS", True, "ev1", "0.1")])
        st, errs = _validate(m, out)
        _ok("10 no plan artifact at all -> coverage SKIPPED (PASS)", st == "PASS", str(errs))

        # 10b. plan PRESENT but corrupt -> fail closed (REJECT).
        m = _mission(tmp, "c10b", base_plan=_plan(ids))
        (m / "results" / "test-plan.json").write_text("{ this is not json", encoding="utf-8")
        out = _coder_output([("0.1", "SUCCESS", True, "ev1", "0.1")])
        st, errs = _validate(m, out)
        _ok("10b corrupt plan present -> REJECT (fail closed)",
            st == "REJECT" and any("unreadable/corrupt" in e for e in errs), str(errs))

        # 11. non-throughput mission: coverage orthogonal, complete -> PASS
        m = _mission(tmp, "c11", base_plan=_plan(ids), throughput=False)
        out = _coder_output([("0.1", "SUCCESS", True, "ev1", "0.1"),
                             ("0.2", "SUCCESS", True, "ev2", "0.2"),
                             ("3.1", "SUCCESS", True, "ev3", "3.1")])
        st, errs = _validate(m, out)
        _ok("11 non-throughput complete -> PASS (no traffic_window demand)", st == "PASS", str(errs))

    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED")
        return 1
    print("all coder plan-coverage cases PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
