#!/usr/bin/env python3
"""
Generate the RCA Analyzer INPUT manifest (test-rca-analyzer-input.json) from the
mission's sources: mission.env, the failed analyzer result (results/results.json),
the execution record, the test plan, the log(s), live/coder environment state, and
any previous-iteration fix suggestions.

Why
---
RCA is the most hallucination-prone agent, so its inputs are validated hardest.
This generator derives the manifest from the REAL artifacts so the input gate can
confirm a failure actually occurred (analyzer status=CONTINUE / verdict=FAIL),
evidence exists (>=1 readable non-empty log), the failure belongs to the current
iteration, the environment state is live (never a snapshot), and any previous fix
suggestion is identifiable.

Feature-independent
-------------------
Lives in the shared scaffold; no feature-specific text. All content is read from
the mission's artifacts and mission.env.

Honesty rules (does NOT manufacture a failure)
----------------------------------------------
- analyzer_result.status/verdict are copied from the REAL analyzer file. If the
  analyzer did not FAIL, the manifest carries the real values and the input gate
  (which requires status=CONTINUE / verdict=FAIL) rejects it — RCA must not run.
- logs existence/non-empty come from the real filesystem.
- environment_state.mo_values are taken from the coder's environment_changes
  (after-values), source="coder_output" (never "snapshot").
- previous_fix_suggestions is populated only for iteration > 1, from the prior
  RCA output if present.

Usage
-----
  python3 generate_test_rca_analyzer_input.py --mission-dir "$MISSION_DIR" --iteration 1
  python3 generate_test_rca_analyzer_input.py --mission-dir "$MISSION_DIR" --iteration 2 \
      --analyzer results/results.json --execution results/test-execution-plan.json \
      --plan results/test-plan.json
  python3 generate_test_rca_analyzer_input.py --mission-dir "$MISSION_DIR" --iteration 1 --stdout

Writes: $MISSION_DIR/validation/test-rca-analyzer-input.json
Exit codes: 0 = written/previewed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from pathlib import Path

DEFAULT_ANALYZER = "results/results.json"
DEFAULT_EXECUTION = "results/test-execution-plan.json"
DEFAULT_PLAN = "results/test-plan.json"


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


def _rfile(mission_dir: Path, rel: str, non_empty: bool = True) -> dict:
    resolved = (mission_dir / rel).resolve()
    exists = resolved.exists()
    node = {"path": rel, "exists": exists, "readable": exists and os.access(resolved, os.R_OK)}
    if non_empty:
        node["non_empty"] = exists and resolved.stat().st_size > 0
    return node


def _find_logs(mission_dir: Path) -> list[dict]:
    out = []
    for p in sorted(glob.glob(str(mission_dir / "results" / "*.log"))):
        rp = Path(p)
        out.append({
            "path": f"results/{rp.name}",
            "exists": True,
            "readable": os.access(rp, os.R_OK),
            "non_empty": rp.stat().st_size > 0,
        })
    return out


def _env_state_from_coder(coder: dict) -> dict:
    mo_values = []
    for ch in coder.get("environment_changes", []) or []:
        if not isinstance(ch, dict):
            continue
        mo_values.append({
            "mo_name": ch.get("mo_name", "?"),
            "attribute": ch.get("attribute", "?"),
            "value": ch.get("after", "?"),
        })
    if not mo_values:
        mo_values.append({"mo_name": "UNKNOWN", "attribute": "UNKNOWN", "value": "no environment_changes recorded"})
    return {"source": "coder_output", "captured": bool(mo_values), "mo_values": mo_values}


def _evidence_summary(mission_dir: Path, plan_rel: str) -> dict:
    """Assemble the OPTIONAL, ADVISORY evidence_summary from EXISTING validated
    artifacts only. Feature-independent and role-agnostic: it COPIES the feature's
    own declarations verbatim and never infers roles from names/keywords.

    Sources (each independently optional):
      * the plan's evidence_requirements[] ({evidence, type}) and pass_criteria[]
        (criterion + its declared evidence_source) — the feature's own statement of
        which source establishes which requirement; copied as-is.
      * the analyzer INPUT manifest's already-computed measurement block
        (pm_throughput) if present — per-carrier sufficiency the Analyzer already
        derived; copied, never recomputed.

    Returns {} when none of these exist (e.g. a feature with no plan evidence_
    requirements and no measurement block), so the caller omits the field entirely.
    """
    summary: dict = {}
    # Plan-declared evidence requirements + pass criteria (verbatim).
    plan_path = (mission_dir / plan_rel).resolve()
    if plan_path.exists() and plan_path.stat().st_size:
        try:
            plan = _load_json(plan_path)
        except (OSError, json.JSONDecodeError):
            plan = {}
        ers = plan.get("evidence_requirements")
        if isinstance(ers, list) and ers:
            summary["evidence_requirements"] = ers
        pcs = plan.get("pass_criteria")
        if isinstance(pcs, list) and pcs:
            # pass_criteria entries may be strings or {criterion, evidence_source}
            # dicts; copy verbatim whichever the plan used.
            summary["pass_criteria"] = pcs
    # Already-computed measurement sufficiency from the analyzer INPUT manifest
    # (e.g. pm_throughput). Present only when the Analyzer produced it; copied as-is.
    an_in = (mission_dir / "validation" / "test-analyzer-input.json").resolve()
    if an_in.exists() and an_in.stat().st_size:
        try:
            ai = _load_json(an_in)
        except (OSError, json.JSONDecodeError):
            ai = {}
        pm = ai.get("pm_throughput")
        if isinstance(pm, dict) and pm:
            summary["measurement_result"] = pm
    return summary


def _previous_fix(mission_dir: Path, iteration: int) -> dict:
    if iteration <= 1:
        return {"exists": False}
    # Look for a prior RCA output carrying fix suggestions.
    candidates = [mission_dir / "results" / "rca-output.json",
                  mission_dir / "results" / f"rca-output.iter{iteration-1}.json"]
    for c in candidates:
        if c.exists() and c.stat().st_size:
            try:
                prev = _load_json(c)
            except (OSError, json.JSONDecodeError):
                prev = {}
            if prev.get("fix_suggestions"):
                return {"exists": True, "path": f"results/{c.name}",
                        "from_iteration": prev.get("iteration", iteration - 1),
                        "applied": True}
    # iteration > 1 but no identifiable prior suggestion
    return {"exists": False}


def build(mission_dir: Path, iteration: int, analyzer_rel: str, exec_rel: str, plan_rel: str) -> dict:
    env = _parse_env(mission_dir / "mission.env")
    max_iter = int(env.get("MAX_ITERATIONS", 3))

    analyzer_path = (mission_dir / analyzer_rel).resolve()
    analyzer = _load_json(analyzer_path) if (analyzer_path.exists() and analyzer_path.stat().st_size) else {}
    exec_path = (mission_dir / exec_rel).resolve()
    coder = _load_json(exec_path) if (exec_path.exists() and exec_path.stat().st_size) else {}

    analyzer_node = {
        "path": analyzer_rel,
        "exists": analyzer_path.exists(),
        "readable": analyzer_path.exists() and os.access(analyzer_path, os.R_OK),
        "status": analyzer.get("status", "MISSING"),
        "verdict": analyzer.get("verdict", "MISSING"),
        "iteration": analyzer.get("iteration", iteration),
    }

    exec_node = _rfile(mission_dir, exec_rel, non_empty=False)
    exec_node["iteration"] = coder.get("iteration", iteration)

    # rca_trigger is DERIVED from the real analyzer verdict (honest, never
    # manufactured): FAIL -> ANALYZER_FAIL, PASS -> PASS_UNRELIABLE (#2, a PASS the
    # Verifier did not confirm RELIABLE), INCONCLUSIVE -> INCONCLUSIVE (#5). Any
    # other/missing verdict defaults to ANALYZER_FAIL so the input gate's
    # trigger<->verdict agreement check rejects an unjustified RCA entry.
    _VERDICT_TRIGGER = {
        "FAIL": "ANALYZER_FAIL",
        "PASS": "PASS_UNRELIABLE",
        "INCONCLUSIVE": "INCONCLUSIVE",
    }
    rca_trigger = _VERDICT_TRIGGER.get(analyzer.get("verdict"), "ANALYZER_FAIL")

    manifest = {
        "iteration": iteration,
        "max_iterations": max_iter,
        "rca_trigger": rca_trigger,
        "test_plan": _rfile(mission_dir, plan_rel, non_empty=True),
        "test_execution": exec_node,
        "analyzer_result": analyzer_node,
        "logs": _find_logs(mission_dir),
        "environment_state": _env_state_from_coder(coder),
        "previous_fix_suggestions": _previous_fix(mission_dir, iteration),
    }

    # OPTIONAL, ADVISORY: feature-declared evidence requirements/roles (verbatim
    # from the plan) + any already-computed measurement sufficiency (pm_throughput)
    # from the analyzer input. Attached ONLY when non-empty, so features that
    # declare none keep the exact prior manifest shape. Lets RCA target the actual
    # unsatisfied requirement instead of expanding collection on a generic flag.
    evsum = _evidence_summary(mission_dir, plan_rel)
    if evsum:
        manifest["evidence_summary"] = evsum

    # For a non-FAIL entry (#2 PASS_UNRELIABLE / #5 INCONCLUSIVE), attach the REAL
    # Verifier output so the INPUT gate can VERIFY the entry against the Verifier's
    # own result (not merely the analyzer's). Read honestly from disk; the gate
    # rejects the entry if the verifier result does not actually justify it.
    if rca_trigger in ("PASS_UNRELIABLE", "INCONCLUSIVE"):
        vr_rel = "results/test-verifier-output.json"
        vr_path = (mission_dir / vr_rel).resolve()
        verifier = _load_json(vr_path) if (vr_path.exists() and vr_path.stat().st_size) else {}
        manifest["verifier_result"] = {
            "path": vr_rel,
            "exists": vr_path.exists(),
            "readable": vr_path.exists() and os.access(vr_path, os.R_OK),
            "analyzer_verdict": verifier.get("analyzer_verdict", "MISSING"),
            "verification_status": verifier.get("verification_status", "MISSING"),
        }

    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate test-rca-analyzer-input.json from the failed run artifacts.")
    ap.add_argument("--mission-dir", type=Path, required=True)
    ap.add_argument("--iteration", type=int, required=True)
    ap.add_argument("--analyzer", default=DEFAULT_ANALYZER, help="Analyzer output path relative to the mission dir.")
    ap.add_argument("--execution", default=DEFAULT_EXECUTION, help="Coder execution output path relative to the mission dir.")
    ap.add_argument("--plan", default=DEFAULT_PLAN, help="Test plan path relative to the mission dir.")
    ap.add_argument("--stdout", action="store_true", help="Print the manifest instead of writing it.")
    args = ap.parse_args()

    mission_dir = args.mission_dir.resolve()
    try:
        manifest = build(mission_dir, args.iteration, args.analyzer, args.execution, args.plan)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"generate error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(manifest, indent=2) + "\n"
    if args.stdout:
        print(text, end="")
        return 0
    out = mission_dir / "validation" / "test-rca-analyzer-input.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
