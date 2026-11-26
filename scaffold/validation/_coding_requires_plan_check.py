#!/usr/bin/env python3
"""
Stage-2C verification: adding results/test-plan.json to REQUIRED_ARTIFACTS["CODING"]
closes the missing-plan-at-CODING-exit gap via the EXISTING required-artifact
mechanism. No live network; drives the REAL fsm.py over throwaway temp missions.

Cases
  1  CODING exit, test-plan.json MISSING          -> FSM-REJECT, state unchanged.
  2  CODING exit, valid plan + complete execution -> advances CODING -> ANALYZING.
  3  CODING STOP, valid plan + intact history      -> advances CODING -> STOP.
  4  CODING STOP, test-plan.json MISSING           -> FSM-REJECT, state unchanged.
  5  CODING exit, valid plan but TAMPERED history  -> still REJECTED by ledger check
     (existing integrity not weakened by the new artifact requirement).
  6  RCA -> FIX_VALIDATION non-interference proxy: the new CODING requirement does
     NOT apply when LEAVING RCA/FIX_VALIDATION (only when leaving CODING). We assert
     REQUIRED_ARTIFACTS for RCA/FIX_VALIDATION are unchanged and contain no plan req.

Run: python3 _coding_requires_plan_check.py   (exit 0 all pass, 1 a failure)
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


def _canon(r):
    return json.dumps(r, sort_keys=True, separators=(",", ":"))


def _plan(step_ids):
    return {
        "status": "CONTINUE", "test_plan_id": "SYNTH_2C_PLAN",
        "objective": "synthetic objective for required-plan test",
        "preconditions": ["p"],
        "network_configuration": [{"item": "i", "value": "v", "source": "snapshot", "reference_only": True}],
        "mo_dependencies": [{"mo_name": "NRCellDU=C", "attribute": "a", "check_and_create_step_id": step_ids[0]}],
        "test_steps": [{"step_id": s, "phase": "P", "action": f"do {s}",
                        "expected_result": "ok", "evidence": "e"} for s in step_ids],
        "expected_results": ["r"], "pass_criteria": [{"criterion": "c", "evidence_source": "s"}],
        "failure_criteria": [{"criterion": "f", "evidence_source": "s"}],
        "evidence_requirements": [{"evidence": "e", "type": "trace"}],
        "execution_constraints": ["x"], "source_references": [{"path": "p", "kind": "feature_doc"}],
    }


def _coder_output(step_ids, status="CONTINUE"):
    steps = [{"step_id": s, "planned": True, "executed": True, "execution_status": "SUCCESS",
              "evidence_ref": f"ev-{s}", "command": f"cmd {s}"} for s in step_ids]
    ev = [{"id": f"ev-{s}", "step_id": s, "command": f"cmd {s}", "output_excerpt": "out"} for s in step_ids]
    return {"status": status, "iteration": 1,
            "execution": {"started": "2026-01-01T00:00:00-00:00", "completed": "2026-01-01T00:05:00-00:00",
                          "steps_executed": len(step_ids), "steps": steps},
            "environment_changes": [], "logs": [{"path": "results/trace.log", "generated": True, "size_bytes": 6}],
            "artifacts": [{"path": "results/a.ps1", "type": "ps1_script"}],
            "execution_evidence": ev, "notes": "n"}


def _seed(tmp, name, step_ids, out_obj, *, with_plan=True, with_history=True, tamper_history=False):
    m = tmp / name
    (m / "results").mkdir(parents=True, exist_ok=True)
    (m / "validation").mkdir(exist_ok=True)
    (m / "state" / "checkpoints").mkdir(parents=True, exist_ok=True)
    (m / "mission.env").write_text('WORKFLOW_ID="T"\nLOG_PROFILE="RAC_CALL_FLOW"\n')
    (m / "results" / "trace.log").write_text("t\n")
    (m / "results" / "a.ps1").write_text("e\n")
    if with_plan:
        (m / "results" / "test-plan.json").write_text(json.dumps(_plan(step_ids)))
    (m / "results" / "test-execution-plan.json").write_text(json.dumps(out_obj))
    (m / "validation" / "feature-requirements.json").write_text(json.dumps({
        "schema": "feature-requirements/v1", "inventory_mode": "LEGACY", "feature_id": "F",
        "test_goal": {"value": "verify something xxxx", "source": "PREFILLED_GOAL"},
        "requirements": [{"id": "REQ-001", "statement": "verify something happens as required",
                          "importance": "CRITICAL", "in_scope": True, "source_refs": ["x"],
                          "covered_by_sections": ["m"]}]}))
    if with_history:
        rec = {"sequence": 1, "timestamp": "t", "milestone": "M1",
               "coder": {"command": "get X a", "execution_intent": "verify_state", "target_milestone": "M1",
                         "expected_observation": "o", "affected_mos": ["NRCellDU=C"], "reason": "r"},
               "security": {"status": "APPROVED", "checks": {}, "violations": []},
               "integrity": {"status": "OBSERVED", "alignment": "HIGH", "quality_score": 1.0,
                             "checks": {}, "milestone_recommendation": None},
               "execution": {"executed": True, "exit_code": 0, "stdout_excerpt": "ok",
                             "plan_revision": 1, "executed_command": "get X a"}}
        line = _canon(rec)
        hist = line if not tamper_history else _canon({**rec, "security": {"status": "APPROVED", "checks": {}, "violations": ["tampered"]}})
        (m / "results" / "command_history_attempt_1.jsonl").write_text(hist + "\n")
        # ledger always records the ORIGINAL (untampered) hash
        (m / "state" / "command_ledger_attempt_1.jsonl").write_text(
            _canon({"seq": 1, "line_sha256": hashlib.sha256(line.encode()).hexdigest(),
                    "security": "APPROVED", "executed": True}) + "\n")
    state = {"schema": "workflow-state/v1", "workflow_id": "T", "current_state": "CODING", "iteration": 1,
             "max_iterations": 3, "semantic_retry": 0, "max_validation_retries": 5, "reauthor_reruns": 0,
             "max_reauthor_reruns": 1, "evidence_recovery_lineage": False, "transition_count": 5,
             "history": [{"transition": 5, "from": "PLANNING", "to": "CODING", "status": "CONTINUE",
                          "iteration": 1, "at": "t"}],
             "agent_statuses": {"PLANNING": "CONTINUE"},
             "reliability": {"workflow_integrity": "UNKNOWN", "execution_integrity": "UNKNOWN",
                             "evidence_completeness": "UNKNOWN", "analysis_reliability": "UNKNOWN",
                             "contract_verification": "UNKNOWN"},
             "terminated": False, "verdict": None, "created_at": "t", "updated_at": "t",
             "allowed_mos_baseline_expected": False}
    (m / "state" / "workflow-state.json").write_text(json.dumps(state, indent=2))
    env = {"agent": "test-coder", "state": "CODING", "status": out_obj["status"], "iteration": 1,
           "artifacts": ["results/test-execution-plan.json"], "evidence": [{"source": "h", "detail": "ran"}]}
    (m / "validation" / "test-coder-result.json").write_text(json.dumps(env))
    return m


def _advance(m):
    before = json.loads((m / "state" / "workflow-state.json").read_text())
    r = subprocess.run([sys.executable, str(FSM), "--mission-dir", str(m), "advance",
                        "--from", "CODING", "--result", "validation/test-coder-result.json"],
                       capture_output=True, text=True, env=dict(os.environ, MISSION_DIR=str(m)))
    after = json.loads((m / "state" / "workflow-state.json").read_text())
    return r, before, after


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ids = ["0.1", "0.2", "3.1"]

        # 1. missing plan -> REJECT, state unchanged
        m = _seed(tmp, "c1", ids, _coder_output(ids, "CONTINUE"), with_plan=False)
        r, b, a = _advance(m)
        _ok("1 missing test-plan.json -> FSM-REJECT",
            r.returncode != 0 and a["current_state"] == "CODING" and a["transition_count"] == b["transition_count"],
            f"rc={r.returncode} state={a['current_state']} tail={(r.stdout + r.stderr).strip().splitlines()[-1] if (r.stdout + r.stderr).strip() else ''}")
        _ok("1b reject names the missing plan artifact",
            "test-plan.json" in (r.stdout + r.stderr), (r.stdout + r.stderr)[-200:])

        # 2. valid plan + complete -> ANALYZING
        m = _seed(tmp, "c2", ids, _coder_output(ids, "CONTINUE"))
        r, b, a = _advance(m)
        _ok("2 valid plan + complete -> CODING->ANALYZING",
            r.returncode == 0 and a["current_state"] == "ANALYZING",
            f"rc={r.returncode} state={a['current_state']} out={(r.stdout + r.stderr)[-200:]}")

        # 3. STOP + valid plan + intact history -> STOP
        m = _seed(tmp, "c3", ids, _coder_output(ids, "STOP"))
        r, b, a = _advance(m)
        _ok("3 STOP + valid plan -> CODING->STOP",
            r.returncode == 0 and a["current_state"] == "STOP",
            f"rc={r.returncode} state={a['current_state']} out={(r.stdout + r.stderr)[-200:]}")

        # 4. STOP + missing plan -> REJECT, state unchanged
        m = _seed(tmp, "c4", ids, _coder_output(ids, "STOP"), with_plan=False)
        r, b, a = _advance(m)
        _ok("4 STOP + missing plan -> FSM-REJECT (plan not waived by STOP)",
            r.returncode != 0 and a["current_state"] == "CODING" and a["transition_count"] == b["transition_count"],
            f"rc={r.returncode} state={a['current_state']}")

        # 5. valid plan but tampered history -> still rejected by ledger integrity
        m = _seed(tmp, "c5", ids, _coder_output(ids, "CONTINUE"), tamper_history=True)
        r, b, a = _advance(m)
        _ok("5 tampered history -> REJECT (existing integrity intact)",
            r.returncode != 0 and a["current_state"] == "CODING"
            and ("ledger" in (r.stdout + r.stderr) or "integrity" in (r.stdout + r.stderr)),
            f"rc={r.returncode} tail={(r.stdout + r.stderr).strip().splitlines()[-1] if (r.stdout + r.stderr).strip() else ''}")

        # 6. non-interference: RCA / FIX_VALIDATION required artifacts unchanged (no plan req added)
        sys.path.insert(0, str(HERE.parent / "workflow"))
        import importlib.util
        spec = importlib.util.spec_from_file_location("fsm_mod", FSM)
        fsm_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fsm_mod)
        ra = fsm_mod.REQUIRED_ARTIFACTS
        _ok("6 CODING now requires test-plan.json + command history",
            "results/test-plan.json" in ra["CODING"]
            and "results/command_history_attempt_{iteration}.jsonl" in ra["CODING"],
            str(ra["CODING"]))
        _ok("6b RCA required artifacts unchanged (no plan requirement added)", ra["RCA"] == [], str(ra["RCA"]))
        _ok("6c FIX_VALIDATION required artifacts unchanged",
            ra["FIX_VALIDATION"] == ["results/fix-validator-output.json"], str(ra["FIX_VALIDATION"]))
        _ok("6d FIX_VALIDATION -> CODING transition rule unchanged",
            "CODING" in fsm_mod.ALLOWED_TRANSITIONS["FIX_VALIDATION"]
            and "CODING" in fsm_mod.ALLOWED_TRANSITIONS["RCA"], "routing intact")

    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED")
        return 1
    print("all Stage-2C required-plan cases PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
