#!/usr/bin/env python3
"""
Generate the Fix Validator INPUT manifest (fix-validator-input.json) from the
mission's real artifacts.

Why
---
The Fix Validator is a DETERMINISTIC engineering-confidence gate between the RCA
Analyzer and the next Test Coder iteration. The RCA Analyzer may PROPOSE a fix,
but it does NOT have authority to APPLY it. Before the gate renders
APPROVED/REJECTED it needs a manifest pointing at the artifacts it will inspect:
  * the RCA output that proposed the fix (status=CONTINUE, >=1 fix_suggestions),
  * the IMMUTABLE original_test_plan.json (Change-Delta drift baseline),
  * the previous_iteration_plan_{iteration-1}.json (Oscillation baseline),
  * the current/proposed results/test-plan.json,
  * the live/coder-captured environment state,
and the ORCHESTRATOR-OWNED safety limits (MAX_ALLOWED_PARAM_CHANGES,
OSCILLATION_THRESHOLD). These limits are workflow constants read from mission.env
— they are NEVER AI-generated and the generator must not widen them.

Feature-independent
-------------------
Lives in the shared scaffold; no feature-specific text. All content is read from
the mission's artifacts and mission.env.

Honesty rules (does NOT fabricate anything)
-------------------------------------------
- fix_suggestion.source points at the REAL RCA output; from_iteration is the
  real RCA iteration when available, else iteration-1.
- original/previous/current plan `exists` flags come from the real filesystem.
  (The INPUT gate rejects a manifest whose referenced files do not exist; this
  generator reports the truth rather than inventing it.)
- environment_state is taken from the coder output, source="coder" (never
  "snapshot" — snapshots are never live truth).

Usage
-----
  python3 generate_fix_validator_input.py --mission-dir "$MISSION_DIR" --iteration 2
  python3 generate_fix_validator_input.py --mission-dir "$MISSION_DIR" --iteration 2 \
      --rca results/rca-output.json --current results/test-plan.json --stdout

Writes: $MISSION_DIR/validation/fix-validator-input.json
Exit codes: 0 = written/previewed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

DEFAULT_RCA = "results/rca-output.json"
DEFAULT_CURRENT = "results/test-plan.json"
DEFAULT_ENV = "results/test-coder-output.json"
DEFAULT_ENV_FALLBACK = "results/test-execution-plan.json"

# Orchestrator-owned defaults. These are workflow safety constants, NOT
# AI-generated values. mission.env overrides them (MAX_ALLOWED_PARAM_CHANGES /
# OSCILLATION_THRESHOLD); the generator reads, it never widens them.
DEFAULT_MAX_ALLOWED_PARAM_CHANGES = 3
DEFAULT_OSCILLATION_THRESHOLD = 1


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
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _exists(mission_dir: Path, rel: str) -> bool:
    p = (mission_dir / rel).resolve()
    return p.exists() and os.access(p, os.R_OK)


def _env_source(mission_dir: Path, env_rel: str) -> str:
    # Prefer the explicit coder output; fall back to the execution plan.
    if _exists(mission_dir, env_rel):
        return env_rel
    if _exists(mission_dir, DEFAULT_ENV_FALLBACK):
        return DEFAULT_ENV_FALLBACK
    return env_rel


def _int_from_env(env: dict, key: str, default: int) -> int:
    try:
        return int(env.get(key, default))
    except (TypeError, ValueError):
        return default


def _rca_from_iteration(mission_dir: Path, rca_rel: str, iteration: int) -> int:
    p = (mission_dir / rca_rel).resolve()
    if p.exists() and p.stat().st_size:
        try:
            rca = _load_json(p)
            if isinstance(rca.get("iteration"), int):
                return rca["iteration"]
        except (OSError, json.JSONDecodeError):
            pass
    return max(1, iteration - 1)


def build(mission_dir: Path, iteration: int, rca_rel: str, current_rel: str, env_rel: str) -> dict:
    env = _parse_env(mission_dir / "mission.env")
    max_iter = _int_from_env(env, "MAX_ITERATIONS", 3)

    original_rel = "original_test_plan.json"
    previous_rel = f"previous_iteration_plan_{iteration - 1}.json"
    env_source_rel = _env_source(mission_dir, env_rel)

    manifest = {
        "iteration": iteration,
        "max_iterations": max_iter,
        "fix_suggestion": {
            "source": rca_rel,
            "from_iteration": _rca_from_iteration(mission_dir, rca_rel, iteration),
        },
        "original_test_plan": {
            "path": original_rel,
            "exists": _exists(mission_dir, original_rel),
        },
        "current_test_plan": {
            "path": current_rel,
            "exists": _exists(mission_dir, current_rel),
        },
        "limits": {
            "max_allowed_param_changes": _int_from_env(
                env, "MAX_ALLOWED_PARAM_CHANGES", DEFAULT_MAX_ALLOWED_PARAM_CHANGES),
            "oscillation_threshold": _int_from_env(
                env, "OSCILLATION_THRESHOLD", DEFAULT_OSCILLATION_THRESHOLD),
        },
        "environment_state": {
            "source": "coder",
            "path": env_source_rel,
        },
    }

    # The previous-iteration (oscillation) baseline is only meaningful from
    # iteration 3 onward (iteration 2 has no distinct prior iteration snapshot
    # other than the original). Include it whenever the snapshot exists so the
    # oscillation check can run; the schema permits its absence.
    if _exists(mission_dir, previous_rel):
        manifest["previous_iteration_plan"] = {
            "path": previous_rel,
            "exists": True,
        }
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Generate fix-validator-input.json from the real failed-iteration artifacts.")
    ap.add_argument("--mission-dir", type=Path, required=True)
    ap.add_argument("--iteration", type=int, required=True,
                    help="The iteration the fix WOULD be applied in (must be > 1).")
    ap.add_argument("--rca", default=DEFAULT_RCA,
                    help="RCA output path relative to the mission dir.")
    ap.add_argument("--current", default=DEFAULT_CURRENT,
                    help="Proposed/current plan path relative to the mission dir.")
    ap.add_argument("--env", default=DEFAULT_ENV,
                    help="Coder environment-state output path relative to the mission dir.")
    ap.add_argument("--stdout", action="store_true", help="Print the manifest instead of writing it.")
    args = ap.parse_args()

    mission_dir = args.mission_dir.resolve()
    try:
        manifest = build(mission_dir, args.iteration, args.rca, args.current, args.env)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"generate error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(manifest, indent=2) + "\n"
    if args.stdout:
        print(text, end="")
        return 0
    out = mission_dir / "validation" / "fix-validator-input.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
