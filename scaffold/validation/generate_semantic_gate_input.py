#!/usr/bin/env python3
"""
Generate the Confidence/Evidence/Semantic Gate INPUT manifest
(validation/confidence-evidence-semantic-gate-input.json) deterministically from
the mission's live state and artifacts.

Why
---
The deterministic Confidence/Evidence/Semantic Gate decides whether a PASS may be
ACCEPTED now, or routed to RETRY_SEMANTIC / RCA. For the UNAVAILABLE / review
fallback it must know whether the M semantic validation-attempt budget is spent.
That budget lives in the engine's workflow-state.json as:

    semantic_retry           - attempts ALREADY made in this SEMANTIC_EVALUATION entry
    max_validation_retries   - M, the TOTAL attempts allowed (initial + retries)

Previously these had to be hand-copied into the gate input (or the orchestrator
had to remember --attempts-exhausted on the final retry). This generator closes
that last hop: it reads the live counters straight from workflow-state.json and
writes them into the gate input, so the Gate derives
attempts_exhausted = (semantic_retry + 1) >= max_validation_retries on its own.
No engineering iteration N is consumed by these attempts.

Feature-independent
-------------------
Lives in the shared scaffold; contains no feature-specific text. All pointers are
mission-relative; the counters come from the engine state, not from any LLM claim.

Usage
-----
  python3 generate_semantic_gate_input.py --mission-dir "$MISSION_DIR" --iteration 1
  python3 generate_semantic_gate_input.py --mission-dir "$MISSION_DIR" --iteration 1 --stdout

Writes: $MISSION_DIR/validation/confidence-evidence-semantic-gate-input.json
Exit codes: 0 = written/previewed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Default artifact locations (mission-relative), matching the sibling generators
# and the gate input example. The analyzer's canonical required artifact is
# results/results.json (same file generate_test_verifier_input.py already uses);
# the gate reads the live verdict from it directly, with no copy to an alias name.
DEFAULT_ANALYZER_OUT = "results/results.json"
DEFAULT_VERIFIER_OUT = "results/test-verifier-output.json"
DEFAULT_SEMANTIC_OUT = "results/semantic-evaluation.json"
DEFAULT_METRICS = "results/metrics.json"
STATE_REL = "state/workflow-state.json"

# Optional mission.env override keys for the engineering thresholds (omitted from
# the manifest when absent, so the Gate applies its documented defaults 70/70/0.70).
ENV_PASS = "SEMANTIC_PASS_THRESHOLD"
ENV_REVIEW = "SEMANTIC_REVIEW_THRESHOLD"
ENV_CONF = "CONFIDENCE_THRESHOLD"


def _parse_env(env_path: Path) -> dict:
    env: dict[str, str] = {}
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


def _read_live_counters(mission_dir: Path) -> tuple[int | None, int | None, str | None]:
    """Return (semantic_retry, max_validation_retries, current_state) from workflow-state.json.

    The counters are AUTHORITATIVE engine state — never an LLM claim. Missing values
    return None so the manifest simply omits them (the Gate then needs an explicit
    --attempts-exhausted, failing safe toward the bounded FSM self-loop).
    """
    state = _load_json(mission_dir / STATE_REL)
    if not state:
        return None, None, None
    sr = state.get("semantic_retry")
    mvr = state.get("max_validation_retries")
    cur = state.get("current_state")
    sr = sr if isinstance(sr, int) else None
    mvr = mvr if isinstance(mvr, int) else None
    return sr, mvr, cur


def build(mission_dir: Path, iteration: int,
          analyzer_rel: str, verifier_rel: str, semantic_rel: str, metrics_rel: str) -> dict:
    env = _parse_env(mission_dir / "mission.env")

    manifest: dict = {
        "iteration": iteration,
        "analyzer_output": {"path": analyzer_rel},
        "verifier_output": {"path": verifier_rel},
        "semantic_evaluation": {"path": semantic_rel},
    }

    # metrics is optional in the schema, but include it when present so the Gate can
    # read analyzer.confidence_score / evidence_complete rather than defaulting pessimistically.
    if (mission_dir / metrics_rel).exists():
        manifest["metrics"] = {"path": metrics_rel}

    # Live semantic validation-attempt counters from the engine state. When both are
    # available the Gate derives attempts_exhausted itself; we still set the explicit
    # attempts_exhausted boolean so the artifact is self-describing and so a Gate run
    # without the derivation path still routes correctly.
    sr, mvr, cur = _read_live_counters(mission_dir)
    if sr is not None and mvr is not None:
        manifest["semantic_retry"] = sr
        manifest["max_validation_retries"] = mvr
        manifest["attempts_exhausted"] = bool((sr + 1) >= mvr)
    else:
        # Fail safe: no counters -> not exhausted (the bounded FSM self-loop still
        # terminates the loop). Record false explicitly for a self-describing artifact.
        manifest["attempts_exhausted"] = False

    # Optional thresholds from mission.env (omit the block entirely when none set,
    # so the Gate applies its documented defaults 70 / 70 / 0.70).
    thresholds: dict = {}
    if env.get(ENV_PASS, "").isdigit():
        thresholds["semantic_pass_threshold"] = int(env[ENV_PASS])
    if env.get(ENV_REVIEW, "").isdigit():
        thresholds["semantic_review_threshold"] = int(env[ENV_REVIEW])
    try:
        if env.get(ENV_CONF):
            thresholds["confidence_threshold"] = float(env[ENV_CONF])
    except ValueError:
        pass
    if thresholds:
        manifest["thresholds"] = thresholds

    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Generate confidence-evidence-semantic-gate-input.json with the LIVE "
                    "semantic validation-attempt counters from workflow-state.json.")
    ap.add_argument("--mission-dir", type=Path, required=True)
    ap.add_argument("--iteration", type=int, required=True)
    ap.add_argument("--analyzer-output", default=DEFAULT_ANALYZER_OUT,
                    help="Analyzer output path relative to the mission dir.")
    ap.add_argument("--verifier-output", default=DEFAULT_VERIFIER_OUT,
                    help="Verifier output path relative to the mission dir.")
    ap.add_argument("--semantic-evaluation", default=DEFAULT_SEMANTIC_OUT,
                    help="Semantic evaluation output path relative to the mission dir.")
    ap.add_argument("--metrics", default=DEFAULT_METRICS,
                    help="Metrics path relative to the mission dir.")
    ap.add_argument("--stdout", action="store_true", help="Print the manifest instead of writing it.")
    args = ap.parse_args()

    mission_dir = args.mission_dir.resolve()
    try:
        manifest = build(mission_dir, args.iteration, args.analyzer_output,
                         args.verifier_output, args.semantic_evaluation, args.metrics)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"generate error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(manifest, indent=2) + "\n"
    if args.stdout:
        print(text, end="")
        return 0
    out = mission_dir / "validation" / "confidence-evidence-semantic-gate-input.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    exhausted = manifest.get("attempts_exhausted")
    sr = manifest.get("semantic_retry")
    mvr = manifest.get("max_validation_retries")
    print(f"wrote {out} (semantic_retry={sr} max_validation_retries={mvr} attempts_exhausted={exhausted})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
