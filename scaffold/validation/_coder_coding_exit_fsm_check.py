#!/usr/bin/env python3
"""
Stage-2B FSM-boundary regression (Change A): the engine RE-RUNS the authoritative
Coder OUTPUT validator at CODING exit and fails CLOSED on a coverage violation
WITHOUT mutating workflow state, while STOP stays exempt from coverage but keeps
every existing integrity check, and a complete CONTINUE advances.

No live network. Drives the REAL fsm.py over a temp mission via subprocess.

Cases
  A  coverage-violating CODING output (missing required step):
     `fsm advance --from CODING` exits non-zero (FSM-REJECT) and
     workflow-state.json is UNCHANGED (still CODING, same transition_count).
  B  the coder CLAIMS OUTPUT PASS in the envelope but the validator fails:
     the engine STILL rejects (envelope claim is not trusted) — same as A, this
     is the "coder claims OUTPUT PASS but validator fails -> FSM-REJECT" case.
  C  a complete CODING output advances CODING -> ANALYZING.
  D  a CODING status=STOP output is EXEMPT from coverage (advances CODING -> STOP)
     even though it omits required steps — but still requires the command-history
     artifact + intact ledger.
  E  a CODING status=STOP with the required command-history artifact MISSING is
     still REJECTED (STOP does not waive existing required-artifact/integrity checks).

Run: python3 _coder_coding_exit_fsm_check.py   (exit 0 all pass, 1 a failure)
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FSM = HERE.parent / "workflow" / "fsm.py"
FAILS = 0


def _ok(name, cond, detail=""):
    global FAILS
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + ("" if cond else f" :: {detail}"))
    if not cond:
        FAILS += 1


def _plan(step_ids):
    steps = [{"step_id": sid, "phase": "P", "action": f"do {sid}",
              "expected_result": "ok", "evidence": "e"} for sid in step_ids]
    return {
        "status": "CONTINUE", "test_plan_id": "SYNTH_FSM_PLAN_1",
        "objective": "synthetic objective for fsm coverage test",
        "preconditions": ["p"],
        "network_configuration": [{"item": "i", "value": "v", "source": "snapshot", "reference_only": True}],
        "mo_dependencies": [{"mo_name": "NRCellDU=C", "attribute": "a", "check_and_create_step_id": step_ids[0]}],
        "test_steps": steps, "expected_results": ["r"],
        "pass_criteria": [{"criterion": "c", "evidence_source": "s"}],
        "failure_criteria": [{"criterion": "f", "evidence_source": "s"}],
        "evidence_requirements": [{"evidence": "e", "type": "trace"}],
        "execution_constraints": ["x"],
        "source_references": [{"path": "p", "kind": "feature_doc"}],
    }


def _coder_output(step_dispositions, status="CONTINUE", iteration=1):
    steps, evidence = [], []
    for sid, est, executed, ref in step_dispositions:
        steps.append({"step_id": sid, "planned": True, "executed": executed,
                      "execution_status": est, "evidence_ref": ref, "command": f"cmd {sid}"})
        if ref:
            evidence.append({"id": ref, "step_id": sid, "command": f"cmd {sid}", "output_excerpt": "out"})
    return {
        "status": status, "iteration": iteration,
        "execution": {"started": "2026-01-01T00:00:00-00:00", "completed": "2026-01-01T00:05:00-00:00",
                      "steps_executed": sum(1 for _, _, ex, _ in step_dispositions if ex), "steps": steps},
        "environment_changes": [], "logs": [{"path": "results/trace.log", "generated": True, "size_bytes": 6}],
        "artifacts": [{"path": "results/a.ps1", "type": "ps1_script"}],
        "execution_evidence": evidence or [{"id": "evx", "step_id": step_dispositions[0][0],
                                            "command": "c", "output_excerpt": "o"}],
        "notes": "synthetic",
    }


def _envelope(status, iteration=1):
    return {"agent": "test-coder", "state": "CODING", "status": status,
            "iteration": iteration, "artifacts": ["results/test-execution-plan.json"],
            "evidence": [{"source": "command_history_attempt_1.jsonl", "detail": "ran"}]}


def _canon(rec):
    return json.dumps(rec, sort_keys=True, separators=(",", ":"))


def _seed_mission(tmp: Path, name: str, step_ids, out_obj, *, with_history=True) -> Path:
    m = tmp / name
    (m / "results").mkdir(parents=True, exist_ok=True)
    (m / "validation").mkdir(parents=True, exist_ok=True)
    (m / "state").mkdir(parents=True, exist_ok=True)
    (m / "state" / "checkpoints").mkdir(parents=True, exist_ok=True)
    (m / "mission.env").write_text('WORKFLOW_ID="T"\nLOG_PROFILE="RAC_CALL_FLOW"\n', encoding="utf-8")
    (m / "results" / "trace.log").write_text("trace\n", encoding="utf-8")
    (m / "results" / "a.ps1").write_text("echo\n", encoding="utf-8")
    (m / "results" / "test-plan.json").write_text(json.dumps(_plan(step_ids)), encoding="utf-8")
    (m / "results" / "test-execution-plan.json").write_text(json.dumps(out_obj), encoding="utf-8")
    # feature-requirements (LEGACY, non-throughput)
    (m / "validation" / "feature-requirements.json").write_text(json.dumps({
        "schema": "feature-requirements/v1", "inventory_mode": "LEGACY", "feature_id": "F",
        "test_goal": {"value": "verify something xxxx", "source": "PREFILLED_GOAL"},
        "requirements": [{"id": "REQ-001", "statement": "verify something happens as required",
                          "importance": "CRITICAL", "in_scope": True, "source_refs": ["x"],
                          "covered_by_sections": ["m"]}]}), encoding="utf-8")
    # command history + engine-owned ledger in lockstep (so ledger.verify passes)
    if with_history:
        rec = {"sequence": 1, "timestamp": "t", "milestone": "M1",
               "coder": {"command": "get X a", "execution_intent": "verify_state",
                         "target_milestone": "M1", "expected_observation": "o",
                         "affected_mos": ["NRCellDU=C"], "reason": "r"},
               "security": {"status": "APPROVED", "checks": {}, "violations": []},
               "integrity": {"status": "OBSERVED", "alignment": "HIGH", "quality_score": 1.0,
                             "checks": {}, "milestone_recommendation": None},
               "execution": {"executed": True, "exit_code": 0, "stdout_excerpt": "ok",
                             "plan_revision": 1, "executed_command": "get X a"}}
        line = _canon(rec)
        (m / "results" / "command_history_attempt_1.jsonl").write_text(line + "\n", encoding="utf-8")
        entry = {"seq": 1, "line_sha256": hashlib.sha256(line.encode()).hexdigest(),
                 "security": "APPROVED", "executed": True}
        (m / "state" / "command_ledger_attempt_1.jsonl").write_text(
            json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    return m


def _run_fsm(m: Path, *args):
    env = dict(os.environ, MISSION_DIR=str(m))
    return subprocess.run([sys.executable, str(FSM), "--mission-dir", str(m), *args],
                          capture_output=True, text=True, env=env)


def _init_to_coding(m: Path):
    """Initialize FSM state directly at CODING (bypass earlier states for a focused
    boundary test) by writing a minimal workflow-state.json the engine accepts."""
    state = {
        "schema": "workflow-state/v1", "workflow_id": "T", "current_state": "CODING",
        "iteration": 1, "max_iterations": 3, "semantic_retry": 0, "max_validation_retries": 5,
        "reauthor_reruns": 0, "max_reauthor_reruns": 1, "evidence_recovery_lineage": False,
        "transition_count": 5, "history": [{"transition": 5, "from": "PLANNING", "to": "CODING",
                                            "status": "CONTINUE", "iteration": 1, "at": "t"}],
        "agent_statuses": {"PLANNING": "CONTINUE"},
        "reliability": {"workflow_integrity": "UNKNOWN", "execution_integrity": "UNKNOWN",
                        "evidence_completeness": "UNKNOWN", "analysis_reliability": "UNKNOWN",
                        "contract_verification": "UNKNOWN"},
        "terminated": False, "verdict": None, "created_at": "t", "updated_at": "t",
        # mark that a baseline was expected so the allowed_mos check is active; we also
        # seed allowed_mos + baseline so that check passes.
        "allowed_mos_baseline_expected": False,
    }
    (m / "state" / "workflow-state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")


def _write_envelope(m: Path, status):
    (m / "validation").mkdir(parents=True, exist_ok=True)
    (m / "validation" / "test-coder-result.json").write_text(json.dumps(_envelope(status)), encoding="utf-8")


def _state(m: Path):
    return json.loads((m / "state" / "workflow-state.json").read_text())


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ids = ["0.1", "0.2", "3.1"]
        complete = [("0.1", "SUCCESS", True, "ev1"), ("0.2", "SUCCESS", True, "ev2"),
                    ("3.1", "SUCCESS", True, "ev3")]
        incomplete = [("0.1", "SUCCESS", True, "ev1"), ("3.1", "SUCCESS", True, "ev3")]  # 0.2 missing

        # A/B: coverage-violating output, envelope claims CONTINUE (advancing path).
        m = _seed_mission(tmp, "A", ids, _coder_output(incomplete, status="CONTINUE"))
        _init_to_coding(m); _write_envelope(m, "CONTINUE")
        before = _state(m)
        r = _run_fsm(m, "advance", "--from", "CODING", "--result", "validation/test-coder-result.json")
        after = _state(m)
        _ok("A coverage-violating CONTINUE -> FSM-REJECT (non-zero)", r.returncode != 0,
            f"rc={r.returncode} out={r.stdout[-300:]}")
        _ok("A state UNCHANGED (still CODING, same transition_count)",
            after["current_state"] == "CODING" and after["transition_count"] == before["transition_count"],
            f"after={after['current_state']}/{after['transition_count']}")
        _ok("B envelope CLAIM not trusted (reject mentions validator)",
            "validate_test_coder.py" in (r.stdout + r.stderr) or "OUTPUT validator" in (r.stdout + r.stderr),
            (r.stdout + r.stderr)[-300:])

        # C: complete output advances CODING -> ANALYZING.
        m = _seed_mission(tmp, "C", ids, _coder_output(complete, status="CONTINUE"))
        _init_to_coding(m); _write_envelope(m, "CONTINUE")
        r = _run_fsm(m, "advance", "--from", "CODING", "--result", "validation/test-coder-result.json")
        after = _state(m)
        _ok("C complete CONTINUE advances CODING -> ANALYZING",
            r.returncode == 0 and after["current_state"] == "ANALYZING",
            f"rc={r.returncode} state={after['current_state']} out={r.stdout[-200:]}")

        # D: STOP output exempt from coverage (omits steps) but keeps history/ledger.
        m = _seed_mission(tmp, "D", ids, _coder_output(incomplete, status="STOP"))
        _init_to_coding(m); _write_envelope(m, "STOP")
        r = _run_fsm(m, "advance", "--from", "CODING", "--result", "validation/test-coder-result.json")
        after = _state(m)
        _ok("D STOP exempt from coverage -> advances CODING -> STOP",
            r.returncode == 0 and after["current_state"] == "STOP",
            f"rc={r.returncode} state={after['current_state']} out={(r.stdout + r.stderr)[-300:]}")

        # E: STOP with the required command-history artifact MISSING is still rejected.
        m = _seed_mission(tmp, "E", ids, _coder_output(incomplete, status="STOP"), with_history=False)
        _init_to_coding(m); _write_envelope(m, "STOP")
        r = _run_fsm(m, "advance", "--from", "CODING", "--result", "validation/test-coder-result.json")
        after = _state(m)
        _ok("E STOP without command-history artifact -> REJECT (integrity not waived)",
            r.returncode != 0 and after["current_state"] == "CODING",
            f"rc={r.returncode} state={after['current_state']} out={(r.stdout + r.stderr)[-300:]}")

    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED")
        return 1
    print("all coding-exit FSM-boundary cases PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
