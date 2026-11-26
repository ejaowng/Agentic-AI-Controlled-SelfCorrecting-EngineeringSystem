#!/usr/bin/env python3
"""
Golden Dataset Manager (cross-mission).

The golden dataset is a single, human-curated, CROSS-MISSION set of labelled
cases used OFFLINE to evaluate/calibrate the Semantic Evaluator and the
workflow. It is NOT per-mission run data and NOT an online ground-truth oracle.
It lives at $GOLDEN_DATASET_DIR (default: <repo>/knowledge/golden_dataset).

Commands
--------
  show
      Print a summary of the shared dataset (version, counts per subset).

  add  --test-case-id ID --feature F --objective O --subset {core|adversarial|regression}
       --expected E --actual A --verdict {PASS|FAIL|INCONCLUSIVE} --difficulty {EASY|MEDIUM|HARD}
       [--evidence 'source|location|fact' ...] [--root-cause RC] [--reasoning R]
       [--trap T ...] [--bump-version X.Y]
      Validate and APPEND one case to the shared dataset. Auto-assigns the next
      GOLDEN_### id, updates the split counts, and (optionally) bumps the
      dataset_version. The whole dataset is re-validated against
      dataset_schema.json before being written (atomic: nothing is saved if the
      result would be invalid).

  eval [--out PATH]
      Run offline evaluation over the shared dataset via run_golden_evaluation.py.

All writes target the SHARED dataset, so every mission reads/grows the same set.

Exit codes: 0 ok, 2 usage/validation error.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:
    print("ERROR: jsonschema is required (pip install jsonschema).", file=sys.stderr)
    sys.exit(2)

HERE = Path(__file__).resolve().parent  # scaffold/validation


def _dataset_dir() -> Path:
    env = os.environ.get("GOLDEN_DATASET_DIR")
    if env:
        return Path(env).resolve()
    # default: <repo>/knowledge/golden_dataset  (repo = parent of scaffold)
    repo_root = HERE.parent.parent
    return (repo_root / "knowledge" / "golden_dataset").resolve()


def _schema_path() -> Path:
    # schema ships alongside the dataset; fall back to the scaffold copy
    cand = _dataset_dir() / "dataset_schema.json"
    return cand if cand.exists() else (HERE / "golden_dataset" / "dataset_schema.json")


def _load(p: Path) -> dict:
    with p.open(encoding="utf-8") as fh:
        return json.load(fh)


def _validate(dataset: dict) -> list[str]:
    schema = _load(_schema_path())
    errs = []
    for e in sorted(Draft202012Validator(schema).iter_errors(dataset),
                    key=lambda e: list(e.path)):
        loc = "/".join(str(x) for x in e.path) or "<root>"
        errs.append(f"[schema] {loc}: {e.message}")
    return errs


def _next_golden_id(cases: list[dict]) -> str:
    mx = 0
    for c in cases:
        gid = c.get("golden_id", "")
        if gid.startswith("GOLDEN_") and gid[7:].isdigit():
            mx = max(mx, int(gid[7:]))
    return f"GOLDEN_{mx + 1:03d}"


def _recount_split(cases: list[dict]) -> dict:
    out = {"core": 0, "adversarial": 0, "regression": 0}
    for c in cases:
        s = c.get("subset")
        if s in out:
            out[s] += 1
    return out


def cmd_show(_args) -> int:
    d = _dataset_dir()
    runs = d / "golden_runs.json"
    if not runs.exists():
        print(f"No dataset at {runs}", file=sys.stderr)
        return 2
    data = _load(runs)
    print(f"Golden dataset: {runs}")
    print(f"  dataset_version: {data.get('dataset_version')}")
    print(f"  cases: {len(data.get('cases', []))}")
    print(f"  split (declared): {data.get('split')}")
    print(f"  split (actual):   {_recount_split(data.get('cases', []))}")
    return 0


def _parse_evidence(items: list[str]) -> list[dict]:
    ev = []
    for raw in items or []:
        parts = raw.split("|", 2)
        if len(parts) != 3:
            raise ValueError(
                f"--evidence must be 'source|location|fact' (got: {raw!r})")
        ev.append({"source": parts[0].strip(),
                   "location": parts[1].strip(),
                   "fact": parts[2].strip()})
    return ev


def cmd_add(args) -> int:
    d = _dataset_dir()
    runs = d / "golden_runs.json"
    if not runs.exists():
        print(f"No dataset at {runs}", file=sys.stderr)
        return 2
    data = _load(runs)
    cases = data.setdefault("cases", [])

    case = {
        "golden_id": _next_golden_id(cases),
        "test_case_id": args.test_case_id,
        "feature": args.feature,
        "objective": args.objective,
        "subset": args.subset,
        "evidence": _parse_evidence(args.evidence),
        "expected_behavior": args.expected,
        "actual_behavior": args.actual,
        "ground_truth_verdict": args.verdict,
        "difficulty": args.difficulty,
    }
    if args.root_cause:
        case["ground_truth_root_cause"] = args.root_cause
    if args.reasoning:
        case["human_reasoning"] = args.reasoning
    if args.trap:
        case["known_traps"] = list(args.trap)

    cases.append(case)
    data["split"] = _recount_split(cases)
    if args.bump_version:
        data["dataset_version"] = args.bump_version

    errs = _validate(data)
    if errs:
        print("=== REFUSED: adding this case would make the dataset INVALID ===")
        for e in errs:
            print(f"  - {e}")
        return 2

    # atomic write
    tmp = runs.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    tmp.replace(runs)
    print(f"=== ADDED {case['golden_id']} ({args.subset}) === -> {runs}")
    print(f"  cases now: {len(cases)}  split: {data['split']}  "
          f"version: {data.get('dataset_version')}")
    return 0


def cmd_eval(args) -> int:
    d = _dataset_dir()
    runs = d / "golden_runs.json"
    out = args.out or "results/golden-evaluation-report.json"
    script = HERE / "run_golden_evaluation.py"
    if not script.exists():
        print(f"evaluator not found: {script}", file=sys.stderr)
        return 2
    cmd = [sys.executable, str(script), "--dataset", str(runs), "--out", out]
    print("running:", " ".join(cmd))
    return subprocess.call(cmd)


def main() -> int:
    ap = argparse.ArgumentParser(description="Cross-mission golden dataset manager.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("show", help="Summarize the shared dataset.").set_defaults(func=cmd_show)

    a = sub.add_parser("add", help="Validate + append one labelled case.")
    a.add_argument("--test-case-id", required=True)
    a.add_argument("--feature", required=True)
    a.add_argument("--objective", required=True)
    a.add_argument("--subset", required=True, choices=["core", "adversarial", "regression"])
    a.add_argument("--expected", required=True, help="expected_behavior")
    a.add_argument("--actual", required=True, help="actual_behavior")
    a.add_argument("--verdict", required=True, choices=["PASS", "FAIL", "INCONCLUSIVE"])
    a.add_argument("--difficulty", required=True, choices=["EASY", "MEDIUM", "HARD"])
    a.add_argument("--evidence", action="append", default=[],
                   help="repeatable 'source|location|fact'")
    a.add_argument("--root-cause")
    a.add_argument("--reasoning")
    a.add_argument("--trap", action="append", default=[], help="repeatable known-trap string")
    a.add_argument("--bump-version", help="set dataset_version, e.g. v1.2")
    a.set_defaults(func=cmd_add)

    e = sub.add_parser("eval", help="Run offline evaluation over the shared dataset.")
    e.add_argument("--out", help="output report path (default results/golden-evaluation-report.json)")
    e.set_defaults(func=cmd_eval)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
