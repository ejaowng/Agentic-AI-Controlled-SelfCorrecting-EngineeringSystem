#!/usr/bin/env python3
"""
Generate the Test Report Generator INPUT manifest (test-report-generator-input.json)
from the mission's sources: mission.env, the analyzer verdict (results/results.json),
the test plan, and the execution record.

Why
---
The report generator only runs when the analyzer returned PASS, and the risk is
that it invents a "successful" report not backed by the analyzer. This generator
derives the manifest from the REAL analyzer output so the input gate can confirm
verdict=PASS, every mandatory claim is satisfied + evidenced, and the pass
criteria map to real analyzer claims. The output gate then cross-checks the
report's evidence against the analyzer's.

Feature-independent
-------------------
Lives in the shared scaffold; no feature-specific text. pass_criteria are built
by mapping each mandatory analyzer claim to a criterion (never invented); file
facts come from the real filesystem.

Honesty rules (does NOT fabricate a PASS)
-----------------------------------------
- analyzer_output.verdict/status are copied from the REAL analyzer file. If the
  analyzer did not pass, the manifest carries the real (non-PASS) values and the
  input gate (which requires const "PASS") rejects it — the report cannot run.
- pass_criteria come from the analyzer's mandatory claims; `satisfied` reflects
  the claim's real `result`.
- template / test_plan / test_execution existence/readability come from disk.

Usage
-----
  python3 generate_test_report_generator_input.py --mission-dir "$MISSION_DIR" --iteration 1
  python3 generate_test_report_generator_input.py --mission-dir "$MISSION_DIR" --iteration 1 \
      --analyzer results/results.json --plan results/test-plan.json --execution results/test-execution-plan.json
  python3 generate_test_report_generator_input.py --mission-dir "$MISSION_DIR" --iteration 1 --stdout

Writes: $MISSION_DIR/validation/test-report-generator-input.json
Exit codes: 0 = written/previewed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

DEFAULT_ANALYZER = "results/results.json"
DEFAULT_PLAN = "results/test-plan.json"
DEFAULT_EXECUTION = "results/test-execution-plan.json"


def _parse_env(env_path: Path) -> dict:
    env = {}
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _file_node(mission_dir: Path, rel: str, require_non_empty: bool) -> dict:
    resolved = (mission_dir / rel).resolve()
    exists = resolved.exists()
    node = {
        "path": rel,
        "exists": exists,
        "readable": exists and os.access(resolved, os.R_OK),
    }
    if require_non_empty:
        node["non_empty"] = exists and resolved.stat().st_size > 0
    return node


def _pass_criteria_from_analyzer(analyzer: dict) -> list[dict]:
    """One criterion per mandatory analyzer claim; satisfied reflects the real result."""
    out = []
    for c in analyzer.get("claims", []) or []:
        if not isinstance(c, dict) or not c.get("mandatory", True):
            continue
        out.append({
            "criterion": c.get("claim", "unknown claim"),
            "satisfied": c.get("result") is True,
            "analyzer_claim": c.get("claim", ""),
        })
    return out


def build(mission_dir: Path, iteration: int, analyzer_rel: str, plan_rel: str, exec_rel: str) -> dict:
    env = _parse_env(mission_dir / "mission.env")
    template_rel = env.get("REPORT_TEMPLATE", "../../knowledge/template.pptx")

    analyzer_path = (mission_dir / analyzer_rel).resolve()
    analyzer = _load_json(analyzer_path) if (analyzer_path.exists() and analyzer_path.stat().st_size) else {}

    analyzer_node = {
        "path": analyzer_rel,
        "exists": analyzer_path.exists(),
        "readable": analyzer_path.exists() and os.access(analyzer_path, os.R_OK),
        # Copy the REAL verdict/status; if analyzer did not pass, the input gate
        # (const "PASS") will reject this manifest — the report must not run.
        "verdict": analyzer.get("verdict", "MISSING"),
        "status": analyzer.get("status", "MISSING"),
    }

    pass_criteria = _pass_criteria_from_analyzer(analyzer)
    if not pass_criteria:
        pass_criteria = [{"criterion": "no mandatory analyzer claim available",
                          "satisfied": False, "analyzer_claim": ""}]

    return {
        "iteration": iteration,
        "analyzer_output": analyzer_node,
        "pass_criteria": pass_criteria,
        "template": _file_node(mission_dir, template_rel, require_non_empty=True),
        "test_plan": _file_node(mission_dir, plan_rel, require_non_empty=True),
        "test_execution": {
            "path": exec_rel,
            "exists": (mission_dir / exec_rel).resolve().exists(),
            "readable": (mission_dir / exec_rel).resolve().exists()
                        and os.access((mission_dir / exec_rel).resolve(), os.R_OK),
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate test-report-generator-input.json from the analyzer verdict + files.")
    ap.add_argument("--mission-dir", type=Path, required=True)
    ap.add_argument("--iteration", type=int, required=True)
    ap.add_argument("--analyzer", default=DEFAULT_ANALYZER, help="Analyzer output path relative to the mission dir.")
    ap.add_argument("--plan", default=DEFAULT_PLAN, help="Test plan path relative to the mission dir.")
    ap.add_argument("--execution", default=DEFAULT_EXECUTION, help="Coder execution output path relative to the mission dir.")
    ap.add_argument("--stdout", action="store_true", help="Print the manifest instead of writing it.")
    args = ap.parse_args()

    mission_dir = args.mission_dir.resolve()
    try:
        manifest = build(mission_dir, args.iteration, args.analyzer, args.plan, args.execution)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"generate error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(manifest, indent=2) + "\n"
    if args.stdout:
        print(text, end="")
        return 0
    out = mission_dir / "validation" / "test-report-generator-input.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
