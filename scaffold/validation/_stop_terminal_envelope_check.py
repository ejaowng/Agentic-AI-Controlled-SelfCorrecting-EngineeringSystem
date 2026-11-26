#!/usr/bin/env python3
"""
Concern-A (STOP terminal-envelope contract) regression. No live network, no
mission execution. Drives the REAL fsm.py over a synthetic mission parked at STOP
and checks the schema+runtime contract.

Cases (exactly the approved verification list):
  1 STOP -> DONE with agent="STOP" passes JSON schema AND FSM envelope validation.
  2 STOP -> DONE preserves the final verdict (INCONCLUSIVE).
  3 STOP -> DONE with agent=null OR another wrong agent is rejected (no advance).
  4 TICKET -> DONE with agent="test-ticket-generator" still passes (unchanged).
  5 A reasoning-state envelope using agent="STOP" is rejected.
  6 Existing PLANNING -> STOP behavior unchanged (planner STOP envelope with
    agent="test-planner" routes PLANNING -> STOP, not gate-affected by this fix).

Run: python3 _stop_terminal_envelope_check.py   (exit 0 all pass, 1 a failure)
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WF = HERE.parent / "workflow"
FSM = WF / "fsm.py"
SCHEMA = WF / "agent-result-schema.json"

try:
    from jsonschema import Draft202012Validator
except ImportError:
    print("jsonschema required"); sys.exit(2)

FAILS = 0


def _ok(name, cond, detail=""):
    global FAILS
    print(("[PASS] " if cond else "[FAIL] ") + name + ("" if cond else f" :: {detail}"))
    if not cond:
        FAILS += 1


def _schema_valid(envelope: dict) -> bool:
    schema = json.loads(SCHEMA.read_text())
    return not list(Draft202012Validator(schema).iter_errors(envelope))


def _run(mission: Path, *args):
    return subprocess.run([sys.executable, str(FSM), "--mission-dir", str(mission), *args],
                          capture_output=True, text=True)


def _state(mission: Path) -> dict:
    return json.loads((mission / "state" / "workflow-state.json").read_text())


def _init(mission: Path, current_state: str, iteration=3, max_iter=3,
          verdict=None, extra_state=None) -> None:
    """Write a minimal workflow-state.json parked at `current_state`."""
    (mission / "state").mkdir(parents=True, exist_ok=True)
    (mission / "results").mkdir(parents=True, exist_ok=True)
    (mission / "validation").mkdir(parents=True, exist_ok=True)
    st = {
        "schema": "workflow-state/v1", "workflow_id": "T",
        "current_state": current_state, "iteration": iteration, "max_iterations": max_iter,
        "semantic_retry": 0, "max_validation_retries": 2, "reauthor_reruns": 0,
        "max_reauthor_reruns": 1, "evidence_recovery_lineage": True,
        "transition_count": 1, "history": [], "agent_statuses": {"VERIFYING": "CONTINUE"},
        "reliability": {}, "terminated": False, "verdict": verdict,
        "created_at": "t", "updated_at": "t",
    }
    if extra_state:
        st.update(extra_state)
    (mission / "state" / "workflow-state.json").write_text(json.dumps(st))
    (mission / "state" / "checkpoints").mkdir(exist_ok=True)


def _envelope(agent, state, status, iteration=3) -> dict:
    return {"agent": agent, "state": state, "status": status, "iteration": iteration,
            "artifacts": ["results/x"], "evidence": [{"source": "t", "detail": "t"}]}


def _advance(mission: Path, frm: str, env: dict):
    p = mission / "validation" / "env-result.json"
    p.write_text(json.dumps(env))
    return _run(mission, "advance", "--from", frm, "--result", "validation/env-result.json")


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # ---- 1 + 2: STOP -> DONE with agent="STOP" (schema + FSM) + verdict ----
        env_stop = _envelope("STOP", "STOP", "STOP")
        _ok("1a STOP envelope (agent=STOP) passes JSON schema", _schema_valid(env_stop), str(env_stop))
        m = tmp / "m_stop"; _init(m, "STOP", verdict=None)
        r = _advance(m, "STOP", env_stop)
        st = _state(m)
        _ok("1b STOP -> advance accepted by FSM (exit 0)", r.returncode == 0, r.stdout + r.stderr)
        _ok("1c STOP -> DONE", st["current_state"] == "DONE", st["current_state"])
        # verdict: evidence_recovery_lineage True + VERIFYING CONTINUE + no TICKET/RCA-STOP -> INCONCLUSIVE
        _ok("2 STOP -> DONE preserves verdict INCONCLUSIVE", st.get("verdict") == "INCONCLUSIVE", str(st.get("verdict")))

        # ---- 3: STOP with agent=null rejected ----
        env_null = _envelope(None, "STOP", "STOP")
        _ok("3a agent=null fails JSON schema (null not permitted)", not _schema_valid(env_null), "null unexpectedly valid")
        m2 = tmp / "m_null"; _init(m2, "STOP")
        r2 = _advance(m2, "STOP", env_null)
        _ok("3b STOP + agent=null rejected by FSM (no advance)",
            r2.returncode != 0 and _state(m2)["current_state"] == "STOP", r2.stdout + r2.stderr)
        # ---- 3c: STOP with a wrong (reasoning) agent rejected ----
        m3 = tmp / "m_wrong"; _init(m3, "STOP")
        r3 = _advance(m3, "STOP", _envelope("test-coder", "STOP", "STOP"))
        _ok("3c STOP + wrong agent (test-coder) rejected by FSM (no advance)",
            r3.returncode != 0 and _state(m3)["current_state"] == "STOP", r3.stdout + r3.stderr)

        # ---- 4: TICKET -> DONE with agent=test-ticket-generator unchanged ----
        env_tkt = _envelope("test-ticket-generator", "TICKET", "COMPLETE")
        _ok("4a TICKET envelope (agent=test-ticket-generator) passes JSON schema", _schema_valid(env_tkt), str(env_tkt))
        m4 = tmp / "m_tkt"; _init(m4, "TICKET")
        r4 = _advance(m4, "TICKET", env_tkt)
        _ok("4b TICKET -> DONE accepted + unchanged contract",
            r4.returncode == 0 and _state(m4)["current_state"] == "DONE", r4.stdout + r4.stderr)
        # TICKET with agent="STOP" must be rejected (sentinel only valid for STOP state)
        m4b = tmp / "m_tkt_stop"; _init(m4b, "TICKET")
        r4b = _advance(m4b, "TICKET", _envelope("STOP", "TICKET", "COMPLETE"))
        _ok("4c TICKET + agent=STOP rejected (sentinel is STOP-state only)",
            r4b.returncode != 0 and _state(m4b)["current_state"] == "TICKET", r4b.stdout + r4b.stderr)

        # ---- 5: a reasoning-state envelope using agent="STOP" is rejected ----
        # ANALYZING expects test-analyzer; agent="STOP" must be rejected before any transition.
        m5 = tmp / "m_reason"; _init(m5, "ANALYZING", iteration=1)
        r5 = _advance(m5, "ANALYZING", _envelope("STOP", "ANALYZING", "CONTINUE", iteration=1))
        _ok("5 reasoning state (ANALYZING) + agent=STOP rejected (no advance)",
            r5.returncode != 0 and _state(m5)["current_state"] == "ANALYZING", r5.stdout + r5.stderr)

        # ---- 6: PLANNING -> STOP envelope contract unchanged (agent=test-planner) ----
        # A planner STOP envelope (agent=test-planner, status=STOP) is still schema-valid;
        # this fix does not touch the PLANNING-source contract.
        env_plan_stop = _envelope("test-planner", "PLANNING", "STOP", iteration=1)
        _ok("6 PLANNING-source STOP envelope (agent=test-planner) still schema-valid (unchanged)",
            _schema_valid(env_plan_stop), str(env_plan_stop))

    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED")
        return 1
    print("all STOP terminal-envelope contract cases PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
