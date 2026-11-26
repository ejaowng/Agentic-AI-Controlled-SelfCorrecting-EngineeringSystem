#!/usr/bin/env python3
"""
Baseline Population (V5.0) — OFFLINE.

Purpose
-------
Turns a set of human/trusted ground-truth-labelled runs into evaluation/baselines/baseline-metrics.json,
so the Correlation Auditor's DRIFT detection compares against a REAL baseline instead of the initial
placeholder. Without a populated baseline, drift falls back to the absolute false-pass floor only.

It reuses correlation_auditor.compute() so the baseline math is identical to what drift later compares
against (no second implementation to drift out of sync).

HARD RULES:
  - Populate ONLY from human/trusted ground-truth labels (a correlation-auditor-input.json produced by
    ingest_ground_truth.py build). Never from the workflow's own unverified verdicts.
  - OFFLINE only; the baseline never affects a live verdict.
  - Refuses to overwrite a non-placeholder baseline unless --force is given (protects an established
    baseline from an accidental small-window overwrite).

Usage
-----
  python3 populate_baseline.py --input correlation-auditor-input.json \
      --out evaluation/baselines/baseline-metrics.json [--min-runs 5] [--force]

Exit codes: 0 = baseline written, 1 = refused (too few runs / would overwrite established baseline
without --force), 2 = usage/IO/validation error.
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

import correlation_auditor as ca  # reuse the exact metric math

HERE = Path(__file__).resolve().parent
MISSION_DIR = HERE.parent
CORR_INPUT_SCHEMA = HERE / "correlation-auditor-input-schema.json"


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _schema_errors(instance: dict, schema_path: Path) -> list[str]:
    schema = _load_json(schema_path)
    out = []
    for err in sorted(Draft202012Validator(schema).iter_errors(instance), key=lambda e: list(e.path)):
        loc = "/".join(str(p) for p in err.path) or "<root>"
        out.append(f"[schema] {loc}: {err.message}")
    return out


def _resolve(rel: str) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else (MISSION_DIR / rel).resolve()


def main() -> int:
    ap = argparse.ArgumentParser(description="Populate baseline-metrics.json from labelled runs (V5.0).")
    ap.add_argument("--input", type=Path, required=True, help="correlation-auditor-input.json (labelled runs).")
    ap.add_argument("--out", type=Path, required=True, help="Path to baseline-metrics.json to write.")
    ap.add_argument("--min-runs", type=int, default=5, help="Minimum labelled runs required (default 5).")
    ap.add_argument("--force", action="store_true", help="Overwrite an already-established (non-placeholder) baseline.")
    args = ap.parse_args()

    try:
        data = _load_json(args.input)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error reading input: {exc}", file=sys.stderr)
        return 2

    in_errs = _schema_errors(data, CORR_INPUT_SCHEMA)
    if in_errs:
        print("=== INPUT: INVALID ===")
        for e in in_errs:
            print(f"  - {e}")
        return 2

    runs = data.get("runs", []) or []
    if len(runs) < args.min_runs:
        print(f"=== REFUSED === only {len(runs)} labelled runs; need >= {args.min_runs} for a baseline.")
        return 1

    # guard an established baseline
    if args.out.exists() and not args.force:
        try:
            existing = _load_json(args.out)
            if existing.get("established_from") not in (None, "placeholder"):
                print(f"=== REFUSED === {args.out} is already established "
                      f"(established_from={existing.get('established_from')}, sample_size={existing.get('sample_size')}). "
                      "Use --force to overwrite.")
                return 1
        except (OSError, json.JSONDecodeError):
            pass

    metrics = ca.compute(runs)
    cls = metrics["classification"]
    cal = metrics["calibration"]
    dist = metrics["distributions"]

    baseline = {
        "baseline_version": "v1.1",
        "description": "Reference baseline for the Outcome Correlation & Calibration Auditor to detect drift, POPULATED from human/trusted ground-truth-labelled runs. Drift compares the current window against this baseline (relative degradation) plus the absolute false-pass floor.",
        "established_from": data.get("window_description", "human/trusted ground-truth-labelled runs"),
        "sample_size": len(runs),
        "verdict_metrics": {
            "accuracy": cls["accuracy"],
            "precision": cls["precision"],
            "recall": cls["recall"],
            "f1": cls["f1"],
            "false_pass_rate": cls["false_pass_rate"],
            "false_fail_rate": cls["false_fail_rate"],
        },
        "calibration": {
            "ece": cal["ece"],
            "brier_score": cal["brier_score"],
        },
        "semantic_metrics": {
            "mean_score": dist["semantic_score_mean"],
            "mean_absolute_error": None,
        },
        "evaluator_failure_rate": dist["evaluator_failure_rate"],
        "established_at": _now(),
        "notes": "false_pass_rate (FP-PASS / all actual FAIL) is the safety-critical metric. Populated from human/trusted labels only, never from the workflow's own unverified verdicts. Re-run with --force to refresh as more labels accumulate.",
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as fh:
        json.dump(baseline, fh, indent=2)
        fh.write("\n")

    print(f"=== BASELINE POPULATED: {len(runs)} runs === -> {args.out}")
    print(f"  precision={cls['precision']} recall={cls['recall']} f1={cls['f1']} "
          f"false_pass_rate={cls['false_pass_rate']} false_fail_rate={cls['false_fail_rate']}")
    print(f"  calibration ece={cal['ece']} brier={cal['brier_score']} "
          f"evaluator_failure_rate={dist['evaluator_failure_rate']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
