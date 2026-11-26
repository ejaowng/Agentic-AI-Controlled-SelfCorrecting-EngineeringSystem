#!/usr/bin/env python3
"""
Semantic Evaluator input/output validator (V5.0 — Semantic Evaluation Design Principle).

Role in the architecture
-------------------------
The Semantic Evaluator is a SECOND, independent semantic evidence check that runs AFTER the
deterministic Test Verifier and BEFORE the Confidence/Evidence/Semantic Gate. The existing
architecture already separates:

    Test Analyzer  -> interprets the log, forms the verdict + confidence + evidence (LLM)
    Test Verifier  -> deterministically checks the verdict is contract-complete + supported

V5.0 adds one more, orthogonal dimension:

    Semantic Evaluator -> independently challenges whether the REASONING actually connects the
                          observed evidence to the conclusion (evidence grounding, causal
                          consistency, objective alignment, contradiction, hallucination risk).

This validator is the DETERMINISTIC gate around that LLM evaluator (mirroring how
validate_test_verifier.py wraps the analysis). It does NOT itself judge reasoning quality — the LLM
evaluator supplies the assessment; this validator enforces that the assessment obeys the V5.0 hard
invariants and is internally + cross-consistent with the real Analyzer/Verifier artifacts:

  HARD INVARIANTS (enforced here):
    (1) analyzer_verdict is COPIED THROUGH unchanged from the real analyzer output. The evaluator can
        REDUCE trust in a PASS but NEVER creates a PASS or flips a FAIL to PASS.
    (2) No evidence -> no supported claim -> no semantic PASS. status=PASS requires
        consistency_score >= SEMANTIC_PASS_THRESHOLD, no unsupported MANDATORY claim, no contradiction,
        no missing required evidence, semantic_verdict=CONSISTENT, and analyzer_verdict=PASS +
        verification_status=RELIABLE.
    (3) raw_confidence is the Analyzer's ORIGINAL confidence, copied through and IMMUTABLE.
        semantic_adjusted_confidence is a SEPARATE derived metric == raw_confidence * consistency_score/100.
    (4) consistency_score == sum(dimensions); the 8 dimensions respect their per-dimension caps.
    (5) versioning (evaluator/rubric/prompt/model) is present so a score is traceable.
    (6) evaluator failure (status=UNAVAILABLE) must NOT invent a score: consistency_score/semantic_
        adjusted_confidence null, semantic_verdict=NOT_EVALUATED, hallucination_risk=UNKNOWN,
        failure_type set. The Gate then applies the deterministic fallback.

  INPUT gate (before evaluation):
    - analyzer + verifier + original_test_plan artifacts exist on disk, belong to this iteration,
      and the analyzer carries a verdict to evaluate.
    -> emits INPUT_VALID or INPUT_INVALID(reason)

  OUTPUT gate (after evaluation):
    -> emits PASS or REJECT(violations)

Usage
-----
  python3 validate_semantic_evaluator.py --input  semantic-evaluator-input.json  [--iteration 1]
  python3 validate_semantic_evaluator.py --output results/semantic-evaluation.json [--iteration 1] \
      [--analyzer results/test-analyzer-output.json] [--verifier results/test-verifier-output.json] \
      [--pass-threshold 70]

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
INPUT_SCHEMA = HERE / "semantic-evaluator-input-schema.json"
OUTPUT_SCHEMA = HERE / "semantic-evaluator-output-schema.json"

DEFAULT_PASS_THRESHOLD = 70

DIMENSION_CAPS = {
    "evidence_grounding": 20,
    "causal_consistency": 20,
    "objective_alignment": 15,
    "expected_actual_consistency": 15,
    "temporal_consistency": 10,
    "configuration_consistency": 10,
    "alternative_explanation": 5,
    "unsupported_claim_penalty": 5,
}
# "No evidence -> no semantic PASS": evidence_grounding must clear this floor for a semantic PASS.
EVIDENCE_GROUNDING_FLOOR = 10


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


def _load_ref(rel_or_path: str | None) -> tuple[dict | None, str | None]:
    if not rel_or_path:
        return None, None
    resolved = _resolve(rel_or_path)
    if not resolved.exists():
        return None, f"does not exist on disk -> {rel_or_path}"
    try:
        return _load_json(resolved), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"not readable/parseable -> {rel_or_path}: {exc}"


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path, iteration: int | None) -> tuple[str, list[str]]:
    data = _load_json(input_path)
    errors = _schema_errors(data, INPUT_SCHEMA)
    cur_iter = iteration if iteration is not None else data.get("iteration")

    # analyzer output: exists, iteration match, carries a verdict to evaluate
    ao = data.get("analyzer_output", {}) or {}
    ao_path = ao.get("path")
    if not ao_path:
        errors.append("[input] analyzer_output.path missing -> nothing to evaluate")
    else:
        resolved = _resolve(ao_path)
        if not resolved.exists():
            errors.append(f"[input] analyzer output does not exist on disk -> {ao_path}")
        elif not os.access(resolved, os.R_OK):
            errors.append(f"[input] analyzer output not readable -> {ao_path}")
        else:
            try:
                ao_disk = _load_json(resolved)
            except (OSError, json.JSONDecodeError) as exc:
                ao_disk = None
                errors.append(f"[input] analyzer output not parseable -> {ao_path}: {exc}")
            if ao_disk is not None:
                if cur_iter is not None and ao_disk.get("iteration") not in (None, cur_iter):
                    errors.append(f"[input] analyzer output iteration {ao_disk.get('iteration')} != current iteration {cur_iter}")
                if ao_disk.get("verdict") is None and ao_disk.get("status") is None:
                    errors.append("[input] analyzer output carries neither verdict nor status -> nothing to evaluate")

    # verifier output: exists
    vo = data.get("verifier_output", {}) or {}
    vo_path = vo.get("path")
    if not vo_path:
        errors.append("[input] verifier_output.path missing -> no reliability context")
    else:
        resolved = _resolve(vo_path)
        if not resolved.exists():
            errors.append(f"[input] verifier output does not exist on disk -> {vo_path}")

    # original test plan: exists (objective alignment against the ORIGINAL objective)
    op = data.get("original_test_plan", {}) or {}
    op_path = op.get("path")
    if not op_path:
        errors.append("[input] original_test_plan.path missing -> cannot check objective alignment")
    else:
        resolved = _resolve(op_path)
        if not resolved.exists():
            errors.append(f"[input] original test plan does not exist on disk -> {op_path}")

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def validate_output(
    output_path: Path,
    iteration: int | None,
    analyzer_arg: str | None,
    verifier_arg: str | None,
    pass_threshold: int,
) -> tuple[str, list[str]]:
    data = _load_json(output_path)
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    status = data.get("status")
    analyzer_verdict = data.get("analyzer_verdict")
    verification_status = data.get("verification_status")
    consistency = data.get("consistency_score")
    semantic_verdict = data.get("semantic_verdict")
    hallu = data.get("hallucination_risk")
    dims = data.get("dimensions", {}) or {}
    chain = data.get("logical_chain", []) or []
    unsupported = data.get("unsupported_claims", []) or []
    missing_ev = data.get("missing_evidence", []) or []
    contradicting = data.get("contradicting_evidence", []) or []
    raw_conf = data.get("raw_confidence")
    adj_conf = data.get("semantic_adjusted_confidence")

    cur_iter = iteration if iteration is not None else data.get("iteration")
    if cur_iter is not None and data.get("iteration") != cur_iter:
        errors.append(f"[semantic] output iteration {data.get('iteration')} != current iteration {cur_iter}")

    # --- (6) UNAVAILABLE: evaluator failure must NOT invent a score ---
    if status == "UNAVAILABLE":
        if consistency is not None:
            errors.append("[semantic] status=UNAVAILABLE but consistency_score is not null (must not invent a score on evaluator failure)")
        if adj_conf is not None:
            errors.append("[semantic] status=UNAVAILABLE but semantic_adjusted_confidence is not null")
        if semantic_verdict != "NOT_EVALUATED":
            errors.append("[semantic] status=UNAVAILABLE requires semantic_verdict=NOT_EVALUATED")
        if hallu != "UNKNOWN":
            errors.append("[semantic] status=UNAVAILABLE requires hallucination_risk=UNKNOWN")
        if not data.get("failure_type"):
            errors.append("[semantic] status=UNAVAILABLE requires a failure_type (LLM_UNAVAILABLE/TIMEOUT/...)")
        # In the UNAVAILABLE case we still cross-check verdict copy-through below, then return.

    # --- (1) analyzer_verdict copied through unchanged from the REAL analyzer output ---
    analyzer, a_err = _load_ref(analyzer_arg)
    analyzer_claims: set[str] = set()
    a_conf = None
    if analyzer_arg:
        if a_err:
            errors.append(f"[semantic] analyzer output {a_err}")
        elif analyzer is not None:
            a_verdict = analyzer.get("verdict")
            if a_verdict is not None and analyzer_verdict != a_verdict:
                errors.append(
                    f"[semantic] analyzer_verdict '{analyzer_verdict}' != real analyzer verdict '{a_verdict}' "
                    "(the evaluator must copy the verdict through; it can reduce trust in a PASS but never create/flip a verdict)"
                )
            analyzer_claims = {(c.get("claim") or "").strip() for c in (analyzer.get("claims") or []) if isinstance(c, dict)}
            conf_obj = analyzer.get("confidence") or {}
            # analyzer confidence may be numeric (metrics) or level+reason (analyzer output). We only
            # cross-check numeric raw_confidence when a numeric score is discoverable.
            if isinstance(conf_obj, dict) and isinstance(conf_obj.get("score"), (int, float)):
                a_conf = float(conf_obj["score"])

    # --- (3) raw_confidence immutable; semantic_adjusted_confidence is a SEPARATE derived metric ---
    if a_conf is not None and raw_conf is not None and abs(float(raw_conf) - a_conf) > 1e-9:
        errors.append(
            f"[semantic] raw_confidence ({raw_conf}) != real analyzer confidence ({a_conf}) "
            "(raw_confidence is immutable and copied through)"
        )
    if status != "UNAVAILABLE" and raw_conf is not None and consistency is not None:
        expected_adj = round(float(raw_conf) * float(consistency) / 100.0, 4)
        if adj_conf is None:
            errors.append("[semantic] semantic_adjusted_confidence is null but raw_confidence and consistency_score are present")
        elif abs(float(adj_conf) - expected_adj) > 1e-3:
            errors.append(
                f"[semantic] semantic_adjusted_confidence ({adj_conf}) != raw_confidence*consistency_score/100 "
                f"({expected_adj}); it is a derived operational metric, not a rewrite of raw_confidence"
            )

    # --- (4) consistency_score == sum(dimensions), dimension caps respected ---
    if status != "UNAVAILABLE":
        dim_sum = 0
        for key, cap in DIMENSION_CAPS.items():
            v = dims.get(key)
            if v is None:
                errors.append(f"[semantic] dimensions.{key} missing")
            else:
                if v > cap:
                    errors.append(f"[semantic] dimensions.{key} ({v}) exceeds cap {cap}")
                dim_sum += int(v)
        if consistency is not None and dim_sum != consistency:
            errors.append(
                f"[semantic] consistency_score ({consistency}) != sum of dimensions ({dim_sum}); "
                "the score must be a summary of the dimension audit trail, not a free-standing number"
            )

    # --- logical_chain / unsupported-claim coherence ---
    unsupported_ids = {u.get("claim_id") for u in unsupported}
    mandatory_unsupported = any(u.get("mandatory", True) for u in unsupported)
    for u in unsupported:
        cid = u.get("claim_id")
        row = next((c for c in chain if c.get("claim_id") == cid), None)
        if row is not None and row.get("support") == "SUPPORTED":
            errors.append(f"[semantic] claim {cid} is listed unsupported but logical_chain marks it SUPPORTED (contradiction)")
    # a NOT_SUPPORTED/NOT_PROVEN/CONTRADICTED chain row that is mandatory should surface as unsupported/contradiction
    for c in chain:
        if c.get("support") in ("NOT_SUPPORTED", "NOT_PROVEN") and c.get("mandatory", True):
            if c.get("claim_id") not in unsupported_ids:
                errors.append(
                    f"[semantic] logical_chain {c.get('claim_id')} is mandatory and {c.get('support')} "
                    "but is not recorded in unsupported_claims"
                )
        if c.get("support") == "SUPPORTED" and not (c.get("evidence_refs") or []):
            errors.append(f"[semantic] logical_chain {c.get('claim_id')} is SUPPORTED but cites no evidence_refs (no evidence -> not supported)")

    # --- hallucination_risk coherence ---
    if status != "UNAVAILABLE":
        if unsupported and hallu == "LOW":
            errors.append("[semantic] unsupported_claims present but hallucination_risk=LOW")
        eg = dims.get("evidence_grounding")
        if isinstance(eg, int) and eg < EVIDENCE_GROUNDING_FLOOR and hallu == "LOW":
            errors.append(f"[semantic] evidence_grounding {eg} below floor {EVIDENCE_GROUNDING_FLOOR} but hallucination_risk=LOW")

    # --- semantic_verdict coherence ---
    if status != "UNAVAILABLE":
        if contradicting and semantic_verdict != "INCONSISTENT":
            errors.append("[semantic] contradicting_evidence present but semantic_verdict != INCONSISTENT")
        if missing_ev and semantic_verdict == "CONSISTENT":
            errors.append("[semantic] missing_evidence present but semantic_verdict=CONSISTENT (no evidence -> not consistent)")

    # --- (2) No evidence -> no semantic PASS; status=PASS gate coherence ---
    if status == "PASS":
        if analyzer_verdict != "PASS":
            errors.append("[semantic] status=PASS requires analyzer_verdict=PASS (the evaluator never creates a PASS)")
        if verification_status != "RELIABLE":
            errors.append("[semantic] status=PASS requires verification_status=RELIABLE")
        if semantic_verdict != "CONSISTENT":
            errors.append("[semantic] status=PASS requires semantic_verdict=CONSISTENT")
        if mandatory_unsupported:
            errors.append("[semantic] status=PASS but a MANDATORY claim is unsupported (No evidence -> no semantic PASS)")
        if missing_ev:
            errors.append(f"[semantic] status=PASS but required evidence is missing: {missing_ev}")
        if contradicting:
            errors.append("[semantic] status=PASS but contradicting_evidence is present")
        if consistency is None or consistency < pass_threshold:
            errors.append(f"[semantic] status=PASS requires consistency_score >= SEMANTIC_PASS_THRESHOLD ({pass_threshold}); got {consistency}")

    # The evaluator must NEVER emit status=PASS for a non-PASS analyzer verdict (double-guard).
    if analyzer_verdict in ("FAIL", "INCONCLUSIVE") and status == "PASS":
        errors.append(f"[semantic] analyzer_verdict={analyzer_verdict} but status=PASS (the evaluator cannot convert a FAIL/INCONCLUSIVE into PASS)")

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
    ap = argparse.ArgumentParser(description="Validate Semantic Evaluator input and/or output (V5.0).")
    ap.add_argument("--input", type=Path, help="Path to semantic-evaluator-input.json")
    ap.add_argument("--output", type=Path, help="Path to the semantic evaluation output JSON")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--analyzer", type=str, help="Path to the real analyzer output for cross-checking.")
    ap.add_argument("--verifier", type=str, help="Path to the real verifier output for context.")
    ap.add_argument("--pass-threshold", type=int, default=DEFAULT_PASS_THRESHOLD,
                    help="SEMANTIC_PASS_THRESHOLD (orchestrator-owned; default 70).")
    args = ap.parse_args()

    if not args.input and not args.output:
        ap.error("provide --input and/or --output")

    ok = True
    try:
        if args.input:
            status, errs = validate_input(args.input, args.iteration)
            _report("INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(args.output, args.iteration, args.analyzer, args.verifier, args.pass_threshold)
            _report("OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
