#!/usr/bin/env python3
"""
Outcome Correlation & Calibration Auditor (V5.0) — OFFLINE / post-run.

Purpose
-------
Runs OUTSIDE the critical execution path, after a mission (or a window of missions) has a
human/trusted ground-truth outcome. It measures how well the workflow's predicted verdicts correspond
to real outcomes and whether performance is drifting.

It is deliberately NOT part of the live routing loop:

    Online  : Semantic Evaluator -> Confidence/Evidence/Semantic Gate -> routing
    Offline : Human ground truth -> Correlation Auditor -> ml_tracking.json

HARD RULE: the auditor NEVER rewrites an individual test's feature verdict. A poor historical
precision raises a DRIFT ALERT / increases monitoring; it can influence workflow POLICY, but it does
not flip a live result. false_pass_rate (FP / all actual FAIL) is the safety-critical metric.

PASS is the positive class (a false PASS is the costly error).

Outputs
-------
  results/correlation-report.json   (correlation-auditor-output-schema.json)
  results/ml_tracking.json          (append-only history of correlation snapshots)

Usage
-----
  python3 correlation_auditor.py --input correlation-auditor-input.json \
      --out results/correlation-report.json --tracking results/ml_tracking.json \
      --baseline evaluation/baselines/baseline-metrics.json

Exit codes: 0 = report written (offline; never gates), 1 = drift ALERT (informational, still exits
non-zero so a CI/monitoring job can notice), 2 = usage/IO error.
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
INPUT_SCHEMA = HERE / "correlation-auditor-input-schema.json"
OUTPUT_SCHEMA = HERE / "correlation-auditor-output-schema.json"

# Drift is a comparison against baseline AND an absolute floor for the safety metric.
DRIFT_REL_TOLERANCE = 0.15          # >15% relative degradation vs baseline flags drift
FALSE_PASS_ABS_ALERT = 0.10         # absolute false-pass-rate above this always alerts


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


def _safe_div(n: float, d: float) -> float | None:
    return round(n / d, 4) if d else None


def compute(runs: list[dict]) -> dict:
    tp = tn = fp = fn = 0
    conf_points = []
    scores = []
    confs = []
    evaluator_unavail = 0
    evaluator_total = 0

    for r in runs:
        gt = r["ground_truth_verdict"]
        pv = r["predicted_verdict"]
        if gt == "PASS" and pv == "PASS":
            tp += 1
        elif gt != "PASS" and pv != "PASS":
            tn += 1
        elif gt != "PASS" and pv == "PASS":
            fp += 1
        elif gt == "PASS" and pv != "PASS":
            fn += 1

        conf = r.get("confidence")
        if conf is not None:
            confs.append(float(conf))
            conf_points.append((float(conf), 1.0 if pv == gt else 0.0))
        if r.get("semantic_score") is not None:
            scores.append(r["semantic_score"])
        if r.get("evaluator_available") is not None:
            evaluator_total += 1
            if r["evaluator_available"] is False:
                evaluator_unavail += 1

    n = len(runs)
    precision = _safe_div(tp, tp + fp)
    recall = _safe_div(tp, tp + fn)
    f1 = None
    if precision is not None and recall is not None and (precision + recall) > 0:
        f1 = round(2 * precision * recall / (precision + recall), 4)
    accuracy = _safe_div(tp + tn, n)
    actual_fail = sum(1 for r in runs if r["ground_truth_verdict"] != "PASS")
    actual_pass = sum(1 for r in runs if r["ground_truth_verdict"] == "PASS")
    false_pass_rate = _safe_div(fp, actual_fail)
    false_fail_rate = _safe_div(fn, actual_pass)

    # calibration
    ece = brier = None
    bins_out = []
    if conf_points:
        bins = [[] for _ in range(10)]
        for conf, correct in conf_points:
            bins[min(9, int(conf * 10))].append((conf, correct))
        ece_acc = 0.0
        for i, b in enumerate(bins):
            if not b:
                continue
            avg_conf = sum(c for c, _ in b) / len(b)
            avg_acc = sum(a for _, a in b) / len(b)
            ece_acc += (len(b) / len(conf_points)) * abs(avg_conf - avg_acc)
            bins_out.append({
                "bin": f"{i/10:.1f}-{(i+1)/10:.1f}",
                "avg_confidence": round(avg_conf, 4),
                "actual_accuracy": round(avg_acc, 4),
                "count": len(b),
            })
        ece = round(ece_acc, 4)
        brier = round(sum((c - a) ** 2 for c, a in conf_points) / len(conf_points), 4)

    return {
        "classification": {
            "tp": tp, "tn": tn, "fp": fp, "fn": fn,
            "precision": precision, "recall": recall, "f1": f1, "accuracy": accuracy,
            "false_pass_rate": false_pass_rate, "false_fail_rate": false_fail_rate,
        },
        "calibration": {"ece": ece, "brier_score": brier, "reliability_bins": bins_out},
        "distributions": {
            "semantic_score_mean": round(sum(scores) / len(scores), 2) if scores else None,
            "confidence_mean": round(sum(confs) / len(confs), 4) if confs else None,
            "evaluator_failure_rate": _safe_div(evaluator_unavail, evaluator_total) if evaluator_total else None,
        },
    }


def detect_drift(metrics: dict, baseline: dict | None, n: int) -> dict:
    if n < 5:
        return {"status": "INSUFFICIENT_DATA", "metrics_compared": [],
                "reasons": [f"only {n} labelled runs; need >=5 for a drift decision"]}
    cls = metrics["classification"]
    compared = []
    reasons = []
    drifted_any = False

    bl = (baseline or {}).get("verdict_metrics", {}) if baseline else {}
    for key in ("precision", "recall", "f1", "accuracy"):
        cur = cls.get(key)
        base = bl.get(key)
        drifted = False
        if cur is not None and base is not None and base > 0:
            if cur < base * (1 - DRIFT_REL_TOLERANCE):
                drifted = True
                reasons.append(f"{key} {cur} dropped >{int(DRIFT_REL_TOLERANCE*100)}% below baseline {base}")
        compared.append({"metric": key, "current": cur, "baseline": base, "drifted": drifted})
        drifted_any = drifted_any or drifted

    # false-pass-rate: absolute floor always applies (safety-critical)
    fpr = cls.get("false_pass_rate")
    base_fpr = bl.get("false_pass_rate")
    fpr_drift = False
    if fpr is not None:
        if fpr > FALSE_PASS_ABS_ALERT:
            fpr_drift = True
            reasons.append(f"false_pass_rate {fpr} exceeds absolute alert floor {FALSE_PASS_ABS_ALERT}")
        if base_fpr is not None and fpr > base_fpr + DRIFT_REL_TOLERANCE:
            fpr_drift = True
            reasons.append(f"false_pass_rate {fpr} rose vs baseline {base_fpr}")
    compared.append({"metric": "false_pass_rate", "current": fpr, "baseline": base_fpr, "drifted": fpr_drift})
    drifted_any = drifted_any or fpr_drift

    return {"status": "ALERT" if drifted_any else "OK", "metrics_compared": compared, "reasons": reasons}


def main() -> int:
    ap = argparse.ArgumentParser(description="Offline outcome-correlation & calibration auditor (V5.0).")
    ap.add_argument("--input", type=Path, required=True, help="Path to correlation-auditor-input.json")
    ap.add_argument("--out", type=Path, required=True, help="Path to write correlation-report.json")
    ap.add_argument("--tracking", type=Path, help="Optional path to append the snapshot to ml_tracking.json")
    ap.add_argument("--baseline", type=Path, help="Optional baseline-metrics.json for drift comparison")
    args = ap.parse_args()

    try:
        data = _load_json(args.input)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error reading input: {exc}", file=sys.stderr)
        return 2
    in_errs = _schema_errors(data, INPUT_SCHEMA)
    if in_errs:
        print("=== CORRELATION INPUT: INVALID ===")
        for e in in_errs:
            print(f"  - {e}")
        return 2

    runs = data.get("runs", []) or []
    baseline = None
    baseline_path = args.baseline or (data.get("baseline_path") and Path(data["baseline_path"]))
    if baseline_path and Path(baseline_path).exists():
        try:
            baseline = _load_json(Path(baseline_path))
        except (OSError, json.JSONDecodeError):
            baseline = None

    metrics = compute(runs)
    drift = detect_drift(metrics, baseline, len(runs))

    report = {
        "window": {"description": data.get("window_description", f"{len(runs)} labelled runs"), "runs": len(runs)},
        "sample_size": len(runs),
        "classification": metrics["classification"],
        "calibration": metrics["calibration"],
        "distributions": metrics["distributions"],
        "drift": drift,
        "computed_at": _now(),
        "notes": "PASS is the positive class. false_pass_rate = fp / all-actual-FAIL. This report NEVER rewrites a feature verdict; drift ALERT increases monitoring/requires review only.",
    }
    out_errs = _schema_errors(report, OUTPUT_SCHEMA)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
        fh.write("\n")

    if args.tracking:
        history = []
        if args.tracking.exists():
            try:
                existing = _load_json(args.tracking)
                history = existing.get("snapshots", []) if isinstance(existing, dict) else []
            except (OSError, json.JSONDecodeError):
                history = []
        history.append({
            "computed_at": report["computed_at"],
            "sample_size": report["sample_size"],
            "precision": metrics["classification"]["precision"],
            "recall": metrics["classification"]["recall"],
            "f1": metrics["classification"]["f1"],
            "false_pass_rate": metrics["classification"]["false_pass_rate"],
            "false_fail_rate": metrics["classification"]["false_fail_rate"],
            "ece": metrics["calibration"]["ece"],
            "brier_score": metrics["calibration"]["brier_score"],
            "drift_status": drift["status"],
        })
        with args.tracking.open("w", encoding="utf-8") as fh:
            json.dump({"snapshots": history}, fh, indent=2)
            fh.write("\n")

    print("=== CORRELATION AUDIT ===")
    cls = metrics["classification"]
    print(f"  runs={len(runs)} precision={cls['precision']} recall={cls['recall']} f1={cls['f1']} "
          f"accuracy={cls['accuracy']}")
    print(f"  false_pass_rate={cls['false_pass_rate']} false_fail_rate={cls['false_fail_rate']} "
          f"confusion=tp{cls['tp']}/tn{cls['tn']}/fp{cls['fp']}/fn{cls['fn']}")
    print(f"  calibration ece={metrics['calibration']['ece']} brier={metrics['calibration']['brier_score']}")
    print(f"  drift={drift['status']} reasons={drift['reasons']}")
    if out_errs:
        print("  [report schema findings]")
        for e in out_errs:
            print(f"    - {e}")
    print(f"  written -> {args.out}")

    return 1 if drift["status"] == "ALERT" else 0


if __name__ == "__main__":
    sys.exit(main())
