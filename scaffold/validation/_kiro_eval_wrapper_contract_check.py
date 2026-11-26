"""
Contract self-test for kiro_eval_wrapper.py (the Semantic Evaluator LLM backend)
and the UNAVAILABLE artifact contract.

Why this test exists
--------------------
A whole class of "evaluator failure" incidents were NOT content problems — they
were a broken evaluator INTERFACE: the model emits confidence loosely (90.0, a
"HIGH" band, "HIGH (94%)"), and an earlier wrapper passed those straight into a
schema that requires raw_confidence in [0,1], so a perfectly good evaluation was
rejected and (worse) degraded to MODEL_UNAVAILABLE as if the model were down.
That is a DETERMINISTIC engineering problem and must not consume repeated LLM
retries — so it is pinned here as a contract test, not left to a live run.

Covered contracts:
  1. _coerce_confidence normalizes 0-1 floats, 0-100 numbers, band strings, and
     mixed forms into [0,1]; invalid/unknown -> None (NEVER a fabricated value).
  2. _normalize() status/semantic_verdict are a FUNCTION of the substantive
     fields (score/threshold/hallucination), NOT the model's loose top-level
     `status` (a leaked "PASS" must not pass a shallow verdict).
  3. _last_json_object extracts the LAST balanced JSON object from chrome/prose.
  4. The normalized object validates against semantic-evaluator-output-schema.json
     (so a good evaluation is never wrongly degraded to UNAVAILABLE on schema).
  5. The shipped UNAVAILABLE example artifact satisfies the output schema and its
     invariants (an evaluator that could not run is a well-formed UNAVAILABLE,
     never a silent PASS).

Run:  python3 _kiro_eval_wrapper_contract_check.py   (exit 0 = all pass, 1 = fail)
"""
from __future__ import annotations

import importlib.util
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_SCAFFOLD = HERE.parent  # scaffold/
WRAPPER = REPO_SCAFFOLD / "kiro_eval_wrapper.py"
OUTPUT_SCHEMA = HERE / "semantic-evaluator-output-schema.json"
UNAVAILABLE_EXAMPLE = HERE / "semantic-evaluator-output.unavailable.example.json"

FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def _load_wrapper():
    spec = importlib.util.spec_from_file_location("kiro_eval_wrapper", WRAPPER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _approx(a, b, eps=1e-6) -> bool:
    return a is not None and b is not None and math.isclose(a, b, abs_tol=eps)


def test_coerce_confidence(w) -> None:
    c = w._coerce_confidence
    # 0-1 floats pass through
    _expect(_approx(c(0.9), 0.9), "_coerce_confidence(0.9) -> 0.9")
    _expect(_approx(c(0.0), 0.0), "_coerce_confidence(0.0) -> 0.0")
    _expect(_approx(c(1.0), 1.0), "_coerce_confidence(1.0) -> 1.0")
    # 0-100 numbers divided by 100 (the original bug: 90.0 must become 0.9)
    _expect(_approx(c(90), 0.9), "_coerce_confidence(90) -> 0.9")
    _expect(_approx(c(90.0), 0.9), "_coerce_confidence(90.0) -> 0.9")
    _expect(_approx(c(100), 1.0), "_coerce_confidence(100) -> 1.0 (clamped)")
    # band strings
    _expect(_approx(c("HIGH"), 0.9), "_coerce_confidence('HIGH') -> 0.9")
    _expect(_approx(c("VERY HIGH"), 0.95), "_coerce_confidence('VERY HIGH') -> 0.95")
    _expect(_approx(c("LOW"), 0.4), "_coerce_confidence('LOW') -> 0.4")
    # mixed forms: a leading/any number wins
    _expect(_approx(c("94%"), 0.94), "_coerce_confidence('94%') -> 0.94")
    _expect(_approx(c("HIGH (94%)"), 0.94), "_coerce_confidence('HIGH (94%)') -> 0.94")
    _expect(_approx(c("0.85"), 0.85), "_coerce_confidence('0.85') -> 0.85")
    # invalid/unknown -> None (never fabricate)
    _expect(c(None) is None, "_coerce_confidence(None) -> None")
    _expect(c(True) is None, "_coerce_confidence(True) (bool) -> None")
    _expect(c("gibberish") is None, "_coerce_confidence('gibberish') -> None")
    # all results in range
    for v in (0.9, 90, "HIGH", "94%", "HIGH (94%)", 150, "250%"):
        r = c(v)
        _expect(r is None or (0.0 <= r <= 1.0), f"_coerce_confidence({v!r}) in [0,1] or None (got {r})")


def test_last_json_object(w) -> None:
    f = w._last_json_object
    # prose + fence chrome around the real object
    text = 'thinking...\n```json\n{"a": 1}\n```\nFinal answer:\n{"status":"PASS","consistency_score":88}\n'
    obj = f(text)
    _expect(isinstance(obj, dict) and obj.get("consistency_score") == 88,
            "_last_json_object extracts the LAST balanced object")
    _expect(f("no json here") is None, "_last_json_object returns None when no object present")
    # braces inside strings must not confuse the balancer
    tricky = '{"note":"a } brace in a string","consistency_score":77}'
    obj2 = f(tricky)
    _expect(isinstance(obj2, dict) and obj2.get("consistency_score") == 77,
            "_last_json_object ignores braces inside strings")


def test_normalize_status_is_derived(w) -> None:
    n = w._normalize
    # A leaked top-level status=PASS must NOT make a shallow/inconsistent verdict pass.
    shallow = {
        "status": "PASS",  # leaked optimistic status — must be ignored
        "consistency_score": 10,
        "hallucination_risk": "HIGH",
        "raw_confidence": 90,
    }
    out = n(shallow)
    _expect(out["status"] == "CONTINUE",
            "_normalize ignores leaked status=PASS; low score + HIGH halluc -> CONTINUE")
    _expect(out["semantic_verdict"] == "INCONSISTENT",
            "_normalize derives INCONSISTENT from low score")
    _expect(_approx(out["raw_confidence"], 0.9),
            "_normalize coerces raw_confidence 90 -> 0.9")
    # A genuinely strong evaluation -> PASS/CONSISTENT.
    strong = {
        "consistency_score": 95,
        "hallucination_risk": "LOW",
        "semantic_verdict": "CONSISTENT",
        "raw_confidence": 0.9,
        "analyzer_verdict": "PASS",
        "verification_status": "RELIABLE",
    }
    out2 = n(strong)
    _expect(out2["status"] == "PASS", "_normalize strong evaluation -> PASS")
    _expect(out2["raw_confidence"] is not None and 0 <= out2["raw_confidence"] <= 1,
            "_normalize strong raw_confidence in [0,1]")
    _expect(out2["semantic_adjusted_confidence"] is not None
            and 0 <= out2["semantic_adjusted_confidence"] <= 1,
            "_normalize adjusted confidence in [0,1]")


def test_normalized_validates_against_schema(w) -> None:
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        _expect(False, "jsonschema not installed (pip install jsonschema) — cannot check schema")
        return
    schema = json.loads(OUTPUT_SCHEMA.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)
    # A model object with loose confidence (the bug trigger) must normalize to a
    # schema-valid artifact — NOT be rejected/degraded to UNAVAILABLE.
    model_obj = {
        "consistency_score": 88,
        "hallucination_risk": "LOW",
        "semantic_verdict": "CONSISTENT",
        "analyzer_verdict": "PASS",
        "verification_status": "RELIABLE",
        "iteration": 1,
        "raw_confidence": 90,  # 0-100 -> must become 0.9
        "rationale": "The cited trace lines support each claim and the final verdict.",
        "logical_chain": [
            {"claim_id": "C1", "claim": "The barred cell was not configured as an SCell",
             "mandatory": True, "evidence_refs": ["line 10"], "support": "SUPPORTED"}
        ],
    }
    normalized = w._normalize(model_obj)
    errs = sorted(validator.iter_errors(normalized), key=lambda e: list(e.path))
    _expect(not errs,
            "normalized loose-confidence object validates against the output schema "
            + ("" if not errs else f"(errors: {[e.message for e in errs][:3]})"))
    _expect(0.0 <= normalized["raw_confidence"] <= 1.0,
            "normalized raw_confidence is in [0,1] after a 0-100 input")

    # iteration is a REQUIRED integer>=1; a model that OMITS it must still produce
    # a schema-valid artifact (default to a valid integer), not a None that
    # degrades an otherwise-good evaluation to UNAVAILABLE.
    no_iter = dict(model_obj)
    no_iter.pop("iteration", None)
    n2 = w._normalize(no_iter)
    _expect(isinstance(n2["iteration"], int) and n2["iteration"] >= 1,
            f"_normalize defaults omitted iteration to a valid integer>=1 (got {n2['iteration']!r})")
    errs2 = sorted(validator.iter_errors(n2), key=lambda e: list(e.path))
    _expect(not errs2,
            "normalized object with OMITTED iteration still validates against the schema "
            + ("" if not errs2 else f"(errors: {[e.message for e in errs2][:3]})"))


def test_unavailable_artifact_contract() -> None:
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        _expect(False, "jsonschema not installed — cannot check UNAVAILABLE artifact")
        return
    if not UNAVAILABLE_EXAMPLE.exists():
        _expect(False, f"UNAVAILABLE example artifact missing: {UNAVAILABLE_EXAMPLE.name}")
        return
    schema = json.loads(OUTPUT_SCHEMA.read_text(encoding="utf-8"))
    art = json.loads(UNAVAILABLE_EXAMPLE.read_text(encoding="utf-8"))
    errs = sorted(Draft202012Validator(schema).iter_errors(art), key=lambda e: list(e.path))
    _expect(not errs,
            "UNAVAILABLE example satisfies the output schema "
            + ("" if not errs else f"(errors: {[e.message for e in errs][:3]})"))
    # Invariant: an UNAVAILABLE evaluator is NEVER a silent PASS.
    _expect(art.get("status") != "PASS",
            "UNAVAILABLE artifact status is not PASS (evaluator-down is never an accept)")


def main() -> int:
    if not WRAPPER.exists():
        print(f"FAIL wrapper not found: {WRAPPER}")
        return 1
    w = _load_wrapper()
    print("=== kiro_eval_wrapper contract tests ===")
    test_coerce_confidence(w)
    test_last_json_object(w)
    test_normalize_status_is_derived(w)
    test_normalized_validates_against_schema(w)
    test_unavailable_artifact_contract()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S):")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("ALL CONTRACT TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
