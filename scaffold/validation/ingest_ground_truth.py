#!/usr/bin/env python3
"""
Ground-Truth Ingestion (V5.0) — OFFLINE / post-run.

Purpose
-------
Closes the "Mission Complete -> Human/Trusted Ground Truth -> Correlation Auditor" path. After a
mission finishes and a human/trusted reviewer confirms the REAL outcome, this tool:

  1. `record`  : append one ground-truth record (schema: ground-truth-record-schema.json) to the
                 append-only log results/ground-truth-log.jsonl. The predicted verdict / gate route /
                 confidence / semantic score are read from the run artifacts; the ground-truth verdict
                 is supplied by the reviewer (--ground-truth). Ground truth NEVER comes from the
                 workflow's own verdict.
  2. `build`   : assemble a correlation-auditor-input.json window from the last N records in the log,
                 ready for correlation_auditor.py.

HARD RULES:
  - Ground truth is human/trusted only (--ground-truth + --source). The tool refuses to invent it.
  - This is OFFLINE. Nothing here feeds back into a live verdict; it only accumulates evidence for the
    offline Correlation Auditor / baseline.
  - The log is append-only (one JSON object per line); records are never rewritten in place.

Usage
-----
  # after a mission + human review:
  python3 ingest_ground_truth.py record --run-id WF_2026-09-28_01 --ground-truth PASS \
      --source human_review [--gate results/gate-decision.json] [--semantic results/semantic-evaluation.json] \
      [--metrics results/metrics.json] [--log results/ground-truth-log.jsonl]

  # build a correlation input window (default: all records):
  python3 ingest_ground_truth.py build --log results/ground-truth-log.jsonl \
      --out correlation-auditor-input.json [--last 20] \
      [--baseline validation/evaluation/baselines/baseline-metrics.json]

Exit codes: 0 = ok, 2 = usage/IO/validation error.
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
MISSION_DIR = HERE.parent
RECORD_SCHEMA = HERE / "ground-truth-record-schema.json"
CORR_INPUT_SCHEMA = HERE / "correlation-auditor-input-schema.json"
DEFAULT_LOG = MISSION_DIR / "results" / "ground-truth-log.jsonl"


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


def _resolve(rel: str | None) -> Path | None:
    if not rel:
        return None
    p = Path(rel)
    return p if p.is_absolute() else (MISSION_DIR / rel).resolve()


def _read_opt(path: Path | None) -> dict | None:
    if not path or not path.exists():
        return None
    try:
        return _load_json(path)
    except (OSError, json.JSONDecodeError):
        return None


def cmd_record(args: argparse.Namespace) -> int:
    gate = _read_opt(_resolve(args.gate))
    semantic = _read_opt(_resolve(args.semantic))
    metrics = _read_opt(_resolve(args.metrics))

    # predicted verdict: --predicted overrides; else gate feature_verdict; else analyzer via metrics
    predicted = args.predicted
    gate_route = None
    if gate:
        gate_route = gate.get("route")
        if predicted is None:
            predicted = gate.get("feature_verdict") or gate.get("analyzer_verdict")
    if predicted is None and metrics:
        predicted = (metrics.get("analyzer") or {}).get("suggested_verdict")
    if predicted is None:
        print("ERROR: could not determine predicted_verdict from --gate/--metrics; pass --predicted explicitly.",
              file=sys.stderr)
        return 2

    confidence = None
    semantic_score = None
    evaluator_available = None
    if metrics:
        cs = (metrics.get("analyzer") or {}).get("confidence_score")
        if isinstance(cs, (int, float)):
            confidence = float(cs)
    if semantic:
        semantic_score = semantic.get("consistency_score")
        evaluator_available = semantic.get("status") != "UNAVAILABLE"

    record = {
        "run_id": args.run_id,
        "predicted_verdict": predicted,
        "gate_route": gate_route,
        "ground_truth_verdict": args.ground_truth,
        "ground_truth_source": args.source,
        "confidence": confidence,
        "semantic_score": semantic_score,
        "evaluator_available": evaluator_available,
        "feature": args.feature,
        "labeled_at": _now(),
        "notes": args.notes or "confidence = analyzer raw_confidence (metrics.analyzer.confidence_score)",
    }
    errs = _schema_errors(record, RECORD_SCHEMA)
    if errs:
        print("=== GROUND-TRUTH RECORD: INVALID ===")
        for e in errs:
            print(f"  - {e}")
        return 2

    log = _resolve(args.log) or DEFAULT_LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:  # append-only
        fh.write(json.dumps(record) + "\n")
    print(f"=== GROUND-TRUTH RECORDED === -> {log}")
    print(f"  run_id={record['run_id']} predicted={record['predicted_verdict']} "
          f"ground_truth={record['ground_truth_verdict']} source={record['ground_truth_source']} "
          f"gate_route={record['gate_route']}")
    return 0


def _read_log(log: Path) -> list[dict]:
    records = []
    if not log.exists():
        return records
    with log.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def cmd_build(args: argparse.Namespace) -> int:
    log = _resolve(args.log) or DEFAULT_LOG
    records = _read_log(log)
    if args.last:
        records = records[-args.last:]
    runs = []
    for r in records:
        runs.append({
            "run_id": r["run_id"],
            "predicted_verdict": r["predicted_verdict"],
            "ground_truth_verdict": r["ground_truth_verdict"],
            "confidence": r.get("confidence"),
            "semantic_score": r.get("semantic_score"),
            "evaluator_available": r.get("evaluator_available"),
            "ground_truth_source": r.get("ground_truth_source"),
        })
    payload = {
        "window_description": args.window or f"last {len(runs)} ground-truth-labelled runs",
        "baseline_path": args.baseline,
        "runs": runs,
    }
    errs = _schema_errors(payload, CORR_INPUT_SCHEMA)
    if errs:
        print("=== CORRELATION INPUT: INVALID ===")
        for e in errs:
            print(f"  - {e}")
        return 2
    out = _resolve(args.out) or (MISSION_DIR / "correlation-auditor-input.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")
    print(f"=== CORRELATION INPUT BUILT: {len(runs)} runs === -> {out}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Ground-truth ingestion for offline correlation (V5.0).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    rec = sub.add_parser("record", help="Append one human/trusted ground-truth record.")
    rec.add_argument("--run-id", required=True)
    rec.add_argument("--ground-truth", required=True, choices=["PASS", "FAIL", "INCONCLUSIVE"],
                     help="Human/trusted confirmed outcome (NEVER the workflow's own verdict).")
    rec.add_argument("--source", required=True, help="e.g. human_review (must not be the workflow verdict).")
    rec.add_argument("--gate", help="Path to results/gate-decision.json (predicted_verdict + route).")
    rec.add_argument("--semantic", help="Path to results/semantic-evaluation.json (semantic_score + availability).")
    rec.add_argument("--metrics", help="Path to results/metrics.json (analyzer confidence/verdict).")
    rec.add_argument("--predicted", choices=["PASS", "FAIL", "INCONCLUSIVE"], help="Override predicted_verdict.")
    rec.add_argument("--feature")
    rec.add_argument("--notes")
    rec.add_argument("--log", help="Path to the append-only ground-truth log (default results/ground-truth-log.jsonl).")
    rec.set_defaults(func=cmd_record)

    bld = sub.add_parser("build", help="Assemble a correlation-auditor-input.json window from the log.")
    bld.add_argument("--log", help="Path to the ground-truth log (default results/ground-truth-log.jsonl).")
    bld.add_argument("--out", help="Path to write the correlation input (default correlation-auditor-input.json).")
    bld.add_argument("--last", type=int, help="Only include the last N records.")
    bld.add_argument("--window", help="window_description string.")
    bld.add_argument("--baseline", default="validation/evaluation/baselines/baseline-metrics.json",
                     help="baseline_path recorded in the input (for drift comparison).")
    bld.set_defaults(func=cmd_build)

    args = ap.parse_args()
    try:
        return args.func(args)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
