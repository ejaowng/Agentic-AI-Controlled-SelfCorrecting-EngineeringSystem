#!/usr/bin/env python3
"""
semantic_eval_preflight.py — read-only Semantic Evaluator readiness preflight.

Purpose
-------
Before CODING / live activity, prove that the CONFIGURED evaluator can actually
return schema-valid output. It exercises the EXACT runtime path:
  * the configured wrapper (SEMANTIC_EVAL_CLI),
  * the configured model (SEMANTIC_EVAL_MODEL),
  * the same prompt route (semantic_evaluator._build_evaluator_prompt + the
    versioned prompt/rubric), and
  * the same output schema (semantic-evaluator-output-schema.json),
on a FIXED, minimal, self-contained probe. If the evaluator cannot return
schema-valid output, this exits non-zero with a precise diagnostic so the engine
stops before coding.

What it is NOT
--------------
  * NOT a fallback model, and NOT a semantic bypass. It never substitutes a score
    or changes routing.
  * It does not alter the runtime Semantic Evaluator, which KEEPS its bounded
    retries and fail-closed UNAVAILABLE behaviour. Availability can change after
    preflight; this only catches a BROKEN binding early.
  * Read-only: it writes no mission artifact (optionally a small results/
    diagnostic file), probes nothing on the node/UE, and mutates no state.

Usage
-----
  python3 semantic_eval_preflight.py --mission-dir "$MISSION_DIR"
Exit codes: 0 = evaluator returned schema-valid output on the probe;
            1 = evaluator unavailable / non-schema-valid output (fail closed);
            2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load_evaluator():
    """Import semantic_evaluator from the scaffold validation dir."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "semantic_evaluator", HERE / "semantic_evaluator.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


# A fixed, minimal, internally-consistent probe. It is feature-independent and
# static: a tiny analyzer/verifier/plan trio whose cited evidence trivially
# supports a single mandatory claim. A correctly-bound evaluator returns a
# schema-valid object for this; a broken binding cannot.
_PROBE_ANALYZER = {
    "status": "PASS",
    "verdict": "PASS",
    "iteration": 1,
    "confidence": {"level": "HIGH", "score": 0.9},
    "claims": [
        {
            "claim": "Probe condition established as declared.",
            "mandatory": True,
            "result": True,
            "evidence": [
                {"source": "probe", "location": "probe:1",
                 "observation": "declared condition observed as set"}
            ],
        }
    ],
}
_PROBE_VERIFIER = {"analyzer_verdict": "PASS", "verification_status": "RELIABLE",
                   "status": "PASS", "iteration": 1}
_PROBE_PLAN = {
    "status": "PASS", "test_plan_id": "PROBE_PLAN", "objective": "Readiness probe.",
    "pass_criteria": [{"criterion": "probe condition established", "evidence_source": "probe"}],
    "evidence_requirements": [{"evidence": "probe condition", "type": "log"}],
}


def run_preflight(mission_dir: Path, pass_threshold: int = 70) -> tuple[bool, str]:
    """Return (ok, message). ok=True only when the configured evaluator returns a
    schema-valid artifact for the fixed probe."""
    import tempfile

    ev = _load_evaluator()

    # Ensure the configured binding is loaded exactly as the runtime does (invoke_llm
    # loads SEMANTIC_EVAL_* from mission.env when not already exported).
    os.environ.setdefault("MISSION_DIR", str(mission_dir))

    # Materialize the fixed probe artifacts to real temp files AND embed their
    # contents, so the context honours BOTH backend contracts: a hosted/kiro model
    # reads the EMBEDDED artifacts (neutral CWD, cannot open files), while a local
    # path-reading CLI resolves the input's path pointers. The probe is therefore
    # self-contained and never depends on mission artifacts.
    with tempfile.TemporaryDirectory(prefix="semprobe_") as _tmp:
        tmp = Path(_tmp)
        a_path = tmp / "analyzer.json"
        v_path = tmp / "verifier.json"
        p_path = tmp / "plan.json"
        a_path.write_text(json.dumps(_PROBE_ANALYZER), encoding="utf-8")
        v_path.write_text(json.dumps(_PROBE_VERIFIER), encoding="utf-8")
        p_path.write_text(json.dumps(_PROBE_PLAN), encoding="utf-8")
        probe_input = {
            "iteration": 1,
            "analyzer_output": {"path": str(a_path)},
            "verifier_output": {"path": str(v_path)},
            "original_test_plan": {"path": str(p_path)},
        }
        context = {
            "input": probe_input,
            "artifacts": {
                "analyzer_output": _PROBE_ANALYZER,
                "verifier_output": _PROBE_VERIFIER,
                "original_test_plan": _PROBE_PLAN,
            },
            "prompt_path": str(ev.PROMPT),
            "rubric_path": str(ev.RUBRIC),
            "pass_threshold": pass_threshold,
        }
        try:
            artifact = ev.invoke_llm(context)
        except Exception as exc:  # noqa: BLE001 - any failure is a fail-closed preflight result
            return False, f"evaluator invocation failed: {exc}"

        # invoke_llm already validated against the output schema; re-affirm the core
        # shape so a future wrapper change cannot silently pass a non-conforming object.
        try:
            ev._validate_against_output_schema(artifact)
        except Exception as exc:  # noqa: BLE001
            return False, f"evaluator output failed schema validation: {exc}"

    status = artifact.get("status")
    if status not in ("PASS", "CONTINUE", "UNAVAILABLE"):
        return False, f"evaluator returned invalid status '{status}'"
    # A schema-valid PASS/CONTINUE proves the path works. A schema-valid UNAVAILABLE
    # means the evaluator ITSELF reported it cannot run (binding/transport problem) —
    # that is exactly the broken-binding case this preflight must catch.
    if status == "UNAVAILABLE":
        return False, ("evaluator returned a well-formed UNAVAILABLE on the probe "
                       f"(failure_type={artifact.get('failure_type')}): "
                       "the configured binding/model/transport is not ready")
    return True, f"evaluator ready (probe status={status})"


def main() -> int:
    ap = argparse.ArgumentParser(description="Read-only Semantic Evaluator readiness preflight.")
    ap.add_argument("--mission-dir", type=Path, required=True)
    ap.add_argument("--pass-threshold", type=int, default=70)
    ap.add_argument("--out", type=Path, default=None,
                    help="Optional diagnostic JSON to write (results/semantic-eval-preflight.json).")
    args = ap.parse_args()

    mission_dir = args.mission_dir.resolve()
    try:
        ok, msg = run_preflight(mission_dir, args.pass_threshold)
    except (OSError, ValueError) as exc:
        print(f"preflight IO/parse error: {exc}", file=sys.stderr)
        return 2

    result = {"ok": ok, "detail": msg}
    out = args.out or (mission_dir / "results" / "semantic-eval-preflight.json")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass  # diagnostic file is best-effort; the exit code is authoritative

    print(f"=== SEMANTIC EVAL PREFLIGHT: {'READY' if ok else 'NOT READY'} === {msg}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
