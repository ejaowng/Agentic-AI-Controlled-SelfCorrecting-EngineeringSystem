#!/usr/bin/env python3
"""
Deterministic populator for the `feature_author_eval` metrics block
(Engineering-Confidence / observability layer for the Feature Author stage).

Role in the architecture
-------------------------
PASSIVE observability only. This tool derives `metrics.json -> feature_author_eval`
DETERMINISTICALLY from the two already-written Feature Author evaluator artifacts:

  * validation/feature-semantic-evaluation.json   (deck-faithfulness evaluator)
  * validation/feature-coherence-evaluation.json  (internal-coherence evaluator)

It:
  * NEVER changes control flow, routing, or any gate decision (the authoring gate
    verdict is owned by validate_feature_author.py).
  * Records, per evaluator: availability, verdict, confidence, whether it produced
    a HARD block (confident CONTRADICTED / confident INCOHERENT), soft-finding
    lists + counts, failure_type, and model/prompt version; plus the per-link
    coherence status and a top-level gate_block_fired flag.
  * Mirrors the gate's unattended-automation policy for the `blocked` flags: a
    block is recorded ONLY for a CONFIDENT CONTRADICTED/INCOHERENT (explicit
    confidence >= SEMANTIC_*_THRESHOLD). A missing confidence or a soft verdict
    is NON-BLOCKING (blocked=false).
  * Is idempotent for a run: overwrites only the feature_author_eval block; every
    other metric is left untouched.
  * Records a missing/UNAVAILABLE evaluator pessimistically (available=false,
    verdict null) and NEVER as a favourable default.

FEATURE-INDEPENDENT: no feature vocabulary; it only reshapes the two evaluator
artifacts into the metrics schema.

Usage
-----
  python3 populate_feature_author_eval_metrics.py \
      --metrics results/metrics.json \
      --semantic validation/feature-semantic-evaluation.json \
      --coherence validation/feature-coherence-evaluation.json

  # dry-run: print the derived block without writing
  python3 populate_feature_author_eval_metrics.py --semantic ... --coherence ... --dry-run

Exit codes: 0 = ok (PASSIVE), 2 = usage/IO/parse error.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
METRICS_SCHEMA = HERE / "metrics-schema.json"
_LINKS = ["GOAL_TO_METHOD", "METHOD_TO_VERIFICATION", "VERDICT_EVIDENCE",
          "STEP_MOTIVATION", "DERIVED_REASONING"]


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def _load_json(path: Path) -> dict | None:
    """Load JSON, or None if the file is absent/unreadable/malformed (pessimistic)."""
    try:
        with path.open(encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _threshold(env_name: str) -> float:
    try:
        return float(os.environ.get(env_name, "0.6"))
    except ValueError:
        return 0.6


def _semantic_block(art: dict | None) -> dict:
    """Reshape feature-semantic-evaluation.json into metrics.feature_author_eval.semantic."""
    if not art:
        return {"available": False, "verdict": None, "confidence": None,
                "blocked": False, "unsupported_claim_count": None,
                "contradiction_count": None, "unsupported_claims": [],
                "contradictions": [], "failure_type": "MODEL_UNAVAILABLE",
                "model": None, "prompt_version": None}
    available = art.get("status") == "EVALUATED"
    verdict = art.get("semantic_verdict")
    conf = art.get("confidence")
    unsupported = [str(x) for x in (art.get("unsupported_claims") or []) if x]
    contradictions = [str(x) for x in (art.get("contradictions") or []) if x]
    # Block ONLY on a confident CONTRADICTED (explicit confidence >= threshold).
    blocked = bool(
        available and str(verdict).upper() == "CONTRADICTED"
        and isinstance(conf, (int, float)) and conf >= _threshold("SEMANTIC_CONTRADICTION_THRESHOLD")
    )
    ev = art.get("evaluator_version") or {}
    return {
        "available": available,
        "verdict": verdict if available else (verdict or None),
        "confidence": conf if isinstance(conf, (int, float)) else None,
        "blocked": blocked,
        "unsupported_claim_count": len(unsupported) if available else None,
        "contradiction_count": len(contradictions) if available else None,
        "unsupported_claims": unsupported,
        "contradictions": contradictions,
        "failure_type": art.get("failure_type"),
        "model": ev.get("model"),
        "prompt_version": ev.get("prompt_version"),
    }


def _coherence_block(art: dict | None) -> dict:
    """Reshape feature-coherence-evaluation.json into metrics.feature_author_eval.coherence."""
    if not art:
        return {"available": False, "verdict": None, "confidence": None,
                "blocked": False,
                "link_status": {k: None for k in _LINKS},
                "unmotivated_element_count": None, "logic_break_count": None,
                "unmotivated_elements": [], "logic_breaks": [],
                "failure_type": "MODEL_UNAVAILABLE", "model": None, "prompt_version": None}
    available = art.get("status") == "EVALUATED"
    verdict = art.get("coherence_verdict")
    conf = art.get("confidence")
    unmotivated = [str(x) for x in (art.get("unmotivated_elements") or []) if x]
    breaks = [str(x) for x in (art.get("logic_breaks") or []) if x]
    link_status = {k: None for k in _LINKS}
    for f in (art.get("link_findings") or []):
        link = str(f.get("link", "")).upper()
        if link in link_status:
            link_status[link] = str(f.get("status", "")).upper() or None
    blocked = bool(
        available and str(verdict).upper() == "INCOHERENT"
        and isinstance(conf, (int, float)) and conf >= _threshold("SEMANTIC_INCOHERENCE_THRESHOLD")
    )
    ev = art.get("evaluator_version") or {}
    return {
        "available": available,
        "verdict": verdict if available else (verdict or None),
        "confidence": conf if isinstance(conf, (int, float)) else None,
        "blocked": blocked,
        "link_status": link_status,
        "unmotivated_element_count": len(unmotivated) if available else None,
        "logic_break_count": len(breaks) if available else None,
        "unmotivated_elements": unmotivated,
        "logic_breaks": breaks,
        "failure_type": art.get("failure_type"),
        "model": ev.get("model"),
        "prompt_version": ev.get("prompt_version"),
    }


def build_block(semantic_art: dict | None, coherence_art: dict | None) -> dict:
    sem = _semantic_block(semantic_art)
    coh = _coherence_block(coherence_art)
    return {
        "semantic": sem,
        "coherence": coh,
        "gate_block_fired": bool(sem["blocked"] or coh["blocked"]),
        "computed_at": _now_iso(),
    }


def _validate_against_schema(metrics: dict) -> list[str]:
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return []  # schema validation is best-effort; absence of jsonschema is non-fatal
    try:
        schema = json.loads(METRICS_SCHEMA.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    errs = sorted(Draft202012Validator(schema).iter_errors(metrics), key=lambda e: list(e.path))
    return [f"{'/'.join(str(p) for p in e.path) or '<root>'}: {e.message}" for e in errs[:8]]


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Populate metrics.feature_author_eval from the two Feature Author evaluator artifacts (PASSIVE).")
    ap.add_argument("--metrics", type=Path, help="results/metrics.json to update in place.")
    ap.add_argument("--semantic", type=Path, help="validation/feature-semantic-evaluation.json")
    ap.add_argument("--coherence", type=Path, help="validation/feature-coherence-evaluation.json")
    ap.add_argument("--dry-run", action="store_true", help="Print the derived block; do not write.")
    args = ap.parse_args()

    semantic_art = _load_json(args.semantic) if args.semantic else None
    coherence_art = _load_json(args.coherence) if args.coherence else None
    block = build_block(semantic_art, coherence_art)

    if args.dry_run or not args.metrics:
        print(json.dumps({"feature_author_eval": block}, indent=2))
        return 0

    metrics = _load_json(args.metrics)
    if metrics is None:
        print(f"ERROR: metrics file not found or malformed: {args.metrics}", file=sys.stderr)
        return 2
    metrics["feature_author_eval"] = block

    # Record a pessimistic missing-metric note if an evaluator was unavailable.
    missing = metrics.get("workflow", {}).get("missing_metrics")
    if isinstance(missing, list):
        for name, avail in (("feature_author_eval.semantic", block["semantic"]["available"]),
                            ("feature_author_eval.coherence", block["coherence"]["available"])):
            if not avail and name not in missing:
                missing.append(name)

    schema_errs = _validate_against_schema(metrics)
    if schema_errs:
        print("ERROR: resulting metrics.json fails schema validation:", file=sys.stderr)
        for e in schema_errs:
            print(f"  - {e}", file=sys.stderr)
        return 2

    args.metrics.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    print(f"=== feature_author_eval written -> {args.metrics} "
          f"(gate_block_fired={block['gate_block_fired']}, "
          f"semantic={block['semantic']['verdict']}, coherence={block['coherence']['verdict']}) ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
