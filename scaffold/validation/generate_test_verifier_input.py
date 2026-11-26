#!/usr/bin/env python3
"""
Generate the Test Verifier INPUT manifest (test-verifier-input.json) from the
mission's real artifacts.

Why
---
The Test Verifier is the deterministic ENGINEERING-CONFIDENCE GATE for the
Test Analyzer:

        LLM discovers  ->  deterministic code verifies  ->  workflow trusts only
                                                            verified analysis.

Before the gate can render a RELIABILITY verdict it needs four real artifacts to
check the Analyzer's conclusion against (it NEVER fabricates any of them):
  * the Analyzer's structured output (verdict + claims + evidence) for THIS iteration
  * the test contract (test plan) that declares the mandatory pass criteria
  * the coder execution evidence (the conditions + traffic the Analyzer relied on)
  * the exact log the Analyzer cited (existence/readability only — the Verifier
    does NOT re-parse the trace; log reading stays with the Analyzer)

This generator derives the manifest so it can never drift, then the INPUT gate
(validate_test_verifier.py --input) validates the freshly generated file.

Feature-independent
-------------------
Lives in the shared scaffold; no feature-specific text. The analyzer output,
test plan, coder output and cited log paths follow the workflow's fixed
conventions and the log name is read back from the analyzer output (or the
analyzer input manifest) so the Verifier checks the SAME log the Analyzer used.

Honesty rules (does NOT fake a trustworthy input)
-------------------------------------------------
- analyzer_output.exists / .verdict / .iteration come from the real file on disk.
- test_contract.exists / test_execution.exists / log.* come from the real
  filesystem. Any missing/unreadable/empty artifact is reported truthfully so the
  INPUT gate fails safe (INPUT_INVALID) rather than letting an unverifiable
  analysis flow downstream.

Usage
-----
  python3 generate_test_verifier_input.py --mission-dir "$MISSION_DIR" --iteration 1
  python3 generate_test_verifier_input.py --mission-dir "$MISSION_DIR" --iteration 1 --stdout

Writes: $MISSION_DIR/validation/test-verifier-input.json
Exit codes: 0 = written/previewed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

DEFAULT_ANALYZER_OUT = "results/results.json"
DEFAULT_CONTRACT = "results/test-plan.json"
DEFAULT_CODER_OUT = "results/test-execution-plan.json"


def _parse_env(env_path: Path) -> dict:
    env = {}
    if not env_path.exists():
        return env
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _load_json(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}


def _log_rel_from_analyzer(mission_dir: Path, analyzer: dict) -> str:
    """Resolve the log the Analyzer cited, preferring its own log_reference."""
    ref = (analyzer.get("log_reference") or "").strip()
    if ref:
        # analyzer may cite a bare file name or a results/ path
        return ref if ref.startswith("results/") else f"results/{os.path.basename(ref)}"
    # fall back to the analyzer input manifest the generator wrote earlier
    ai = _load_json(mission_dir / "validation" / "test-analyzer-input.json")
    log = (ai.get("log") or {}).get("path")
    return log or ""


def build(mission_dir: Path, iteration: int, analyzer_rel: str,
          contract_rel: str, coder_rel: str) -> dict:
    env = _parse_env(mission_dir / "mission.env")

    analyzer_path = (mission_dir / analyzer_rel).resolve()
    analyzer = _load_json(analyzer_path)
    analyzer_exists = analyzer_path.exists() and analyzer_path.stat().st_size > 0

    contract_path = (mission_dir / contract_rel).resolve()
    contract_exists = contract_path.exists() and contract_path.stat().st_size > 0

    coder_path = (mission_dir / coder_rel).resolve()
    coder_exists = coder_path.exists() and coder_path.stat().st_size > 0

    log_rel = _log_rel_from_analyzer(mission_dir, analyzer)
    log_path = (mission_dir / log_rel).resolve() if log_rel else None
    log_exists = bool(log_path and log_path.exists())
    log_readable = bool(log_exists and os.access(log_path, os.R_OK))
    log_non_empty = bool(log_exists and log_path.stat().st_size > 0)

    return {
        "iteration": iteration,
        "max_iterations": int(env.get("MAX_ITERATIONS", 3)),
        "analyzer_output": {
            "path": analyzer_rel,
            "exists": analyzer_exists,
            "iteration": analyzer.get("iteration", iteration),
            "verdict": analyzer.get("verdict", "INCONCLUSIVE"),
        },
        "test_contract": {
            "path": contract_rel,
            "exists": contract_exists,
        },
        "test_execution": {
            "path": coder_rel,
            "exists": coder_exists,
        },
        "log": {
            "path": log_rel or "results/<unresolved>.log",
            "exists": log_exists,
            "readable": log_readable,
            "non_empty": log_non_empty,
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Generate test-verifier-input.json from the real analyzer output, "
                    "test plan, coder output and cited log.")
    ap.add_argument("--mission-dir", type=Path, required=True)
    ap.add_argument("--iteration", type=int, required=True)
    ap.add_argument("--analyzer-output", default=DEFAULT_ANALYZER_OUT,
                    help="Analyzer output path relative to the mission dir.")
    ap.add_argument("--contract", default=DEFAULT_CONTRACT,
                    help="Test plan (contract) path relative to the mission dir.")
    ap.add_argument("--coder-output", default=DEFAULT_CODER_OUT,
                    help="Coder output path relative to the mission dir.")
    ap.add_argument("--stdout", action="store_true", help="Print the manifest instead of writing it.")
    args = ap.parse_args()

    mission_dir = args.mission_dir.resolve()
    try:
        manifest = build(mission_dir, args.iteration, args.analyzer_output,
                         args.contract, args.coder_output)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"generate error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(manifest, indent=2) + "\n"
    if args.stdout:
        print(text, end="")
        return 0
    out = mission_dir / "validation" / "test-verifier-input.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
