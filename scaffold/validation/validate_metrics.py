#!/usr/bin/env python3
"""
Workflow Metrics validator + deterministic Health-Score finalizer
(workflow §1.3 / Engineering-Confidence Metrics Layer / Appendix B).

Role in the architecture
-------------------------
This is the PASSIVE engineering-confidence/observability layer. It sits ON TOP OF the
human-readable per-agent traceability (Workflow step 0) and NEVER replaces it. It answers
"can we trust the result, and why?" — never "may the workflow proceed?".

Two responsibilities, two separate artifacts:
    metrics.json        = the structured AUDIT RECORD (raw + structured observability)
    health_score.json   = the DERIVED SUMMARY only (four components + weighted score)

PASSIVE invariant (MUST NOT be weakened)
----------------------------------------
This validator observes, scores, and records. It NEVER blocks the workflow. Consistency findings
are surfaced as structured findings, but the process exits 0 in --validate mode regardless, so the
orchestrator proceeds. (Contrast with the BLOCKING Security / Schema / Verifier / Fix gates.)

Two modes
---------
  --validate --metrics results/metrics.json [--iteration N]
      * STRUCTURAL validation against metrics-schema.json.
      * CONSISTENCY validation (does it make engineering sense?):
          - total_commands >= successful_commands  (per attempt and overall)
          - execution_success_rate == successful_commands / total_commands (or null iff total==0)
          - each command.success == (exit_code == 0 and exit_code is not None)
          - 0 <= confidence_score <= 1 ; 0 <= coverage_score <= 100
          - evidence_complete == (all evidence.* are true)
          - milestone_evidence: covered=>evidence set, not-covered=>evidence null
          - metric IMMUTABILITY note: this tool never rewrites values; it only reports.
      * Always exits 0 (PASSIVE). Reports OBSERVED + findings.

  --finalize --metrics results/metrics.json --health results/health_score.json [--iteration N]
      * Runs the consistency checks first.
      * Applies the PESSIMISTIC DEFAULT for missing/malformed components (0 / false), recording each
        into workflow.missing_metrics[] (missing never silently becomes "good").
      * Deterministically computes the four normalized components and the weighted health score:
            coverage            = planner.coverage_score            (0-100)
            execution_rate      = execution_success_rate * 100      (0-100)
            log_ok              = 100 if log_download_success else 0 (0 or 100)
            analyzer_confidence = confidence_score * 100            (0-100)
            score = 0.25*coverage + 0.35*execution_rate + 0.10*log_ok + 0.30*analyzer_confidence
      * Writes workflow_health_score back into metrics.json AND writes the derived health_score.json.
      * The health score is a WORKFLOW-QUALITY indicator, NOT the feature verdict.
      * Always exits 0 (PASSIVE).

Usage
-----
  python3 validate_metrics.py --validate --metrics results/metrics.json --iteration 2
  python3 validate_metrics.py --finalize --metrics results/metrics.json --health results/health_score.json

Exit codes: 0 always in PASSIVE modes; 2 = usage/IO error (a genuinely unusable invocation).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    print("ERROR: jsonschema is required (pip install jsonschema).", file=sys.stderr)
    sys.exit(2)

HERE = Path(__file__).resolve().parent
METRICS_SCHEMA = HERE / "metrics-schema.json"
HEALTH_SCHEMA = HERE / "health-score-schema.json"

WEIGHTS = {"coverage": 0.25, "execution_rate": 0.35, "log_ok": 0.10, "analyzer_confidence": 0.30}
# V5 (optional): adds an independent semantic-consistency dimension and uses an evidence-adjusted
# confidence contribution instead of raw analyzer_confidence — avoiding the double-count that would
# arise from weighting both semantic_consistency AND (raw*semantic) adjusted confidence naively.
WEIGHTS_V5 = {
    "coverage": 0.20,
    "execution_rate": 0.25,
    "log_ok": 0.10,
    "semantic_consistency": 0.25,
    "evidence_adjusted_confidence": 0.20,
}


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


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def consistency_findings(data: dict) -> list[str]:
    """Engineering-sense checks. Returns a list of findings (never raises for content issues)."""
    findings: list[str] = []

    cl = data.get("command_loop", {}) or {}
    total = cl.get("total_commands")
    succ = cl.get("successful_commands")
    rate = cl.get("execution_success_rate")

    if isinstance(total, int) and isinstance(succ, int):
        if total < succ:
            findings.append(f"[consistency] command_loop.total_commands ({total}) < successful_commands ({succ})")
        # execution rate must match the aggregate ratio (not an average of per-attempt rates)
        if total == 0:
            if rate is not None:
                findings.append("[consistency] total_commands=0 but execution_success_rate is not null")
        elif rate is not None:
            expected = round(succ / total, 6)
            if abs(float(rate) - expected) > 1e-6:
                findings.append(
                    f"[consistency] execution_success_rate ({rate}) != successful/total ({expected}); "
                    "rate must be aggregate successful_commands/total_commands, not an average of attempt rates"
                )

    # per-attempt integrity + per-command success<->exit_code coherence
    agg_total = agg_succ = 0
    for att in cl.get("attempts", []) or []:
        a_total = att.get("total_commands")
        a_succ = att.get("successful_commands")
        cmds = att.get("commands", []) or []
        if isinstance(a_total, int) and isinstance(a_succ, int) and a_total < a_succ:
            findings.append(f"[consistency] attempt {att.get('attempt')}: total_commands < successful_commands")
        counted_succ = 0
        for c in cmds:
            ec = c.get("exit_code")
            sc = c.get("success")
            expected_success = (ec == 0)
            if sc is True:
                counted_succ += 1
            if ec is None:
                # blocked-before-execution command: success must be false
                if sc is True:
                    findings.append(
                        f"[consistency] attempt {att.get('attempt')} cmd {c.get('command_index')}: "
                        "exit_code=null (blocked/never executed) but success=true"
                    )
            elif sc != expected_success:
                findings.append(
                    f"[consistency] attempt {att.get('attempt')} cmd {c.get('command_index')}: "
                    f"success={sc} but exit_code={ec} (execution success means exit_code==0)"
                )
        if isinstance(a_succ, int) and cmds and counted_succ != a_succ:
            findings.append(
                f"[consistency] attempt {att.get('attempt')}: successful_commands ({a_succ}) "
                f"!= count of success=true commands ({counted_succ})"
            )
        # Empty commands[] but non-zero totals: total_commands/successful_commands are
        # DEFINED as counts of the commands array (see metrics seeding + both _metrics
        # upserts, which set total_commands=len(commands)). An empty array with a
        # non-zero total/successful count is therefore internally inconsistent (e.g. an
        # attempt scaffold hand-seeded with counts but no recorded command rows). This
        # is a PASSIVE finding only; it never blocks. Feature-independent.
        if not cmds and ((isinstance(a_total, int) and a_total) or (isinstance(a_succ, int) and a_succ)):
            findings.append(
                f"[consistency] attempt {att.get('attempt')}: commands[] is empty but "
                f"total_commands={a_total}/successful_commands={a_succ} are non-zero "
                "(totals are defined as counts of commands[])"
            )
        if isinstance(a_total, int):
            agg_total += a_total
        agg_succ += counted_succ

    pl = data.get("planner", {}) or {}
    cov = pl.get("coverage_score")
    if cov is not None and not (0 <= cov <= 100):
        findings.append(f"[consistency] planner.coverage_score ({cov}) out of 0-100")
    for m in pl.get("milestone_evidence", []) or []:
        if m.get("covered") is True and not m.get("evidence"):
            findings.append(f"[consistency] milestone {m.get('id')} covered=true but has no evidence")
        if m.get("covered") is False and m.get("evidence") not in (None, ""):
            findings.append(f"[consistency] milestone {m.get('id')} covered=false but cites evidence")

    an = data.get("analyzer", {}) or {}
    conf = an.get("confidence_score")
    if conf is not None and not (0 <= conf <= 1):
        findings.append(f"[consistency] analyzer.confidence_score ({conf}) out of 0-1")
    if conf is not None and not an.get("confidence_justification"):
        findings.append("[consistency] analyzer.confidence_score set but confidence_justification missing")
    ev = an.get("evidence", {}) or {}
    # F3: feature-independent consistency. evidence may be ER-keyed (ER0..ERn-1, the
    # new plan-derived shape) OR the legacy {rrc, scell_configuration, traffic} triad.
    # Either way: evidence_complete must equal "every present element is true" (and,
    # when present, no element is null/missing). We check over WHATEVER keys exist so
    # no feature-specific key names are assumed. A null value (incomplete) can never
    # be consistent with evidence_complete=true.
    ev_vals = list(ev.values()) if isinstance(ev, dict) else []
    if an.get("evidence_complete") is not None and ev_vals and all(v is not None for v in ev_vals):
        expected_complete = all(v is True for v in ev_vals)
        if an.get("evidence_complete") != expected_complete:
            findings.append(
                f"[consistency] evidence_complete ({an.get('evidence_complete')}) "
                f"!= (all evidence elements true == {expected_complete})"
            )
    # log_download_success must never be inferred; only flag the impossible combo
    if an.get("log_download_success") is True and an.get("suggested_verdict") is None:
        findings.append("[consistency] log_download_success=true but suggested_verdict is null (evidence present, no verdict computed)")

    return findings


def _component(value, scale, default, missing_key, missing_metrics):
    """Normalize a component; on missing/None apply pessimistic default and record the miss."""
    if value is None:
        missing_metrics.append(missing_key)
        return float(default)
    return float(value) * scale


def finalize(data: dict, formula: str = "v4") -> dict:
    """Deterministically compute the health components + weighted score. Mutates `data`.

    formula="v4" (default): 0.25*coverage + 0.35*execution_rate + 0.10*log_ok + 0.30*analyzer_confidence.
    formula="v5": 0.20*coverage + 0.25*execution_rate + 0.10*log_ok + 0.25*semantic_consistency
                  + 0.20*evidence_adjusted_confidence. semantic_consistency and
                  evidence_adjusted_confidence are INDEPENDENT inputs (no double-count);
                  evidence_adjusted_confidence is an OPERATIONAL adjustment, not empirical calibration.
    """
    missing: list[str] = []

    pl = data.get("planner", {}) or {}
    cl = data.get("command_loop", {}) or {}
    an = data.get("analyzer", {}) or {}
    se = data.get("semantic_eval", {}) or {}

    coverage = _component(pl.get("coverage_score"), 1.0, 0, "planner.coverage_score", missing)
    rate = cl.get("execution_success_rate")
    execution_rate = _component(rate, 100.0, 0, "command_loop.execution_success_rate", missing)
    log_dl = an.get("log_download_success")
    if log_dl is None:
        missing.append("analyzer.log_download_success")
        log_ok = 0.0
    else:
        log_ok = 100.0 if log_dl else 0.0
    confidence = _component(an.get("confidence_score"), 100.0, 0, "analyzer.confidence_score", missing)

    # clamp to valid ranges (defensive; components should already be in-range)
    coverage = max(0.0, min(100.0, coverage))
    execution_rate = max(0.0, min(100.0, execution_rate))
    confidence = max(0.0, min(100.0, confidence))

    now = _now()
    hs = data.setdefault("workflow_health_score", {})

    if formula == "v5":
        # semantic consistency (independent dimension); pessimistic 0 if evaluator unavailable/missing
        sem = se.get("consistency_score")
        semantic_consistency = _component(sem, 1.0, 0, "semantic_eval.consistency_score", missing)
        semantic_consistency = max(0.0, min(100.0, semantic_consistency))
        # evidence-adjusted confidence: prefer semantic_adjusted_confidence, else fall back to raw
        adj = se.get("semantic_adjusted_confidence")
        if adj is not None:
            evidence_adjusted_confidence = max(0.0, min(100.0, float(adj) * 100.0))
        else:
            # fall back to raw confidence (already recorded if missing); no extra miss key here
            evidence_adjusted_confidence = confidence
        score = round(
            WEIGHTS_V5["coverage"] * coverage
            + WEIGHTS_V5["execution_rate"] * execution_rate
            + WEIGHTS_V5["log_ok"] * log_ok
            + WEIGHTS_V5["semantic_consistency"] * semantic_consistency
            + WEIGHTS_V5["evidence_adjusted_confidence"] * evidence_adjusted_confidence,
            2,
        )
        hs.update({
            "coverage": coverage,
            "execution_rate": execution_rate,
            "log_ok": log_ok,
            "analyzer_confidence": confidence,
            "semantic_consistency": semantic_consistency,
            "evidence_adjusted_confidence": evidence_adjusted_confidence,
            "formula_version": "v5",
            "score": score,
            "computed_at": now,
        })
        result = {
            "formula_version": "v5",
            "coverage": coverage,
            "execution_rate": execution_rate,
            "log_ok": log_ok,
            "analyzer_confidence": confidence,
            "semantic_consistency": semantic_consistency,
            "evidence_adjusted_confidence": evidence_adjusted_confidence,
            "score": score,
        }
    else:
        score = round(
            WEIGHTS["coverage"] * coverage
            + WEIGHTS["execution_rate"] * execution_rate
            + WEIGHTS["log_ok"] * log_ok
            + WEIGHTS["analyzer_confidence"] * confidence,
            2,
        )
        hs.update({
            "coverage": coverage,
            "execution_rate": execution_rate,
            "log_ok": log_ok,
            "analyzer_confidence": confidence,
            "formula_version": "v4",
            "score": score,
            "computed_at": now,
        })
        result = {
            "formula_version": "v4",
            "coverage": coverage,
            "execution_rate": execution_rate,
            "log_ok": log_ok,
            "analyzer_confidence": confidence,
            "score": score,
        }

    # record missing metrics (dedup, preserve order) — missing never silently becomes "good"
    wf = data.setdefault("workflow", {})
    existing = wf.get("missing_metrics") or []
    for m in missing:
        if m not in existing:
            existing.append(m)
    wf["missing_metrics"] = existing

    result["missing_metrics"] = existing
    result["computed_at"] = now
    return result


def _interpret(score: float) -> str:
    if score >= 85:
        band = "strong execution reliability and evidence coverage"
    elif score >= 70:
        band = "good workflow quality with minor gaps"
    elif score >= 50:
        band = "partial/limited workflow quality — treat the result with caution"
    else:
        band = "weak workflow quality — execution and/or evidence were insufficient"
    return (
        f"The workflow completed with {band}. The health score reflects workflow QUALITY only; "
        "the feature verdict is owned by the Analyzer/Verifier and is not implied by this score."
    )


def _report(title: str, status: str, findings: list[str]) -> None:
    print(f"=== {title}: {status} ===")
    if findings:
        for f in findings:
            print(f"  - {f}")
    else:
        print("  (no findings)")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Passive workflow-metrics validator + health finalizer.")
    ap.add_argument("--metrics", type=Path, required=True, help="Path to results/metrics.json")
    ap.add_argument("--health", type=Path, help="Path to results/health_score.json (required with --finalize)")
    ap.add_argument("--validate", action="store_true", help="Schema + consistency validation (passive).")
    ap.add_argument("--finalize", action="store_true", help="Compute + write health score (passive).")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--formula", choices=["v4", "v5"], default="v4",
                    help="Health-score formula. v4 (default) = coverage/execution/log/analyzer_confidence. "
                         "v5 adds independent semantic_consistency + evidence_adjusted_confidence (no double-count).")
    args = ap.parse_args()

    if not (args.validate or args.finalize):
        print("ERROR: pass --validate and/or --finalize.", file=sys.stderr)
        return 2
    if args.finalize and not args.health:
        print("ERROR: --finalize requires --health <path>.", file=sys.stderr)
        return 2

    try:
        data = _load_json(args.metrics)
    except (OSError, json.JSONDecodeError) as exc:
        # PASSIVE: an unreadable metrics file is a finding, not a workflow crash.
        print(f"IO/parse error reading metrics: {exc}", file=sys.stderr)
        _report("METRICS VALIDATION", "OBSERVED", ["[schema] metrics.json unreadable/unparseable"])
        return 0

    schema_errs = _schema_errors(data, METRICS_SCHEMA)
    findings = list(schema_errs) + consistency_findings(data)

    if args.validate:
        _report("METRICS VALIDATION", "OBSERVED", findings)

    if args.finalize:
        summary = finalize(data, formula=args.formula)
        # persist updated metrics.json (workflow_health_score + missing_metrics filled in)
        with args.metrics.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")

        components = {
            "coverage": summary["coverage"],
            "execution_rate": summary["execution_rate"],
            "log_ok": summary["log_ok"],
            "analyzer_confidence": summary["analyzer_confidence"],
        }
        if args.formula == "v5":
            components["semantic_consistency"] = summary["semantic_consistency"]
            components["evidence_adjusted_confidence"] = summary["evidence_adjusted_confidence"]
            weights = dict(WEIGHTS_V5)
            # analyzer_confidence retained for audit but weighted 0 in v5
            weights["analyzer_confidence"] = 0.0
        else:
            weights = dict(WEIGHTS)

        health_doc = {
            "workflow_id": (data.get("workflow", {}) or {}).get("workflow_id", "unknown"),
            "formula_version": args.formula,
            "components": components,
            "weights": weights,
            "score": summary["score"],
            "test_verdict": (data.get("final_status", {}) or {}).get("test_verdict"),
            "missing_metrics": summary["missing_metrics"],
            "interpretation": _interpret(summary["score"]),
            "computed_at": summary["computed_at"],
        }
        health_errs = _schema_errors(health_doc, HEALTH_SCHEMA)
        with args.health.open("w", encoding="utf-8") as fh:
            json.dump(health_doc, fh, indent=2)
            fh.write("\n")

        final_findings = findings + health_errs
        _report("HEALTH FINALIZE", "OBSERVED", final_findings)
        print(f"  health_score = {summary['score']} (coverage={summary['coverage']}, "
              f"execution_rate={summary['execution_rate']}, log_ok={summary['log_ok']}, "
              f"analyzer_confidence={summary['analyzer_confidence']})")
        if summary["missing_metrics"]:
            print(f"  missing_metrics (pessimistic default applied) = {summary['missing_metrics']}")
        print()

    # PASSIVE: always exit 0 — this layer observes/records, it never blocks the workflow.
    return 0


if __name__ == "__main__":
    sys.exit(main())
