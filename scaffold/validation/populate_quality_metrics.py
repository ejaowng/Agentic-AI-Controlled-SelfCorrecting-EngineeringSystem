#!/usr/bin/env python3
"""
Deterministic populator for the `planner_quality` / `rca_quality` metrics blocks
(Engineering-Confidence Metrics Layer — closes the observability gap for the §1.5 / §RCA.5
quality pipelines).

Role in the architecture
-------------------------
PASSIVE observability only. This tool derives the `metrics.json → planner_quality` and
`metrics.json → rca_quality` blocks DETERMINISTICALLY from the already-validated quality
artifacts (`results/planner-quality/planner-final-quality.json` and
`results/rca-quality/rca-final-quality.json`). It:

  * NEVER changes control flow, routing, or any gate decision.
  * NEVER authorizes a fix — `rca_quality.fix_validator_authorization` is always "PENDING";
    the deterministic Fix Validator (§F) remains the sole authorizer.
  * Reads only the aggregated final-quality artifacts (single source of truth per run) so the
    numbers can never disagree with what the quality validator already checked.
  * Is idempotent for a run: it overwrites only the two derived blocks; every other metric is
    left untouched (metric immutability for prior events is preserved because these blocks are
    computed from the frozen final-quality artifact, not from live LLM output).

Rates are the PRIMARY, explainable signal (counts / candidate_count), not model-reported
confidence. A missing artifact is recorded as "no data" (block omitted / null rate), never as
a favourable default — consistent with the pessimistic-default rule of the metrics layer.

Usage
-----
  # populate one or both blocks into results/metrics.json
  python3 populate_quality_metrics.py \
      --metrics results/metrics.json \
      --planner-quality results/planner-quality/planner-final-quality.json \
      --rca-quality results/rca-quality/rca-final-quality.json

  # dry-run: print the derived blocks without writing
  python3 populate_quality_metrics.py --planner-quality ... --rca-quality ... --dry-run

Exit codes: 0 = ok (PASSIVE), 2 = usage/IO/parse error.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
from pathlib import Path


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _count_blocking(check_result: dict) -> int:
    """ERROR-severity FAIL checks on a candidate's semantic result."""
    n = 0
    for c in check_result.get("checks", []) or []:
        if isinstance(c, dict) and c.get("status") == "FAIL" and c.get("severity") == "ERROR":
            n += 1
    return n


def _blocking_categories(check_result: dict) -> frozenset[str]:
    return frozenset(
        c.get("category")
        for c in (check_result.get("checks", []) or [])
        if isinstance(c, dict) and c.get("status") == "FAIL" and c.get("severity") == "ERROR" and c.get("category")
    )


def _rejection_by_category(semantic_checks: list[dict]) -> dict[str, int]:
    tally: dict[str, int] = {}
    for r in semantic_checks or []:
        if not isinstance(r, dict):
            continue
        for c in r.get("checks", []) or []:
            if isinstance(c, dict) and c.get("status") == "FAIL" and c.get("severity") == "ERROR":
                cat = c.get("category")
                if cat:
                    tally[cat] = tally.get(cat, 0) + 1
    return tally


def _category_fraction(semantic_checks: list[dict], candidate_count: int, category: str) -> float | None:
    """Fraction of candidates carrying >=1 blocking ERROR-FAIL of `category`."""
    if candidate_count <= 0:
        return None
    hit = 0
    for r in semantic_checks or []:
        if isinstance(r, dict) and category in _blocking_categories(r):
            hit += 1
    return round(hit / candidate_count, 4)


