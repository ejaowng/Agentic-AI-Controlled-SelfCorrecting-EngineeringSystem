#!/usr/bin/env python3
"""
Confidence / Evidence / Semantic Gate (V5.0) — deterministic routing decision.

Role in the architecture
-------------------------
This is the single deterministic place that COMBINES the already-produced signals into ONE routing
decision, sitting AFTER the Semantic Evaluation Validator:

    Test Analyzer  -> verdict + confidence + evidence            (LLM)
    Test Verifier  -> verification_status (reliability)          (deterministic)
    Semantic Eval. -> status + consistency_score (reasoning)     (LLM + deterministic gate)
    THIS Gate      -> route: ACCEPT_PASS / SEMANTIC_REVIEW / RCA / CONTINUE   (deterministic)

It does NOT re-parse the trace, re-judge reasoning, or invent a verdict. It reads the real artifacts on
disk (analyzer, verifier, semantic-evaluation, metrics) and applies the routing table from
validation/README.md -> "Semantic Evaluation Layer (V5.0) -> Routing".

HARD INVARIANTS (mirrored in confidence-evidence-semantic-gate-output-schema.json and asserted by
validate_confidence_evidence_semantic_gate.py):
  (1) feature_verdict == analyzer_verdict, COPIED THROUGH. The Gate decides ACCEPTANCE, never verdict.
  (2) route=ACCEPT_PASS requires ALL of: analyzer_verdict=PASS, verification_status=RELIABLE,
      semantic_status=PASS, consistency_score >= SEMANTIC_PASS_THRESHOLD, evidence_complete,
      confidence_score >= CONFIDENCE_THRESHOLD. Anything short -> never ACCEPT.
  (3) a FAIL is never converted to PASS; a RELIABLE FAIL -> RCA.
  (4) semantic_status=UNAVAILABLE is NEVER auto-trusted: a RELIABLE PASS with an unavailable evaluator
      -> CONTINUE while retries remain, RCA once attempts_exhausted. (deterministic fallback)
  (5) missing/malformed confidence or evidence -> pessimistic default (0 / false) + recorded in
      missing_metrics; a missing metric can only make the route MORE conservative, never ACCEPT.

Routing table
-------------
  analyzer  verifier      semantic                         route
  PASS      RELIABLE      PASS & score>=PASS_THR, ev+conf   ACCEPT_PASS      -> Report
  PASS      RELIABLE      PASS & score>=PASS_THR, !ev/!conf  SEMANTIC_REVIEW  -> CONTINUE
  PASS      RELIABLE      score in [REVIEW_THR, PASS_THR)   SEMANTIC_REVIEW  -> CONTINUE
  PASS      RELIABLE      score <  REVIEW_THR               RCA              (semantic reject)
  FAIL      RELIABLE      any                               RCA              (never flip)
  */*       UNRELIABLE    any                               CONTINUE         (re-enter loop)
  INCONCL.  INCONCLUSIVE  any                               RCA
  any       any           UNAVAILABLE                       CONTINUE (retries) / RCA (exhausted)

SEMANTIC_PASS_THRESHOLD (70), SEMANTIC_REVIEW_THRESHOLD (70), CONFIDENCE_THRESHOLD (0.70) are
orchestrator-owned INITIAL ENGINEERING thresholds, calibrated offline against the golden dataset — not
scientifically established constants.

Usage
-----
  python3 confidence_evidence_semantic_gate.py --input confidence-evidence-semantic-gate-input.json \
      --out results/gate-decision.json [--attempts-exhausted]

Exit codes: 0 = a decision artifact was written (ANY route), 2 = usage/IO error. The Gate is advisory
routing; the orchestrator acts on `route`. It never gates on its own exit code being non-zero.
"""
from __future__ import annotations

import argparse
import datetime as _dt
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

DEFAULTS = {
    "semantic_pass_threshold": 70,
    "semantic_review_threshold": 70,
    "confidence_threshold": 0.70,
}


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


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


