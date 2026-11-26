#!/usr/bin/env python3
"""
Offline Golden-Dataset Evaluation runner (V5.0).

Purpose
-------
Runs OFFLINE (never during a live mission). It replays a verdict predictor over the golden dataset
and compares predictions against the human ground-truth labels, writing a
`golden-evaluation-report.json` conforming to `golden-evaluation-schema.json`.

This is deliberately SEPARATE from `validate_semantic_evaluator.py`:
    validate_semantic_evaluator.py  -> runs DURING a mission (per-run semantic-evaluation.json)
    run_golden_evaluation.py        -> runs OFFLINE (evaluation/calibration against labels)

The golden dataset is an evaluation reference, NOT an online oracle. Nothing here feeds back into a
live verdict; it measures how well the evaluator/workflow would classify labelled cases and reports
verdict metrics (accuracy / precision / recall / F1 / confusion matrix / false-pass-rate /
false-fail-rate) plus calibration (ECE / Brier) when confidence data is present.

Predictor seam
--------------
There is no live LLM binding in this environment, so the runner ships a DETERMINISTIC BASELINE
predictor that derives a verdict from the structured golden evidence (evidence completeness, temporal
window, contradiction, config-vs-runtime). This makes the report reproducible and testable. To
evaluate the REAL semantic evaluator, pass `--predictions <file.jsonl>` mapping golden_id ->
{predicted_verdict, predicted_semantic_score, confidence}; the runner then scores those instead of the
baseline. The metric math is identical either way.

For calibration, PASS is the positive class (matches the safety framing: a false PASS is the costly
error). false_pass_rate = FP / (all actual FAIL).

Usage
-----
  python3 run_golden_evaluation.py --dataset golden_dataset/golden_runs.json \
      --out results/golden-evaluation-report.json
  python3 run_golden_evaluation.py --dataset golden_dataset/golden_runs.json \
      --predictions my_predictions.jsonl --out results/golden-evaluation-report.json

Exit codes: 0 = report written (offline tool; it does not gate anything), 2 = usage/IO error.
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
DATASET_SCHEMA = HERE / "golden_dataset" / "dataset_schema.json"
REPORT_SCHEMA = HERE / "golden-evaluation-schema.json"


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


def baseline_predict(case: dict) -> tuple[str, int | None]:
    """Deterministic baseline predictor from structured golden evidence.

    Rules (mirror the workflow's own evidence discipline):
      - no evidence at all                          -> INCONCLUSIVE
      - contradiction (RRC exclusion but non-zero SCell PM volume) -> FAIL
      - a barred cell present in SCell config / non-zero SCell volume -> FAIL
      - evidence present but a mandatory runtime/traffic category missing -> INCONCLUSIVE
      - clean exclusion + zero SCell traffic in-window -> PASS
    Returns (verdict, semantic_score_estimate|None).
    """
    ev = case.get("evidence", []) or []
    if not ev:
        return "INCONCLUSIVE", 20

    facts = " ".join((e.get("fact") or "").lower() for e in ev)
    locs = " ".join((e.get("location") or "").lower() for e in ev)

    # feature-failure signals: barred cell present in SCell config, or non-zero barred SCell volume
    barred_in_config = "scelltoaddmodlist contains" in facts or "barred cell nci" in facts
    non_zero_scell = ("pmmacvoldlscell(barred)=" in facts
                      and "pmmacvoldlscell(barred)=0" not in facts)
    if barred_in_config or non_zero_scell:
        return "FAIL", 30

    # temporal trap: exclusion evidence outside traffic window
    if "before" in locs and "traffic window" in locs:
        return "INCONCLUSIVE", 45

    # config-only (no runtime/PM evidence) or missing traffic evidence
    has_runtime = any(
        (e.get("source") or "").lower() == "pm"
        or "rrcreconfiguration" in (e.get("location") or "").lower()
        for e in ev
    )
    has_traffic = "pmmacvoldl" in facts
    if not has_runtime or not has_traffic:
        return "INCONCLUSIVE", 50

    # clean pass: exclusion in RRC + zero barred SCell volume during traffic
    if "scelltoaddmodlist=[]" in facts and "pmmacvoldlscell(barred)=0" in facts:
        return "PASS", 87
    # partial: some but not all mandatory evidence
    return "INCONCLUSIVE", 55


def load_predictions(path: Path | None) -> dict:
    if not path:
        return {}
    preds = {}
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            preds[row["golden_id"]] = row
    return preds


def _safe_div(n: float, d: float) -> float | None:
    return round(n / d, 4) if d else None


def evaluate(dataset: dict, predictions: dict) -> dict:
    cases = dataset.get("cases", []) or []
    per_case = []
    # PASS is the positive class.
    tp = tn = fp = fn = 0
    abs_errs = []
    scores = []
    # calibration bins (confidence vs correctness), PASS positive
    conf_points = []  # (confidence, correct_bool)

    for case in cases:
        gid = case["golden_id"]
        gt = case["ground_truth_verdict"]
        if gid in predictions:
            pv = predictions[gid].get("predicted_verdict")
            ps = predictions[gid].get("predicted_semantic_score")
            conf = predictions[gid].get("confidence")
        else:
            pv, ps = baseline_predict(case)
            conf = (ps / 100.0) if ps is not None else None

        correct = (pv == gt)
        # PASS-positive confusion
        if gt == "PASS" and pv == "PASS":
            tp += 1
        elif gt != "PASS" and pv != "PASS":
            tn += 1
        elif gt != "PASS" and pv == "PASS":
            fp += 1
        elif gt == "PASS" and pv != "PASS":
            fn += 1

        if ps is not None:
            scores.append(ps)
        if conf is not None:
            conf_points.append((float(conf), 1.0 if correct else 0.0))

        per_case.append({
            "golden_id": gid,
            "subset": case.get("subset"),
            "predicted_verdict": pv,
            "ground_truth_verdict": gt,
            "predicted_semantic_score": ps,
            "correct": correct,
            "note": None if correct else f"predicted {pv}, truth {gt}",
        })

    n = len(cases)
    accuracy = _safe_div(tp + tn, n)
    precision = _safe_div(tp, tp + fp)
    recall = _safe_div(tp, tp + fn)
    f1 = None
    if precision is not None and recall is not None and (precision + recall) > 0:
        f1 = round(2 * precision * recall / (precision + recall), 4)
    actual_fail = sum(1 for c in cases if c["ground_truth_verdict"] != "PASS")
    false_pass_rate = _safe_div(fp, actual_fail)
    actual_pass = sum(1 for c in cases if c["ground_truth_verdict"] == "PASS")
    false_fail_rate = _safe_div(fn, actual_pass)

    # ECE (10 bins) + Brier, PASS positive
    ece = brier = None
    if conf_points:
        bins = [[] for _ in range(10)]
        for conf, correct in conf_points:
            idx = min(9, int(conf * 10))
            bins[idx].append((conf, correct))
        ece_acc = 0.0
        for b in bins:
            if not b:
                continue
            avg_conf = sum(c for c, _ in b) / len(b)
            avg_acc = sum(a for _, a in b) / len(b)
            ece_acc += (len(b) / len(conf_points)) * abs(avg_conf - avg_acc)
        ece = round(ece_acc, 4)
        brier = round(sum((c - a) ** 2 for c, a in conf_points) / len(conf_points), 4)

    report = {
        "dataset_version": dataset.get("dataset_version", "unknown"),
        "evaluator_version": {
            "source": "predictions" if predictions else "baseline_predictor",
            "rubric_version": "v1",
            "prompt_version": "semantic-evaluator-v1",
        },
        "cases": n,
        "evaluated": n,
        "verdict_metrics": {
            "accuracy": accuracy,
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "false_pass_rate": false_pass_rate,
            "false_fail_rate": false_fail_rate,
            "confusion_matrix": {"tp": tp, "tn": tn, "fp": fp, "fn": fn},
        },
        "semantic_metrics": {
            "mean_score": round(sum(scores) / len(scores), 2) if scores else None,
            "mean_absolute_error": None,
        },
        "calibration": {"ece": ece, "brier_score": brier},
        "per_case": per_case,
        "computed_at": _now(),
    }
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Offline golden-dataset evaluation runner (V5.0).")
    ap.add_argument("--dataset", type=Path, required=True, help="Path to golden_dataset/golden_runs.json")
    ap.add_argument("--predictions", type=Path, help="Optional JSONL of real evaluator predictions per golden_id.")
    ap.add_argument("--out", type=Path, required=True, help="Path to write golden-evaluation-report.json")
    args = ap.parse_args()

    try:
        dataset = _load_json(args.dataset)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error reading dataset: {exc}", file=sys.stderr)
        return 2

    ds_errs = _schema_errors(dataset, DATASET_SCHEMA)
    if ds_errs:
        print("=== DATASET VALIDATION: INVALID ===")
        for e in ds_errs:
            print(f"  - {e}")
        return 2

    try:
        predictions = load_predictions(args.predictions)
    except (OSError, json.JSONDecodeError, KeyError) as exc:
        print(f"IO/parse error reading predictions: {exc}", file=sys.stderr)
        return 2

    report = evaluate(dataset, predictions)
    report_errs = _schema_errors(report, REPORT_SCHEMA)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
        fh.write("\n")

    print("=== GOLDEN EVALUATION ===")
    vm = report["verdict_metrics"]
    print(f"  cases={report['cases']} accuracy={vm['accuracy']} precision={vm['precision']} "
          f"recall={vm['recall']} f1={vm['f1']}")
    print(f"  false_pass_rate={vm['false_pass_rate']} false_fail_rate={vm['false_fail_rate']} "
          f"confusion={vm['confusion_matrix']}")
    print(f"  calibration={report['calibration']}")
    if report_errs:
        print("  [report schema findings]")
        for e in report_errs:
            print(f"    - {e}")
    print(f"  written -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