def _diversity(scores: list[dict], semantic_checks: list[dict], perspectives: list[str] | None = None) -> dict:
    totals = [s.get("total") for s in scores if isinstance(s, dict) and s.get("total") is not None]
    distinct_scores = len(set(totals))
    # (eligible, frozenset(blocking categories)) shape per candidate
    shapes = set()
    for r in semantic_checks or []:
        if not isinstance(r, dict):
            continue
        cid = r.get("candidate_id")
        eligible = None
        for s in scores:
            if isinstance(s, dict) and s.get("candidate_id") == cid:
                eligible = s.get("eligible")
                break
        shapes.add((eligible, _blocking_categories(r)))
    distinct_shapes = len(shapes) if shapes else None
    all_identical = (distinct_scores <= 1) and (distinct_shapes is not None and distinct_shapes <= 1)
    out = {
        "distinct_selection_scores": distinct_scores,
        "distinct_eligible_outcomes": distinct_shapes,
        "all_identical": bool(all_identical),
    }
    if perspectives is not None:
        out["distinct_perspectives"] = len(set(p for p in perspectives if p))
    return out


def _refinement_delta(refinement: dict | None, critic: dict | None,
                      extra_ref_fields: bool = False) -> dict | None:
    if not isinstance(refinement, dict) or not refinement.get("performed"):
        return None
    unresolved = list(refinement.get("unresolved_critiques", []) or [])
    all_ids = []
    if isinstance(critic, dict):
        all_ids = [c.get("critique_id") for c in (critic.get("critiques", []) or [])
                   if isinstance(c, dict) and c.get("critique_id")]
    resolved = [cid for cid in all_ids if cid not in unresolved]
    delta = {
        "changed_fields": list(refinement.get("changed_fields", []) or []),
        "critiques_resolved": resolved,
        "critiques_unresolved": unresolved,
    }
    if extra_ref_fields:
        delta["evidence_refs_added"] = list(refinement.get("evidence_refs_added", []) or [])
        delta["evidence_refs_removed"] = list(refinement.get("evidence_refs_removed", []) or [])
    return delta


def _critic_revised(refinement: dict | None) -> float:
    if isinstance(refinement, dict) and refinement.get("performed") and (refinement.get("changed_fields") or []):
        return 1.0
    return 0.0


def build_planner_quality(fq: dict) -> dict:
    scores = (fq.get("selection", {}) or {}).get("scores", []) or []
    semantic_checks = fq.get("semantic_checks", []) or []
    candidate_count = len(fq.get("candidates", []) or [])
    eligible = [s for s in scores if isinstance(s, dict) and s.get("eligible") is True]
    eligible_count = len(eligible)
    sel_cid = (fq.get("selection", {}) or {}).get("selected_candidate_id")
    sel_score = None
    for s in scores:
        if isinstance(s, dict) and s.get("candidate_id") == sel_cid:
            sel_score = s.get("total")
            break
    final_quality = fq.get("final_quality", {}) or {}
    refinement = fq.get("refinement")
    critic = fq.get("critic")

    return {
        "status": fq.get("status"),
        "candidate_count": candidate_count,
        "eligible_count": eligible_count,
        "selected_candidate_id": sel_cid,
        "selected_score": sel_score,
        "score_distribution": [
            {"candidate_id": s.get("candidate_id"), "eligible": bool(s.get("eligible")), "total": int(s.get("total", 0) or 0)}
            for s in scores if isinstance(s, dict)
        ],
        "semantic_rejection_rate": (round((candidate_count - eligible_count) / candidate_count, 4)
                                    if candidate_count > 0 else None),
        "rejection_by_category": _rejection_by_category(semantic_checks),
        "critic_revision_rate": _critic_revised(refinement),
        "final_guardrail_failure": final_quality.get("final_guardrail_status") == "FAIL",
        "fallback_used": bool(final_quality.get("fallback_used", False)),
        "diversity": _diversity(scores, semantic_checks),
        "refinement_delta": _refinement_delta(refinement, critic, extra_ref_fields=False),
        "computed_at": _now_iso(),
    }