def _read_ref(rel_or_path: str | None):
    """Return (data|None, error|None) for an artifact pointer."""
    if not rel_or_path:
        return None, "path missing"
    resolved = _resolve(rel_or_path)
    if not resolved.exists():
        return None, f"does not exist on disk -> {rel_or_path}"
    try:
        return _load_json(resolved), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"not readable/parseable -> {rel_or_path}: {exc}"


def decide(data: dict, attempts_exhausted: bool) -> dict:
    iteration = data.get("iteration")
    thr = dict(DEFAULTS)
    thr.update({k: v for k, v in (data.get("thresholds") or {}).items() if v is not None})
    pass_thr = thr["semantic_pass_threshold"]
    review_thr = thr["semantic_review_threshold"]
    conf_thr = thr["confidence_threshold"]

    missing: list[str] = []
    reasons: list[str] = []

    # --- read the real artifacts ---
    analyzer, a_err = _read_ref((data.get("analyzer_output") or {}).get("path"))
    verifier, v_err = _read_ref((data.get("verifier_output") or {}).get("path"))
    semantic, s_err = _read_ref((data.get("semantic_evaluation") or {}).get("path"))
    metrics, m_err = _read_ref((data.get("metrics") or {}).get("path")) if data.get("metrics") else (None, None)

    analyzer_verdict = (analyzer or {}).get("verdict") if analyzer else None
    if analyzer_verdict is None:
        missing.append("analyzer.verdict")
        reasons.append(f"analyzer verdict unavailable ({a_err or 'no verdict field'}); treating as INCONCLUSIVE (pessimistic)")
        analyzer_verdict = "INCONCLUSIVE"

    verification_status = (verifier or {}).get("verification_status") if verifier else None
    if verification_status is None:
        missing.append("verifier.verification_status")
        reasons.append(f"verifier status unavailable ({v_err or 'no verification_status field'}); treating as INCONCLUSIVE (pessimistic)")
        verification_status = "INCONCLUSIVE"

    if semantic is None:
        missing.append("semantic.status")
        reasons.append(f"semantic evaluation unreadable ({s_err}); treating as UNAVAILABLE (pessimistic)")
        semantic_status = "UNAVAILABLE"
        consistency = None
        semantic_verdict = "NOT_EVALUATED"
    else:
        semantic_status = semantic.get("status") or "UNAVAILABLE"
        consistency = semantic.get("consistency_score")
        semantic_verdict = semantic.get("semantic_verdict")
        if semantic_status != "UNAVAILABLE" and consistency is None:
            missing.append("semantic.consistency_score")
            reasons.append("semantic status is not UNAVAILABLE but consistency_score is null; treating semantic as UNAVAILABLE (pessimistic)")
            semantic_status = "UNAVAILABLE"

    # --- confidence + evidence (from metrics.json; pessimistic defaults) ---
    confidence_score = None
    evidence_complete = False
    if metrics is not None:
        an = metrics.get("analyzer") or {}
        cs = an.get("confidence_score")
        if isinstance(cs, (int, float)):
            confidence_score = float(cs)
        else:
            missing.append("analyzer.confidence_score")
        ec = an.get("evidence_complete")
        if isinstance(ec, bool):
            evidence_complete = ec
        else:
            missing.append("analyzer.evidence_complete")
    else:
        if m_err:
            reasons.append(f"metrics.json unreadable ({m_err}); confidence/evidence pessimistic")
        missing.append("analyzer.confidence_score")
        missing.append("analyzer.evidence_complete")

    conf_ok = confidence_score is not None and confidence_score >= conf_thr
    evidence_and_conf_note = (
        f"evidence_complete={evidence_complete}, confidence_score={confidence_score} "
        f"(threshold {conf_thr})"
    )

    # ------------------------------------------------------------------ #
    # Deterministic routing (order matters: fallback + never-flip first)
    # ------------------------------------------------------------------ #
    # (4) UNAVAILABLE semantic evaluation is never auto-trusted. Semantic
    # evaluation is a VALIDATION layer: an UNAVAILABLE evaluator is a validation
    # infrastructure gap, so it RETRIES the evaluator only (RETRY_SEMANTIC) within
    # the M validation-retry budget WITHOUT consuming an engineering iteration N
    # and WITHOUT re-running CODING. Once the M budget is exhausted it routes to
    # RCA (a RELIABLE PASS is never auto-trusted without semantic evidence).
    if semantic_status == "UNAVAILABLE":
        if attempts_exhausted:
            route = "RCA"
            reasons.append("semantic evaluator UNAVAILABLE and the validation-retry budget (M) is exhausted -> RCA (a RELIABLE PASS is never auto-trusted without semantic evidence; this never consumed an engineering iteration N)")
        else:
            route = "RETRY_SEMANTIC"
            reasons.append("semantic evaluator UNAVAILABLE and M validation-retries remain -> RETRY_SEMANTIC / re-run the evaluator only (no CODING, no engineering-iteration N consumed)")

    # (6) UNRELIABLE -> loop continues regardless of verdict.
    elif verification_status == "UNRELIABLE":
        route = "CONTINUE"
        reasons.append(f"verification_status=UNRELIABLE (analyzer_verdict={analyzer_verdict}) -> CONTINUE / collect evidence; a PASS is not accepted while unreliable")

    # (7) INCONCLUSIVE -> RCA / evidence collection.
    elif analyzer_verdict == "INCONCLUSIVE" or verification_status == "INCONCLUSIVE":
        route = "RCA"
        reasons.append(f"analyzer_verdict={analyzer_verdict} / verification_status={verification_status} inconclusive -> RCA / evidence collection")

    # (3)+(5) RELIABLE FAIL -> RCA; semantic never flips a FAIL.
    elif analyzer_verdict == "FAIL":  # verification_status == RELIABLE here
        route = "RCA"
        reasons.append("analyzer_verdict=FAIL with verification_status=RELIABLE -> RCA (semantic evaluation never converts FAIL into PASS)")

    # analyzer_verdict == PASS and verification_status == RELIABLE and semantic_status in {PASS,CONTINUE}
    else:
        if consistency is not None and consistency >= pass_thr and semantic_status == "PASS":
            if evidence_complete and conf_ok:
                # Semantic POSITIVE: routing follows the analyzer PASS + verifier
                # RELIABLE result (semantic adds no new verdict, only confirms trust).
                route = "ACCEPT_PASS"
                reasons.append(
                    f"PASS + RELIABLE + semantic PASS (consistency {consistency} >= {pass_thr}) + {evidence_and_conf_note} "
                    "-> ACCEPT_PASS -> Report (route follows analyzer+verifier; semantic positive)"
                )
            elif attempts_exhausted:
                route = "RCA"
                reasons.append(
                    f"PASS + RELIABLE + semantic PASS but evidence/confidence gate not cleared ({evidence_and_conf_note}) "
                    f"and the M validation-retry budget is exhausted -> RCA"
                )
            else:
                # Not yet positive (evidence/confidence not cleared): retry the
                # semantic validation only, bounded by M, never consuming N.
                route = "RETRY_SEMANTIC"
                reasons.append(
                    f"PASS + RELIABLE + semantic PASS (consistency {consistency} >= {pass_thr}) but evidence/confidence gate not cleared "
                    f"({evidence_and_conf_note}) -> RETRY_SEMANTIC (re-validate only; no engineering iteration N)"
                )
        elif consistency is not None and consistency >= review_thr:
            # Borderline (review band): a non-positive semantic result -> bounded
            # evaluator retry, then RCA. Never a CODING / engineering-iteration retry.
            if attempts_exhausted:
                route = "RCA"
                reasons.append(
                    f"PASS + RELIABLE but consistency {consistency} in review band [{review_thr}, {pass_thr}) "
                    f"and the M validation-retry budget is exhausted -> RCA"
                )
            else:
                route = "RETRY_SEMANTIC"
                reasons.append(
                    f"PASS + RELIABLE but consistency {consistency} in review band [{review_thr}, {pass_thr}) "
                    "-> RETRY_SEMANTIC (re-validate only; no engineering iteration N)"
                )
        else:
            # Genuine SEMANTIC REJECT (model ran, scored below the review threshold):
            # re-running the same evaluator on the same analyzer output cannot change
            # the result, so route to RCA DIRECTLY (no retry).
            route = "RCA"
            score_txt = consistency if consistency is not None else "null"
            reasons.append(
                f"PASS + RELIABLE but consistency {score_txt} < review threshold {review_thr} "
                "(SEMANTIC REJECT) -> RCA"
            )

    if missing:
        reasons.append(f"missing/pessimistic metrics applied (never favourable): {missing}")

    return {
        "route": route,
        "feature_verdict": analyzer_verdict,          # (1) copied through unchanged
        "iteration": iteration,
        "analyzer_verdict": analyzer_verdict,
        "verification_status": verification_status,
        "semantic_status": semantic_status,
        "consistency_score": consistency,
        "semantic_verdict": semantic_verdict,
        "evidence_complete": evidence_complete,
        "confidence_score": confidence_score,
        "thresholds": {
            "semantic_pass_threshold": pass_thr,
            "semantic_review_threshold": review_thr,
            "confidence_threshold": conf_thr,
        },
        "missing_metrics": missing,
        "reasons": reasons,
        "attempts_exhausted": attempts_exhausted,
        "computed_at": _now(),
        "notes": "Deterministic routing only. The Gate decides ACCEPTANCE of a PASS; it never creates or flips a feature verdict. Missing metrics are pessimistic and can only make the route more conservative.",
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic Confidence/Evidence/Semantic Gate (V5.0).")
    ap.add_argument("--input", type=Path, required=True, help="Path to confidence-evidence-semantic-gate-input.json")
    ap.add_argument("--out", type=Path, required=True, help="Path to write the gate decision JSON")
    ap.add_argument("--attempts-exhausted", action="store_true",
                    help="Set when the retry budget is spent (governs the UNAVAILABLE fallback branch). Overrides the input flag if given.")
    args = ap.parse_args()

    try:
        data = _load_json(args.input)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error reading input: {exc}", file=sys.stderr)
        return 2

    in_errs = _schema_errors(data, INPUT_SCHEMA)
    if in_errs:
        print("=== GATE INPUT: INVALID ===")
        for e in in_errs:
            print(f"  - {e}")
        return 2

    # attempts_exhausted precedence: explicit --attempts-exhausted flag OR the
    # input's attempts_exhausted OR, when the engine supplies the semantic
    # validation-attempt counters, derive it. M (max_validation_retries) is the
    # TOTAL number of semantic attempts (initial + retries); semantic_retry is the
    # number ALREADY made before this attempt. The current attempt is the
    # (semantic_retry + 1)-th, so the budget is exhausted when
    # (semantic_retry + 1) >= max_validation_retries.
    sr = data.get("semantic_retry")
    mvr = data.get("max_validation_retries")
    derived_exhausted = (isinstance(sr, int) and isinstance(mvr, int) and (sr + 1) >= mvr)
    attempts_exhausted = bool(args.attempts_exhausted or data.get("attempts_exhausted", False) or derived_exhausted)
    decision = decide(data, attempts_exhausted)
    out_errs = _schema_errors(decision, OUTPUT_SCHEMA)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as fh:
        json.dump(decision, fh, indent=2)
        fh.write("\n")

    print(f"=== CONFIDENCE/EVIDENCE/SEMANTIC GATE: {decision['route']} === -> {args.out}")
    print(f"  feature_verdict={decision['feature_verdict']} (copied through) "
          f"verification_status={decision['verification_status']} semantic_status={decision['semantic_status']} "
          f"consistency_score={decision['consistency_score']}")
    for r in decision["reasons"]:
        print(f"  - {r}")
    if out_errs:
        print("  [decision schema findings]")
        for e in out_errs:
            print(f"    - {e}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
