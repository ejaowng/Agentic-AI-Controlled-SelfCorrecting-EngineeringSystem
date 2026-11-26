"""
Self-test for the FSM's SEMANTIC_EVALUATION routing (fsm.py) — covers the
VALIDATION-layer semantics introduced in V5.0:

  * ACCEPT_PASS                     -> REPORTING
  * RETRY_SEMANTIC                  -> SEMANTIC_EVALUATION self-loop, bounded by
                                       M = TOTAL semantic attempts (initial + retries),
                                       NEVER consuming an engineering iteration N
  * CONTINUE / SEMANTIC_REVIEW / RCA-> RCA (no self-loop; re-running the evaluator on an
                                       unreliable / rejected / reviewed analysis cannot help)

It also asserts that `fsm.py current` exposes semantic_retry / max_validation_retries while
in SEMANTIC_EVALUATION (so the Gate input can be populated deterministically), and that the
engineering iteration N is never incremented by the semantic layer.

This complements _gate_routing_check.py: that test covers the Gate's route DECISION; this
one covers the engine's STATE MAPPING of that route.

Run:  python3 _fsm_semantic_routing_check.py     (exit 0 = all pass, 1 = a failure)
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FSM = HERE.parent / "workflow" / "fsm.py"

# Placeholder artifacts every state needs to leave (content is not inspected by the FSM
# control-plane beyond existence/non-empty + the specific verdict fields it re-reads).
_PLACEHOLDERS = [
    "results/test-plan.md", "original_test_plan.json", "results/active_plan.json",
    "results/allowed_mos.json", "results/milestone_state.json",
    "results/test-execution-plan.json",
]
# results/semantic-evaluation.json is NO LONGER a placeholder: the hardened
# SEMANTIC_EVALUATION gate re-runs validate_semantic_evaluator.py over it, so it
# must be SCHEMA-COMPLETE. _setup() writes the shipped valid example instead.
_SEMANTIC_EVAL_EXAMPLE = HERE / "semantic-evaluator-output.example.json"
_GATE_DECISION_EXAMPLE = HERE / "confidence-evidence-semantic-gate-output.example.json"


def _run(mission: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["python3", str(FSM), "--mission-dir", str(mission), *args],
        capture_output=True, text=True,
    )


def _state(mission: Path) -> dict:
    return json.loads((mission / "state" / "workflow-state.json").read_text())


def _mk_envelope(mission: Path, agent: str, state: str, status: str) -> Path:
    it = _state(mission)["iteration"]
    p = mission / "validation" / f"{agent}-result.json"
    p.write_text(json.dumps({
        "agent": agent, "state": state, "status": status, "iteration": it,
        "artifacts": ["results/x"], "evidence": [{"source": "t", "detail": "t"}],
    }))
    return p


def _advance(mission: Path, frm: str, agent: str, state: str, status: str) -> str:
    _mk_envelope(mission, agent, state, status)
    r = _run(mission, "advance", "--from", frm,
             "--result", f"validation/{agent}-result.json")
    return (r.stdout + r.stderr).strip()


def _setup(tmp: Path, max_iter: int = 3, m: int = 2) -> Path:
    mission = tmp
    (mission / "results").mkdir(parents=True, exist_ok=True)
    (mission / "validation").mkdir(parents=True, exist_ok=True)
    (mission / "mission.env").write_text('WORKFLOW_ID="T"\n')
    _run(mission, "init", "--max-iterations", str(max_iter),
         "--max-validation-retries", str(m), "--workflow-id", "T")
    # TEST-ONLY FIXTURE (not a production path): `init` lands at the real
    # START_STATE "FEATURE_AUTHORING". Driving the full
    # FEATURE_AUTHORING -> PLANNING -> CODING -> ANALYZING -> VERIFYING chain would
    # re-run each intermediate deterministic OUTPUT/INPUT gate (feature-author
    # semantic gate, planner OUTPUT gate, analyzer INPUT gate) against realistic
    # artifacts — unrelated setup complexity that this routing unit-test does not
    # exercise. Per the Issue-1 directive ("if the real transition requires
    # unrelated setup complexity, use a clearly documented test-only fixture"),
    # we reposition the persisted state DIRECTLY to VERIFYING and then drive the
    # ONE real transition this check targets: VERIFYING -> SEMANTIC_EVALUATION.
    # The verifier output on disk (analyzer_verdict=PASS, verification_status=
    # RELIABLE, status=PASS) is what the VERIFYING gate re-reads to admit the PASS
    # into SEMANTIC_EVALUATION. This repairs a pre-existing stale setup (the harness
    # predated FEATURE_AUTHORING becoming the start state) and changes NO routing.
    for f in _PLACEHOLDERS:
        (mission / f).write_text("{}")
    # SCHEMA-COMPLETE semantic evaluator output (the hardened SEMANTIC_EVALUATION
    # gate re-runs validate_semantic_evaluator.py over it). Copy the shipped valid
    # example; it is route-independent (the FSM maps on gate-decision.route, set
    # per-case by _set_route). Changes NO routing.
    (mission / "results" / "semantic-evaluation.json").write_text(
        _SEMANTIC_EVAL_EXAMPLE.read_text())
    (mission / "results" / "command_history_attempt_1.jsonl").write_text('{"c":1}\n')
    (mission / "results" / "results.json").write_text(
        json.dumps({"verdict": "PASS", "status": "PASS"}))
    # SCHEMA-COMPLETE verifier output: VERIFYING -> SEMANTIC_EVALUATION now re-runs
    # the authoritative validate_test_verifier.py (the gate-bypass fix wired an
    # _enforce_output_gate re-run into cmd_advance). The previous minimal stub
    # ({analyzer_verdict, verification_status, status} only) no longer passes that
    # validator, so the harness must emit a full, valid PASS+RELIABLE verifier
    # artifact (empty verified/failed claims is accepted for a PASS+RELIABLE, as in
    # the sibling _fsm_evidence_recovery_check fixtures). This repairs a stale
    # fixture; it changes NO routing and keeps the test's intent (admit a genuine
    # PASS+RELIABLE into SEMANTIC_EVALUATION, then exercise the gate-route mapping).
    (mission / "results" / "test-verifier-output.json").write_text(json.dumps({
        "status": "PASS", "analyzer_verdict": "PASS", "verification_status": "RELIABLE",
        "iteration": 1, "verified_claims": [], "failed_claims": [],
        "evidence_validation": "PASS",
    }))
    _state_path = mission / "state" / "workflow-state.json"
    _st = json.loads(_state_path.read_text())
    _st["current_state"] = "VERIFYING"
    _state_path.write_text(json.dumps(_st, indent=2))
    # Real transition under test: VERIFYING (PASS+RELIABLE) -> SEMANTIC_EVALUATION.
    _advance(mission, "VERIFYING", "test-verifier", "VERIFYING", "PASS")
    return mission


def _set_route(mission: Path, route: str) -> None:
    """Write a SCHEMA-COMPLETE gate-decision with the route under test.

    The hardened SEMANTIC_EVALUATION gate re-runs
    validate_confidence_evidence_semantic_gate.py over results/gate-decision.json,
    so a bare {route, feature_verdict, analyzer_verdict} stub no longer validates.
    Start from the shipped valid ACCEPT_PASS example and set ONLY the route field.
    feature_verdict == analyzer_verdict == PASS is preserved (the example's values),
    which keeps the Gate's never-flip-a-verdict invariant satisfied and lets the
    'route=RCA + Analyzer PASS -> STOP' case exercise _read_gate_pass_not_accepted.
    This changes NO routing — only the route the FSM maps on."""
    g = json.loads(_GATE_DECISION_EXAMPLE.read_text())
    g["route"] = route
    (mission / "results" / "gate-decision.json").write_text(json.dumps(g))


FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        # --- Case 1: current exposes the counters while in SEMANTIC_EVALUATION ---
        m1 = _setup(Path(td) / "c1")
        cur = json.loads(_run(m1, "current").stdout)
        _expect(cur.get("current_state") == "SEMANTIC_EVALUATION", "reaches SEMANTIC_EVALUATION after VERIFYING PASS")
        _expect(cur.get("semantic_retry") == 0 and cur.get("max_validation_retries") == 2,
                "current exposes semantic_retry=0 / max_validation_retries=2")

        # --- Case 2: RETRY_SEMANTIC bounded by M=2 TOTAL attempts (1 self-loop then RCA), N unchanged ---
        _set_route(m1, "RETRY_SEMANTIC")
        _advance(m1, "SEMANTIC_EVALUATION", "test-semantic-evaluator", "SEMANTIC_EVALUATION", "CONTINUE")
        st = _state(m1)
        _expect(st["current_state"] == "SEMANTIC_EVALUATION" and st["semantic_retry"] == 1,
                "RETRY_SEMANTIC attempt 1 -> self-loop, semantic_retry=1")
        _expect(st["iteration"] == 1, "RETRY_SEMANTIC did NOT consume engineering iteration N")
        _advance(m1, "SEMANTIC_EVALUATION", "test-semantic-evaluator", "SEMANTIC_EVALUATION", "CONTINUE")
        st = _state(m1)
        _expect(st["current_state"] == "RCA", "RETRY_SEMANTIC attempt 2 (=M) -> RCA (total-attempt budget reached)")
        _expect(st["iteration"] == 1, "iteration N still 1 after exhausting semantic attempts")
        _expect(st["semantic_retry"] == 0, "semantic_retry reset to 0 on leaving SEMANTIC_EVALUATION")

        # --- Case 3: UNRELIABLE CONTINUE -> RCA (no self-loop) ---
        m3 = _setup(Path(td) / "c3")
        _set_route(m3, "CONTINUE")
        _advance(m3, "SEMANTIC_EVALUATION", "test-semantic-evaluator", "SEMANTIC_EVALUATION", "CONTINUE")
        _expect(_state(m3)["current_state"] == "RCA", "route=CONTINUE (UNRELIABLE) -> RCA, not self-loop")

        # --- Case 4: SEMANTIC_REVIEW -> RCA (no self-loop) ---
        m4 = _setup(Path(td) / "c4")
        _set_route(m4, "SEMANTIC_REVIEW")
        _advance(m4, "SEMANTIC_EVALUATION", "test-semantic-evaluator", "SEMANTIC_EVALUATION", "CONTINUE")
        _expect(_state(m4)["current_state"] == "RCA", "route=SEMANTIC_REVIEW -> RCA, not self-loop")

        # --- Case 5: explicit terminal RCA with an unaccepted Analyzer PASS -> STOP ---
        # CONTRACT CORRECTION (Issue 1): a RELIABLE Analyzer PASS that the semantic
        # layer could not ACCEPT (gate route=RCA: reject / review-exhausted /
        # UNAVAILABLE-exhausted) has no failure to root-cause, and RCA's INPUT gate
        # rejects a PASS. It now terminates at STOP (-> DONE -> verdict INCONCLUSIVE),
        # not RCA. This is the ONLY expectation changed for Issue 1; _set_route stamps
        # feature_verdict=analyzer_verdict=PASS, so this is the unaccepted-PASS case.
        m5 = _setup(Path(td) / "c5")
        _set_route(m5, "RCA")
        _advance(m5, "SEMANTIC_EVALUATION", "test-semantic-evaluator", "SEMANTIC_EVALUATION", "CONTINUE")
        _expect(_state(m5)["current_state"] == "STOP", "route=RCA + Analyzer PASS -> STOP (unaccepted PASS, Issue 1)")

        # --- Case 6: ACCEPT_PASS -> REPORTING ---
        m6 = _setup(Path(td) / "c6")
        _set_route(m6, "ACCEPT_PASS")
        _advance(m6, "SEMANTIC_EVALUATION", "test-semantic-evaluator", "SEMANTIC_EVALUATION", "PASS")
        _expect(_state(m6)["current_state"] == "REPORTING", "route=ACCEPT_PASS -> REPORTING")

    print()
    if FAILURES:
        print(f"=== {len(FAILURES)} FSM semantic-routing case(s) FAILED ===")
        return 1
    print("=== all FSM semantic-routing cases passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
