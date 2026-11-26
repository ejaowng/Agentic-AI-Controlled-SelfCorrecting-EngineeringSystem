#!/usr/bin/env python3
"""
Validation Artifact Recorder (Gap 3) — deterministic, orchestrator-owned.

Persists every gate outcome as an auditable artifact so the validation chain is inspectable on
disk, not only in stdout:

  results/iteration_01/
      test-planner_INPUT_validation.json
      test-planner_OUTPUT_validation.json
      test-coder_INPUT_validation.json
      ...
  results/validation_summary.json      (aggregate roll-up across all iterations)

Each per-gate artifact records: agent, iteration, gate (INPUT/OUTPUT), validator script, status
(VALID/INVALID/PASS/REJECT/...), failure_class (from failure_classifier), violations[], the
artifact path validated, and a timestamp.

Usage:
  # record one gate outcome (typically right after running a validator)
  python3 record_validation.py record \
      --iteration 2 --agent test-analyzer --gate OUTPUT \
      --validator validate_test_analyzer.py --status PASS \
      --failure-class NONE --artifact results/test-analyzer-output.json \
      [--violation "..."] [--violation "..."]

  # rebuild results/validation_summary.json from all per-gate artifacts
  python3 record_validation.py summarize

Exit 0 always (PASSIVE accounting).
"""
from __future__ import annotations
import argparse, json, sys, datetime, glob, re
from pathlib import Path

MISSION = Path(__file__).resolve().parent.parent
RESULTS = MISSION / "results"


def _iter_dir(iteration: int) -> Path:
    d = RESULTS / f"iteration_{iteration:02d}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def cmd_record(args) -> int:
    rec = {
        "agent": args.agent,
        "iteration": args.iteration,
        "gate": args.gate,
        "validator": args.validator,
        "status": args.status,
        "failure_class": args.failure_class,
        "artifact": args.artifact,
        "violations": args.violation or [],
        "passed": args.status.upper() in ("VALID", "INPUT_VALID", "PASS", "APPROVED", "SUCCEEDED"),
        "recorded_at": datetime.datetime.now().astimezone().isoformat(),
    }
    out = _iter_dir(args.iteration) / f"{args.agent}_{args.gate}_validation.json"
    json.dump(rec, out.open("w", encoding="utf-8"), indent=2)
    print(json.dumps({"written": str(out.relative_to(MISSION)), "passed": rec["passed"],
                      "failure_class": rec["failure_class"]}, indent=2))
    # keep the aggregate fresh
    _summarize()
    return 0


def _summarize() -> dict:
    records = []
    for f in sorted(glob.glob(str(RESULTS / "iteration_*" / "*_validation.json"))):
        try:
            records.append(json.load(open(f, encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    by_iter: dict[int, dict] = {}
    for r in records:
        it = r.get("iteration")
        b = by_iter.setdefault(it, {"iteration": it, "gates": [], "passed": 0, "failed": 0})
        b["gates"].append({"agent": r.get("agent"), "gate": r.get("gate"),
                           "status": r.get("status"), "failure_class": r.get("failure_class"),
                           "passed": r.get("passed")})
        b["passed" if r.get("passed") else "failed"] += 1
    summary = {
        "workflow_id": "nr-preemptive-mobility-management-3-test1",
        "total_gate_records": len(records),
        "total_passed": sum(1 for r in records if r.get("passed")),
        "total_failed": sum(1 for r in records if not r.get("passed")),
        "failure_class_counts": _class_counts(records),
        "iterations": [by_iter[k] for k in sorted(by_iter)],
        "computed_at": datetime.datetime.now().astimezone().isoformat(),
    }
    json.dump(summary, (RESULTS / "validation_summary.json").open("w", encoding="utf-8"), indent=2)
    return summary


def _class_counts(records) -> dict:
    counts: dict[str, int] = {}
    for r in records:
        fc = r.get("failure_class") or "UNSET"
        counts[fc] = counts.get(fc, 0) + 1
    return counts


def cmd_summarize(args) -> int:
    s = _summarize()
    print(json.dumps({"total_gate_records": s["total_gate_records"],
                      "total_passed": s["total_passed"], "total_failed": s["total_failed"],
                      "failure_class_counts": s["failure_class_counts"]}, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Per-iteration validation artifact recorder (Gap 3).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--iteration", type=int, required=True)
    r.add_argument("--agent", required=True)
    r.add_argument("--gate", required=True, choices=["INPUT", "OUTPUT"])
    r.add_argument("--validator", required=True)
    r.add_argument("--status", required=True)
    r.add_argument("--failure-class", required=True)
    r.add_argument("--artifact", required=True)
    r.add_argument("--violation", action="append", default=[])
    sub.add_parser("summarize")
    args = ap.parse_args()
    try:
        return cmd_record(args) if args.cmd == "record" else cmd_summarize(args)
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)})); return 0


if __name__ == "__main__":
    sys.exit(main())
