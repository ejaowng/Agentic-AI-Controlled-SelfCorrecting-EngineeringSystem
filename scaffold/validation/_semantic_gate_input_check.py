"""
Self-test for generate_semantic_gate_input.py — asserts the LIVE semantic
validation-attempt counters flow end-to-end:

    workflow-state.json (semantic_retry, max_validation_retries)
        -> generate_semantic_gate_input.py
        -> confidence-evidence-semantic-gate-input.json (attempts_exhausted derived)
        -> confidence_evidence_semantic_gate.py route

Closes the "last hop" gap: previously the counters were held in state and exposed
by `fsm.py current`, but nothing wrote them into the gate input, so the gate could
not decide termination on its own. This test proves the generator fills them in and
the gate routes RETRY_SEMANTIC while attempts remain and RCA on the final attempt,
with M treated as TOTAL attempts ((semantic_retry + 1) >= M).

Run:  python3 _semantic_gate_input_check.py     (exit 0 = all pass, 1 = a failure)
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
GEN = HERE / "generate_semantic_gate_input.py"
GATE = HERE / "confidence_evidence_semantic_gate.py"
INPUT_SCHEMA = HERE / "confidence-evidence-semantic-gate-input-schema.json"

FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def _setup(d: Path, semantic_retry, max_val) -> None:
    (d / "state").mkdir(parents=True, exist_ok=True)
    (d / "results").mkdir(parents=True, exist_ok=True)
    (d / "validation").mkdir(parents=True, exist_ok=True)
    (d / "mission.env").write_text('WORKFLOW_ID="T"\n')
    (d / "results" / "test-analyzer-output.json").write_text(json.dumps({"verdict": "PASS", "status": "PASS"}))
    (d / "results" / "test-verifier-output.json").write_text(
        json.dumps({"analyzer_verdict": "PASS", "verification_status": "RELIABLE", "status": "PASS"}))
    # UNAVAILABLE semantic => the exact UNAVAILABLE-fallback scenario the counters govern.
    (d / "results" / "semantic-evaluation.json").write_text(
        json.dumps({"status": "UNAVAILABLE", "consistency_score": None, "semantic_verdict": "NOT_EVALUATED"}))
    (d / "results" / "metrics.json").write_text(
        json.dumps({"analyzer": {"confidence_score": 0.9, "evidence_complete": True}}))
    state = {"iteration": 1, "current_state": "SEMANTIC_EVALUATION"}
    if semantic_retry is not None:
        state["semantic_retry"] = semantic_retry
    if max_val is not None:
        state["max_validation_retries"] = max_val
    (d / "state" / "workflow-state.json").write_text(json.dumps(state))


def _gen(d: Path) -> dict:
    subprocess.run(["python3", str(GEN), "--mission-dir", str(d), "--iteration", "1"],
                   capture_output=True, text=True, check=False)
    return json.loads((d / "validation" / "confidence-evidence-semantic-gate-input.json").read_text())


def _route(d: Path) -> str:
    subprocess.run(["python3", str(GATE),
                    "--input", str(d / "validation" / "confidence-evidence-semantic-gate-input.json"),
                    "--out", str(d / "results" / "gate-decision.json")],
                   capture_output=True, text=True, check=False)
    return json.loads((d / "results" / "gate-decision.json").read_text()).get("route")


def _schema_ok(manifest: dict) -> bool:
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return True  # jsonschema absent: skip (the generator's own shape is covered elsewhere)
    schema = json.loads(INPUT_SCHEMA.read_text())
    return not list(Draft202012Validator(schema).iter_errors(manifest))


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # M=2 total attempts. Attempt 1 (semantic_retry=0): budget remains -> RETRY_SEMANTIC.
        d1 = base / "a1"; _setup(d1, 0, 2)
        m1 = _gen(d1)
        _expect(m1.get("semantic_retry") == 0 and m1.get("max_validation_retries") == 2,
                "counters copied from workflow-state.json (sr=0, M=2)")
        _expect(m1.get("attempts_exhausted") is False, "derived attempts_exhausted=False on attempt 1")
        _expect(_schema_ok(m1), "generated manifest validates against the input schema")
        _expect(_route(d1) == "RETRY_SEMANTIC", "gate routes RETRY_SEMANTIC while attempts remain")

        # Attempt 2 (semantic_retry=1) = the final attempt under M=2 -> exhausted -> RCA.
        d2 = base / "a2"; _setup(d2, 1, 2)
        m2 = _gen(d2)
        _expect(m2.get("attempts_exhausted") is True, "derived attempts_exhausted=True on final attempt (sr+1 >= M)")
        _expect(_route(d2) == "RCA", "gate routes RCA once the M total-attempt budget is spent")

        # M=3: attempt 2 (semantic_retry=1) still has budget -> RETRY_SEMANTIC.
        d3 = base / "a3"; _setup(d3, 1, 3)
        m3 = _gen(d3)
        _expect(m3.get("attempts_exhausted") is False, "M=3: attempt 2 not yet exhausted")
        _expect(_route(d3) == "RETRY_SEMANTIC", "M=3: gate still RETRY_SEMANTIC on attempt 2")

        # Fail-safe: no counters in state -> omitted + attempts_exhausted=False, no crash.
        d4 = base / "a4"; _setup(d4, None, None)
        m4 = _gen(d4)
        _expect("semantic_retry" not in m4 and m4.get("attempts_exhausted") is False,
                "fail-safe: missing counters -> omitted, attempts_exhausted=False")

    print()
    if FAILURES:
        print(f"=== {len(FAILURES)} semantic-gate-input case(s) FAILED ===")
        return 1
    print("=== all semantic-gate-input cases passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