def build_rca_quality(fq: dict) -> dict:
    scores = (fq.get("selection", {}) or {}).get("scores", []) or []
    semantic_checks = fq.get("semantic_checks", []) or []
    candidates = fq.get("candidates", []) or []
    candidate_count = len(candidates)
    perspectives = [c.get("perspective") for c in candidates if isinstance(c, dict)]
    eligible = [s for s in scores if isinstance(s, dict) and s.get("eligible") is True]
    eligible_count = len(eligible)
    sel_cid = (fq.get("selection", {}) or {}).get("selected_candidate_id")
    sel_score = None
    for s in scores:
        if isinstance(s, dict) and s.get("candidate_id") == sel_cid:
            sel_score = s.get("total")
            break
    final_quality = fq.get("final_quality", {}) or {}
    refinement = fq.get("refinement")
    critic = fq.get("critic")

    # confidence_downgrade: refinement touched a root_cause/confidence field OR the critic raised
    # an evidence-certainty critique (i.e. the Critic caught / prevented overclaiming).
    downgrade = False
    if isinstance(refinement, dict):
        for f in refinement.get("changed_fields", []) or []:
            fl = str(f).lower()
            if "confidence" in fl or "root_cause" in fl or fl.startswith("hypotheses"):
                downgrade = True
                break
    if not downgrade and isinstance(critic, dict):
        for c in critic.get("critiques", []) or []:
            if isinstance(c, dict) and str(c.get("category", "")).upper().find("CERTAINTY") >= 0:
                downgrade = True
                break

    return {
        "status": fq.get("status"),
        "iteration": (fq.get("evidence_package", {}) or {}).get("iteration", 1),
        "candidate_count": candidate_count,
        "eligible_count": eligible_count,
        "selected_candidate_id": sel_cid,
        "selected_score": sel_score,
        "score_distribution": [
            {"candidate_id": s.get("candidate_id"), "eligible": bool(s.get("eligible")), "total": int(s.get("total", 0) or 0)}
            for s in scores if isinstance(s, dict)
        ],
        "evidence_pathway_rejection_rate": _category_fraction(semantic_checks, candidate_count, "FAILURE_PATHWAY"),
        "fix_alignment_rejection_rate": _category_fraction(semantic_checks, candidate_count, "FIX_ALIGNMENT"),
        "semantic_rejection_rate": (round((candidate_count - eligible_count) / candidate_count, 4)
                                    if candidate_count > 0 else None),
        "rejection_by_category": _rejection_by_category(semantic_checks),
        "confidence_downgrade": downgrade,
        "critic_revision_rate": _critic_revised(refinement),
        "final_guardrail_failure": final_quality.get("final_guardrail_status") == "FAIL",
        "fallback_used": bool(final_quality.get("fallback_used", False)),
        "fix_validator_authorization": "PENDING",
        "diversity": _diversity(scores, semantic_checks, perspectives=perspectives),
        "refinement_delta": _refinement_delta(refinement, critic, extra_ref_fields=True),
        "computed_at": _now_iso(),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministically populate planner_quality / rca_quality metrics blocks.")
    ap.add_argument("--metrics", type=Path, help="Path to results/metrics.json (omit with --dry-run to only print).")
    ap.add_argument("--planner-quality", type=Path, help="Path to planner-final-quality.json.")
    ap.add_argument("--rca-quality", type=Path, help="Path to rca-final-quality.json.")
    ap.add_argument("--dry-run", action="store_true", help="Print derived blocks, do not write.")
    args = ap.parse_args()

    if not args.planner_quality and not args.rca_quality:
        print("ERROR: provide at least one of --planner-quality / --rca-quality.", file=sys.stderr)
        return 2

    derived: dict[str, dict] = {}
    try:
        if args.planner_quality:
            derived["planner_quality"] = build_planner_quality(_load_json(args.planner_quality))
        if args.rca_quality and args.rca_quality.exists():
            derived["rca_quality"] = build_rca_quality(_load_json(args.rca_quality))
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    if args.dry_run or not args.metrics:
        print(json.dumps(derived, indent=2))
        return 0

    try:
        metrics = _load_json(args.metrics) if args.metrics.exists() else {}
        metrics.update(derived)  # overwrite ONLY the derived blocks; leave every other metric intact
        with args.metrics.open("w", encoding="utf-8") as fh:
            json.dump(metrics, fh, indent=2)
            fh.write("\n")
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    print(f"Populated {', '.join(sorted(derived))} into {args.metrics}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
