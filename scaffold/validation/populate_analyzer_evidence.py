#!/usr/bin/env python3
"""
Deterministic populator for the `analyzer.evidence` / `analyzer.evidence_complete`
metrics block (F3 — feature-independent evidence completeness).

Role in the architecture
-------------------------
PASSIVE observability only. This tool DERIVES metrics.json -> analyzer.evidence
(an ER-keyed presence map), analyzer.evidence_complete (the boolean the semantic
gate / health score consume), AND analyzer.confidence_score + confidence_justification
(a numeric 0-1 evidence-quality score the semantic gate compares against
CONFIDENCE_THRESHOLD) DETERMINISTICALLY from:
  * the VALIDATED Analyzer output (results/results.json -> evidence_coverage), and
  * the authoritative promoted plan (results/test-plan.json -> evidence_requirements).

The numeric confidence is derived from the fraction of required evidence requirements
the Analyzer actually satisfied over valid observation windows (NOT from the Analyzer's
qualitative confidence.level, and NOT a hardcoded constant). It is written ONLY when a
genuine value can be measured; legacy / no-requirements / INCONCLUSIVE leave it absent so
a genuinely missing score stays missing and the gate keeps failing closed.

It replaces the former hand-authored feature-specific triad
{rrc, scell_configuration, traffic}. It mirrors the existing metrics-populator
pattern (populate_quality_metrics.py / populate_feature_author_eval_metrics.py):
  * NEVER changes control flow, routing, or any gate decision.
  * Reads only the already-validated artifacts (single source of truth per run) so
    the derived boolean can never disagree with what the Analyzer OUTPUT gate
    (validate_test_analyzer.py) already enforced. INVOKE ONLY AFTER that gate PASSES.
  * Idempotent for a run: overwrites ONLY analyzer.evidence, analyzer.evidence_complete,
    and (when derivable) analyzer.confidence_score + confidence_justification; every
    other metric (incl. memory, command_loop) is left untouched.
  * Pessimistic: incomplete / missing / duplicate / empty coverage, or a plan with
    no evidence_requirements, yields evidence_complete=false. A stale true can never
    survive a current-iteration run that is not fully covered (the block is always
    recomputed from the CURRENT results.json + plan).

Legacy compatibility
---------------------
When results.json carries NO evidence_coverage (genuine LEGACY mission), this tool
does NOT fabricate one. With --legacy-preserve (default) it leaves an existing
analyzer.evidence/evidence_complete untouched (legacy triad behavior preserved); the
OBLIGATIONS gating that REQUIRES evidence_coverage lives in validate_test_analyzer.py,
so a new mission cannot reach this tool without a validated coverage block.

Usage
-----
  python3 populate_analyzer_evidence.py \
      --metrics results/metrics.json \
      --results results/results.json \
      --plan    results/test-plan.json

  python3 populate_analyzer_evidence.py --metrics ... --results ... --plan ... --dry-run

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


def _entry_ok(e: dict) -> bool:
    """A single ER entry counts as satisfied ONLY when collected AND sufficient, and
    (for a NEGATIVE observation) the window is valid. Mirrors the OUTPUT validator's
    sufficiency rule so the derived boolean cannot diverge from what was validated."""
    if not isinstance(e, dict):
        return False
    if e.get("collected") is not True or e.get("sufficient") is not True:
        return False
    if e.get("polarity") == "NEGATIVE" and e.get("window_valid") is not True:
        return False
    return True


def derive_evidence(results: dict, plan: dict) -> tuple[dict | None, bool, str]:
    """Deterministically derive (evidence_map, evidence_complete, note).

    evidence_map keys are the positional ER ids (ER0..ERn-1) from the plan's
    evidence_requirements[]; each value is True/False/None (None = no coverage entry
    for that ER -> never counts as complete). evidence_complete is True ONLY when a
    plan inventory exists, has >=1 requirement, every ER has exactly one entry, no
    duplicates, and every entry is _entry_ok.

    Returns (None, False, note) when results.json has NO evidence_coverage — the
    LEGACY path: the caller leaves the existing block untouched.
    """
    cov = results.get("evidence_coverage")
    reqs = plan.get("evidence_requirements") if isinstance(plan, dict) else None

    if cov is None:
        return None, False, "no evidence_coverage in results.json (legacy path; block left untouched)"

    if not isinstance(reqs, list) or len(reqs) == 0:
        return {}, False, "plan has no evidence_requirements[]; evidence_complete=false (pessimistic)"

    n = len(reqs)
    by_id: dict[str, dict] = {}
    duplicate = False
    for e in (cov or []):
        if not isinstance(e, dict):
            continue
        eid = e.get("er_id")
        if not isinstance(eid, str):
            continue
        if eid in by_id:
            duplicate = True
        by_id[eid] = e

    evidence_map: dict[str, bool | None] = {}
    complete = (n > 0) and (not duplicate) and (len(by_id) == n)
    for i in range(n):
        eid = f"ER{i}"
        e = by_id.get(eid)
        if e is None:
            evidence_map[eid] = None          # missing entry -> never complete
            complete = False
        else:
            ok = _entry_ok(e)
            evidence_map[eid] = ok
            complete = complete and ok

    note = (f"derived from {len(by_id)} coverage entry(ies) over {n} required ER(s); "
            f"duplicate={duplicate}; evidence_complete={bool(complete)}")
    return evidence_map, bool(complete), note


def derive_confidence(results: dict, plan: dict, evidence_map: dict | None,
                      complete: bool) -> tuple[float | None, dict | None, str]:
    """Deterministically derive (confidence_score, confidence_justification, note)
    from the VALIDATED evidence quality — NOT from the Analyzer's qualitative
    `confidence.level` and NOT a hardcoded constant.

    Definition (feature-independent, bounded [0,1], aligned to the metrics-schema bands):
      base = (# ER entries that are _entry_ok) / (# required ERs)   # objective evidence coverage
      * complete coverage over valid windows (base == 1.0)              -> 0.90  (strong floor)
      * partial coverage (0 < base < 1.0)                               -> 0.25 + 0.50*base  (weak..partial)
      * no satisfied ER (base == 0.0) BUT a verdict was rendered        -> 0.10  (insufficient)
    A NEGATIVE-polarity ER only counts when its window is valid (already enforced by
    _entry_ok), so an unproven absence cannot inflate the score.

    Fail-closed / legacy:
      * evidence_map is None (LEGACY, no evidence_coverage)  -> (None, None, ...): leave the
        existing confidence untouched; a genuinely absent score stays absent so the gate
        keeps failing closed.
      * plan has no evidence_requirements (evidence_map == {}) -> (None, None, ...): cannot
        measure evidence quality, so no numeric score is invented (pessimistic/fail-closed).
      * an INCONCLUSIVE verdict -> (None, None, ...): no analysis to be confident about.

    The score is OBSERVABILITY ONLY; it never changes a verdict or a route. The gate
    still compares it against CONFIDENCE_THRESHOLD and fails closed on null/invalid.
    """
    verdict = (results.get("verdict") or results.get("status")) if isinstance(results, dict) else None
    if evidence_map is None:
        return None, None, "no evidence_coverage (legacy); confidence left untouched (fail-closed)"
    if not evidence_map:  # {} -> plan had no evidence_requirements
        return None, None, "plan has no evidence_requirements; no numeric confidence derived (fail-closed)"
    if isinstance(verdict, str) and verdict.upper() == "INCONCLUSIVE":
        return None, None, "verdict INCONCLUSIVE; no numeric confidence derived (fail-closed)"

    total = len(evidence_map)
    satisfied = sum(1 for v in evidence_map.values() if v is True)
    base = (satisfied / total) if total else 0.0

    if complete and base >= 1.0:
        score = 0.90
    elif base > 0.0:
        score = round(0.25 + 0.50 * base, 4)
    else:
        score = 0.10

    # clamp to [0,1] defensively
    score = max(0.0, min(1.0, float(score)))

    justification = {
        "method": "evidence_coverage_fraction",
        "required_er_count": total,
        "satisfied_er_count": satisfied,
        "coverage_fraction": round(base, 4),
        "evidence_complete": bool(complete),
        "per_er": evidence_map,
        "note": ("confidence derived deterministically from validated ER coverage quality; "
                 "not from the qualitative confidence.level and not a hardcoded value"),
    }
    note = (f"confidence_score={score} from coverage_fraction={round(base,4)} "
            f"({satisfied}/{total} ER satisfied), complete={bool(complete)}")
    return score, justification, note


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Deterministically populate analyzer.evidence / evidence_complete "
                    "from the validated evidence_coverage + promoted plan (PASSIVE).")
    ap.add_argument("--metrics", type=Path, required=True, help="Path to results/metrics.json")
    ap.add_argument("--results", type=Path, required=True, help="Path to results/results.json (Analyzer output)")
    ap.add_argument("--plan", type=Path, required=True, help="Path to results/test-plan.json (authoritative inventory)")
    ap.add_argument("--dry-run", action="store_true", help="Print the derived block; do not write.")
    ap.add_argument("--legacy-preserve", action="store_true", default=True,
                    help="When results.json has no evidence_coverage, leave the existing "
                         "analyzer.evidence/evidence_complete untouched (default; legacy compatibility).")
    args = ap.parse_args()

    try:
        metrics = _load_json(args.metrics)
        results = _load_json(args.results)
        plan = _load_json(args.plan) if args.plan.exists() else {}
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    evidence_map, complete, note = derive_evidence(results, plan)

    if evidence_map is None:
        # LEGACY: no coverage in results.json. Do not fabricate; leave block as-is.
        print(json.dumps({"action": "skip-legacy", "note": note}, indent=2))
        return 0

    conf_score, conf_just, conf_note = derive_confidence(results, plan, evidence_map, complete)

    an = metrics.setdefault("analyzer", {})
    if args.dry_run:
        print(json.dumps({"analyzer.evidence": evidence_map,
                          "analyzer.evidence_complete": complete,
                          "analyzer.confidence_score": conf_score,
                          "analyzer.confidence_justification": conf_just,
                          "note": note, "confidence_note": conf_note}, indent=2))
        return 0

    an["evidence"] = evidence_map
    an["evidence_complete"] = complete
    an["evidence_computed_at"] = _now_iso()
    # Confidence is written ONLY when a genuine numeric value could be derived from
    # evidence quality. When it is None (legacy/no-requirements/INCONCLUSIVE) we leave
    # any existing confidence untouched so a genuinely absent score stays absent and
    # the semantic gate keeps failing closed. When non-null, the schema REQUIRES a
    # justification, so both are written together (never a score without justification).
    if conf_score is not None:
        an["confidence_score"] = conf_score
        an["confidence_justification"] = conf_just

    try:
        with args.metrics.open("w", encoding="utf-8") as fh:
            json.dump(metrics, fh, indent=2)
    except OSError as exc:
        print(f"IO error writing metrics: {exc}", file=sys.stderr)
        return 2

    print(json.dumps({"action": "populated",
                      "analyzer.evidence": evidence_map,
                      "analyzer.evidence_complete": complete,
                      "analyzer.confidence_score": conf_score,
                      "note": note, "confidence_note": conf_note}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
