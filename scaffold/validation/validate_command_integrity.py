#!/usr/bin/env python3
"""
Command Integrity Auditor (PASSIVE per-command plan-alignment observer).

Purpose
-------
The third per-command gate in the Test Coder's Command Execution Sub-Loop. It answers:

        "Does this command faithfully implement the intended plan step?"

It is PASSIVE / OBSERVATIONAL: it produces a quality_score and alignment findings that are recorded
into command history and surfaced to later agents, but it NEVER stops execution — not even on a
CRITICAL_ALIGNMENT_DEVIATION. Security is the only component that stops unsafe commands.

It is NOT a second Test Analyzer: it judges whether the command ATTEMPTS the intended step, never
whether the feature worked. The Test Analyzer remains the verdict authority.

Two logical checkpoints (both static from this gate's perspective — it never executes the command):
  * PRE-EXECUTION : plan -> milestone -> command -> alignment score (no actual_response present).
  * POST-EXECUTION: expected_observation vs the captured response -> execution_observation only
                    (traceability, still not a verdict).

Passivity invariants enforced by the OUTPUT gate (a violation here means the artifact itself broke
the contract, NOT that execution should stop):
  * status is always "OBSERVED" (never a blocking token).
  * quality_score in [0,1] or null; alignment band consistent with the score.
  * milestone_recommendation is ADVISORY only — the schema permits it, and this gate confirms the
    Auditor did not claim authority to advance state (there is no "advance" field it may set).

Usage
-----
  python3 validate_command_integrity.py --input  validation/cmd-integrity-auditor-input.json \
      --iteration 1 --sequence 7 --milestone-state milestone_state.json
  python3 validate_command_integrity.py --output validation/cmd-integrity-auditor-output.json \
      --iteration 1 --sequence 7

Exit codes: 0 = valid, 1 = artifact contract violated, 2 = usage/IO error.
Note: a LOW/CRITICAL alignment score is a valid PASS here — the gate validates the artifact's
contract, not the command's quality. Integrity never blocks execution.
"""
from __future__ import annotations

import argparse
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
INPUT_SCHEMA = HERE / "cmd-integrity-auditor-input-schema.json"
OUTPUT_SCHEMA = HERE / "cmd-integrity-auditor-output-schema.json"


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _schema_errors(instance: dict, schema_path: Path) -> list[str]:
    schema = _load_json(schema_path)
    validator = Draft202012Validator(schema)
    out = []
    for err in sorted(validator.iter_errors(instance), key=lambda e: list(e.path)):
        loc = "/".join(str(p) for p in err.path) or "<root>"
        out.append(f"[schema] {loc}: {err.message}")
    return out


def _resolve(rel: str) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else (MISSION_DIR / rel).resolve()


def _band(score) -> str:
    if score is None:
        return "UNKNOWN"
    if score >= 0.80:
        return "HIGH"
    if score >= 0.60:
        return "MEDIUM"
    return "LOW"


def validate_input(path: Path, iteration: int | None, sequence: int | None, milestone_arg: str | None) -> tuple[str, list[str]]:
    data = _load_json(path)
    errors = _schema_errors(data, INPUT_SCHEMA)

    if iteration is not None and data.get("iteration") not in (None, iteration):
        errors.append(f"[input] iteration {data.get('iteration')} != --iteration {iteration}")
    if sequence is not None and data.get("sequence") not in (None, sequence):
        errors.append(f"[input] sequence {data.get('sequence')} != --sequence {sequence}")

    # referenced artifacts must exist on disk
    for key, label in (("test_plan", "test plan"), ("milestone_state", "milestone_state")):
        section = data.get(key) or {}
        p = section.get("path")
        if p:
            resolved = _resolve(p)
            if not resolved.exists():
                errors.append(f"[input] {label} does not exist on disk -> {p}")

    ms_path = milestone_arg or (data.get("milestone_state", {}) or {}).get("path")
    if ms_path and _resolve(ms_path).exists():
        try:
            ms = _load_json(_resolve(ms_path))
            target = (data.get("command", {}) or {}).get("target_milestone")
            milestones = ms.get("milestones") or []
            if target and milestones and target not in milestones:
                errors.append(f"[input] command.target_milestone '{target}' not present in milestone_state.milestones {milestones}")
        except (OSError, json.JSONDecodeError):
            pass  # existence already validated; parse issues are non-fatal for a passive gate input

    # INPUT_INVALID here does NOT block execution downstream; the sub-loop records a null score and
    # proceeds. The gate still reports INPUT_INVALID so the orchestrator can log it.
    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


def validate_output(path: Path, iteration: int | None, sequence: int | None) -> tuple[str, list[str]]:
    data = _load_json(path)
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    if iteration is not None and data.get("iteration") not in (None, iteration):
        errors.append(f"[semantic] output iteration {data.get('iteration')} != --iteration {iteration}")
    if sequence is not None and data.get("sequence") not in (None, sequence):
        errors.append(f"[semantic] output sequence {data.get('sequence')} != --sequence {sequence}")

    # Passivity invariant: status must be OBSERVED (never a blocking token).
    if data.get("status") != "OBSERVED":
        errors.append(f"[semantic] status={data.get('status')} but the Integrity Auditor is PASSIVE and must always be OBSERVED (never blocking)")

    # score/band consistency
    score = data.get("quality_score")
    alignment = data.get("alignment")
    if score is not None:
        if not (0.0 <= score <= 1.0):
            errors.append(f"[semantic] quality_score {score} outside [0,1]")
        else:
            expected = _band(score)
            # CRITICAL_ALIGNMENT_DEVIATION is allowed to accompany any low band; otherwise the band must match.
            if alignment not in (expected, "CRITICAL_ALIGNMENT_DEVIATION"):
                errors.append(f"[semantic] alignment '{alignment}' inconsistent with quality_score {score} (band {expected})")
    else:
        if alignment not in ("UNKNOWN", "CRITICAL_ALIGNMENT_DEVIATION"):
            errors.append(f"[semantic] quality_score is null but alignment '{alignment}' is not UNKNOWN")

    # POST-EXECUTION observation field, when present, must not be a pass/fail verdict token.
    obs = data.get("execution_observation")
    if obs is not None and obs not in ("EXPECTED_STATE_OBSERVED", "EXPECTED_STATE_NOT_OBSERVED", "NOT_EVALUATED"):
        errors.append(f"[semantic] execution_observation '{obs}' is not a permitted traceability value")

    if errors:
        return "REJECT", errors
    return "PASS", []


def _report(title: str, status: str, errors: list[str]) -> None:
    print(f"=== {title}: {status} ===")
    if errors:
        for e in errors:
            print(f"  - {e}")
    else:
        print("  (no violations)")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate the Command Integrity Auditor input and/or output (PASSIVE observability gate).")
    ap.add_argument("--input", type=Path, help="Path to cmd-integrity-auditor-input.json")
    ap.add_argument("--output", type=Path, help="Path to cmd-integrity-auditor-output.json")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--sequence", type=int, help="1-based command sequence within the sub-loop.")
    ap.add_argument("--milestone-state", dest="milestone_state", type=str, help="Path to milestone_state.json for the target-milestone check.")
    args = ap.parse_args()

    if not args.input and not args.output:
        ap.error("provide --input and/or --output")

    ok = True
    try:
        if args.input:
            status, errs = validate_input(args.input, args.iteration, args.sequence, args.milestone_state)
            _report("COMMAND INTEGRITY INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(args.output, args.iteration, args.sequence)
            _report("COMMAND INTEGRITY OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
