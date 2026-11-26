#!/usr/bin/env python3
"""
Confidence / Evidence / Semantic Gate — input/output validator (V5.0).

Role in the architecture
-------------------------
The Confidence/Evidence/Semantic Gate (confidence_evidence_semantic_gate.py) is the single
DETERMINISTIC place that combines the already-produced signals into ONE routing decision:

    Test Analyzer  -> verdict + confidence + evidence            (LLM)
    Test Verifier  -> verification_status (reliability)          (deterministic)
    Semantic Eval. -> status + consistency_score (reasoning)     (LLM + deterministic gate)
    THIS Gate      -> route: ACCEPT_PASS / SEMANTIC_REVIEW / RCA / CONTINUE   (deterministic)

This validator is the DETERMINISTIC check AROUND that gate (mirroring validate_semantic_evaluator.py
and validate_test_verifier.py). It does NOT recompute the route; it enforces that the gate's INPUT is
well-formed and that the gate's OUTPUT decision obeys the V5.0 HARD INVARIANTS and is internally
consistent with the fields it carries.

HARD INVARIANTS (enforced here, mirrored from the output schema + confidence_evidence_semantic_gate.py):
  (1) feature_verdict == analyzer_verdict (COPIED THROUGH). The Gate decides ACCEPTANCE, never verdict.
  (2) route=ACCEPT_PASS requires ALL of: analyzer_verdict=PASS, verification_status=RELIABLE,
      semantic_status=PASS, consistency_score >= semantic_pass_threshold, evidence_complete,
      confidence_score >= confidence_threshold.
  (3) a FAIL is never converted to PASS: analyzer_verdict in {FAIL,INCONCLUSIVE} => route != ACCEPT_PASS.
  (4) semantic_status=UNAVAILABLE is NEVER auto-trusted: route must be CONTINUE (retries remain) or RCA
      (attempts_exhausted) — never ACCEPT_PASS/SEMANTIC_REVIEW.
  (5) missing/pessimistic metrics (missing_metrics[]) can only make the route MORE conservative; a
      populated missing_metrics[] is never consistent with ACCEPT_PASS.
  (6) UNRELIABLE => route=CONTINUE (a PASS is not accepted while unreliable).

Usage
-----
  python3 validate_confidence_evidence_semantic_gate.py --input  confidence-evidence-semantic-gate-input.json [--iteration 1]
  python3 validate_confidence_evidence_semantic_gate.py --output results/gate-decision.json [--iteration 1] \
      [--pass-threshold 70] [--review-threshold 70] [--confidence-threshold 0.70]

Exit codes: 0 = all requested validations passed, 1 = at least one failed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    print("ERROR: jsonschema is required (pip install jsonschema).", file=sys.stderr)
    sys.exit(2)

HERE = Path(__file__).resolve().parent
MISSION_DIR = Path(os.environ["MISSION_DIR"]).resolve() if os.environ.get("MISSION_DIR") else HERE.parent
INPUT_SCHEMA = HERE / "confidence-evidence-semantic-gate-input-schema.json"
OUTPUT_SCHEMA = HERE / "confidence-evidence-semantic-gate-output-schema.json"


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _schema_errors(instance: dict, schema_path: Path) -> list[str]:
    schema = _load_json(schema_path)
    validator = Draft202012Validator(schema)
    out = []
    for err in sorted(validator.iter_errors(instance), key=lambda e: list(e.path)):
        loc = "/".join(str(p) for p in err.path) or "<root>"
        out.append(f"[schema] {loc}: {err.message}")
    return out


def _resolve(rel: str) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else (MISSION_DIR / rel).resolve()


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path, iteration: int | None) -> tuple[str, list[str]]:
    data = _load_json(input_path)
    errors = _schema_errors(data, INPUT_SCHEMA)
    cur_iter = iteration if iteration is not None else data.get("iteration")

    # the three mandatory artifact pointers must exist on disk
    for key in ("analyzer_output", "verifier_output", "semantic_evaluation"):
        ref = (data.get(key) or {}).get("path")
        if not ref:
            errors.append(f"[input] {key}.path missing")
            continue
        resolved = _resolve(ref)
        if not resolved.exists():
            errors.append(f"[input] {key} does not exist on disk -> {ref}")
        elif not os.access(resolved, os.R_OK):
            errors.append(f"[input] {key} not readable -> {ref}")

    # optional metrics pointer: if given, must exist (else pessimistic default is applied by the gate)
    metrics_ref = (data.get("metrics") or {}).get("path")
    if metrics_ref and not _resolve(metrics_ref).exists():
        errors.append(f"[input] metrics pointer given but does not exist on disk -> {metrics_ref}")

    if cur_iter is not None and data.get("iteration") not in (None, cur_iter):
        errors.append(f"[input] input iteration {data.get('iteration')} != current iteration {cur_iter}")

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def validate_output(
    output_path: Path,
    iteration: int | None,
    pass_threshold: int,
    review_threshold: int,
    confidence_threshold: float,
) -> tuple[str, list[str]]:
    data = _load_json(output_path)
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    route = data.get("route")
    feature_verdict = data.get("feature_verdict")
    analyzer_verdict = data.get("analyzer_verdict")
    verification_status = data.get("verification_status")
    semantic_status = data.get("semantic_status")
    consistency = data.get("consistency_score")
    evidence_complete = data.get("evidence_complete")
    confidence_score = data.get("confidence_score")
    missing = data.get("missing_metrics", []) or []
    attempts_exhausted = bool(data.get("attempts_exhausted", False))
    thr = data.get("thresholds", {}) or {}

    cur_iter = iteration if iteration is not None else data.get("iteration")
    if cur_iter is not None and data.get("iteration") != cur_iter:
        errors.append(f"[gate] output iteration {data.get('iteration')} != current iteration {cur_iter}")

    # effective thresholds: prefer the echoed thresholds in the artifact, else the CLI/defaults
    eff_pass = thr.get("semantic_pass_threshold", pass_threshold)
    eff_review = thr.get("semantic_review_threshold", review_threshold)
    eff_conf = thr.get("confidence_threshold", confidence_threshold)

    # (1) feature_verdict copied through unchanged from analyzer_verdict
    if feature_verdict != analyzer_verdict:
        errors.append(
            f"[gate] feature_verdict '{feature_verdict}' != analyzer_verdict '{analyzer_verdict}' "
            "(the Gate copies the verdict through; it decides ACCEPTANCE, never the verdict)"
        )

    # (3) a FAIL/INCONCLUSIVE is never accepted as PASS
    if analyzer_verdict in ("FAIL", "INCONCLUSIVE") and route == "ACCEPT_PASS":
        errors.append(f"[gate] analyzer_verdict={analyzer_verdict} but route=ACCEPT_PASS (a FAIL/INCONCLUSIVE is never converted to an accepted PASS)")

    # (6) UNRELIABLE => CONTINUE
    if verification_status == "UNRELIABLE" and route != "CONTINUE":
        errors.append(f"[gate] verification_status=UNRELIABLE but route={route} (an unreliable result re-enters the loop as CONTINUE; a PASS is not accepted)")

    # (4) UNAVAILABLE semantic evaluation is never auto-trusted
    if semantic_status == "UNAVAILABLE":
        if route in ("ACCEPT_PASS", "SEMANTIC_REVIEW"):
            errors.append(f"[gate] semantic_status=UNAVAILABLE but route={route} (an unavailable evaluator is never auto-trusted; CONTINUE while retries remain, RCA once exhausted)")
        if attempts_exhausted and route == "CONTINUE":
            errors.append("[gate] semantic_status=UNAVAILABLE and attempts_exhausted but route=CONTINUE (once retries are exhausted an unavailable evaluator routes to RCA)")
        if (not attempts_exhausted) and route == "RCA":
            # permissible only if some other reason forces RCA; flag softly via consistency check below
            pass
        if consistency is not None:
            errors.append("[gate] semantic_status=UNAVAILABLE but consistency_score is not null (an unavailable evaluator never carries a score)")

    # (2)+(5) ACCEPT_PASS preconditions — ALL must hold, and no pessimistic missing metric may be present
    if route == "ACCEPT_PASS":
        if analyzer_verdict != "PASS":
            errors.append("[gate] route=ACCEPT_PASS requires analyzer_verdict=PASS")
        if verification_status != "RELIABLE":
            errors.append("[gate] route=ACCEPT_PASS requires verification_status=RELIABLE")
        if semantic_status != "PASS":
            errors.append("[gate] route=ACCEPT_PASS requires semantic_status=PASS")
        if consistency is None or consistency < eff_pass:
            errors.append(f"[gate] route=ACCEPT_PASS requires consistency_score >= semantic_pass_threshold ({eff_pass}); got {consistency}")
        if evidence_complete is not True:
            errors.append("[gate] route=ACCEPT_PASS requires evidence_complete=true (No evidence -> no PASS acceptance)")
        if confidence_score is None or confidence_score < eff_conf:
            errors.append(f"[gate] route=ACCEPT_PASS requires confidence_score >= confidence_threshold ({eff_conf}); got {confidence_score}")
        if missing:
            errors.append(f"[gate] route=ACCEPT_PASS but missing_metrics is non-empty {missing} (a pessimistic/missing metric can only make the route more conservative, never ACCEPT)")

    # SEMANTIC_REVIEW coherence: only a RELIABLE PASS with an available evaluator can be in review
    if route == "SEMANTIC_REVIEW":
        if not (analyzer_verdict == "PASS" and verification_status == "RELIABLE"):
            errors.append(f"[gate] route=SEMANTIC_REVIEW requires analyzer_verdict=PASS + verification_status=RELIABLE; got {analyzer_verdict}/{verification_status}")
        if semantic_status == "UNAVAILABLE":
            errors.append("[gate] route=SEMANTIC_REVIEW is invalid for an UNAVAILABLE evaluator (use the deterministic fallback: CONTINUE/RCA)")

    if errors:
        return "REJECT", errors
    return "PASS", []


# --------------------------------------------------------------------------- #
def _report(title: str, status: str, errors: list[str]) -> None:
    print(f"=== {title}: {status} ===")
    if errors:
        for e in errors:
            print(f"  - {e}")
    else:
        print("  (no violations)")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate the Confidence/Evidence/Semantic Gate input and/or output (V5.0).")
    ap.add_argument("--input", type=Path, help="Path to confidence-evidence-semantic-gate-input.json")
    ap.add_argument("--output", type=Path, help="Path to the gate decision JSON (results/gate-decision.json)")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--pass-threshold", type=int, default=70, help="SEMANTIC_PASS_THRESHOLD fallback (orchestrator-owned; default 70).")
    ap.add_argument("--review-threshold", type=int, default=70, help="SEMANTIC_REVIEW_THRESHOLD fallback (default 70).")
    ap.add_argument("--confidence-threshold", type=float, default=0.70, help="CONFIDENCE_THRESHOLD fallback (default 0.70).")
    args = ap.parse_args()

    if not args.input and not args.output:
        ap.error("provide --input and/or --output")

    ok = True
    try:
        if args.input:
            status, errs = validate_input(args.input, args.iteration)
            _report("GATE INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(
                args.output, args.iteration,
                args.pass_threshold, args.review_threshold, args.confidence_threshold,
            )
            _report("GATE OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
