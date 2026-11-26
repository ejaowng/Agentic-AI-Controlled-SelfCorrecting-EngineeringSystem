#!/usr/bin/env python3
"""
Plan Integrity Validator (Deterministic Gate, §C5).

Purpose
-------
Runs immediately after an APPROVED deviation is committed to a NEW active_plan.json revision. It is a
DETERMINISTIC, BLOCKING gate that confirms the mutated active plan is still the SAME experiment as the
immutable original_test_plan.json:

    original objective, required steps, required evidence, pass/fail criteria and dependencies
    preserved, and no forbidden parameter or security constraint removed.

This is the "LLM proposes mutation -> deterministic validation -> orchestrator commits" guarantee, not
"LLM changes state". On PASS the approved deviation proceeds to execute through Schema -> Security ->
Integrity -> Executor. On REJECT the orchestrator discards the just-committed revision (reverting to the
prior active_plan.json) and routes to RCA/Planner.

This is NOT an LLM agent: no prompt, no constraints/context, no generative reasoning.

  INPUT gate (validates the committed active_plan.json is well-formed):
    - active_plan.json is schema-shaped (active-plan-schema.json)
    - revision >= 1 with a consistent parent_revision (null iff revision==1)
    - the immutable original_test_plan.json exists and is readable
    -> INPUT_VALID or INPUT_INVALID(reason). On INPUT_INVALID the gate REJECTs (discard revision).

  OUTPUT gate (validates the integrity RESULT is well-formed and grounded):
    - result is schema-shaped (plan-revision-schema.json)
    - status == PASS iff every check has status==PASS (empty violations); any FAIL forces REJECT
    - when --original is supplied, the objective/step-set preservation is recomputed from the
      immutable baseline and compared (a silently changed objective forces a violation).
    -> PASS or a list of violations.

Usage
-----
  python3 validate_plan_integrity.py --input active_plan.json \
      --iteration 1 --original original_test_plan.json
  python3 validate_plan_integrity.py --output validation/plan-integrity-result.json \
      --iteration 1 --original original_test_plan.json --active active_plan.json

Exit codes: 0 = all requested validations passed, 1 = at least one failed, 2 = usage/IO error.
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
ACTIVE_PLAN_SCHEMA = HERE / "active-plan-schema.json"
RESULT_SCHEMA = HERE / "plan-revision-schema.json"

CHECK_KEYS = [
    "objective_preserved",
    "required_steps_present",
    "required_evidence_present",
    "pass_fail_criteria_unchanged",
    "dependencies_valid",
    "no_forbidden_change",
]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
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


def _load_optional(rel_or_path: str | None, label: str) -> tuple[dict | None, str | None]:
    if not rel_or_path:
        return None, None
    resolved = _resolve(rel_or_path)
    if not resolved.exists():
        return None, f"{label} does not exist on disk -> {rel_or_path}"
    try:
        return _load_json(resolved), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"{label} not readable/parseable -> {rel_or_path}: {exc}"


def _plan_body(obj: dict | None) -> dict:
    """Return the embedded planner plan body from either an active_plan wrapper or a raw plan."""
    if not isinstance(obj, dict):
        return {}
    return obj.get("plan", obj)


def _objective(plan_body: dict) -> str:
    for key in ("test_objective", "objective", "goal"):
        v = plan_body.get(key)
        if isinstance(v, str):
            return v.strip()
    return ""


def _step_ids(plan_body: dict) -> set[str]:
    return {s.get("step_id") for s in (plan_body.get("test_steps") or []) if isinstance(s, dict) and s.get("step_id")}


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path, iteration: int | None, original_arg: str | None) -> tuple[str, list[str]]:
    data = _load_json(input_path)
    errors = _schema_errors(data, ACTIVE_PLAN_SCHEMA)

    revision = data.get("revision")
    parent = data.get("parent_revision")
    if revision == 1 and parent is not None:
        errors.append("[input] revision 1 must have parent_revision=null")
    if isinstance(revision, int) and revision > 1 and parent is None:
        errors.append(f"[input] revision {revision} > 1 requires a non-null parent_revision")

    original, o_err = _load_optional(original_arg, "immutable original plan")
    if original_arg and o_err:
        errors.append(f"[input] {o_err}")

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def validate_output(output_path: Path, iteration: int | None,
                    original_arg: str | None, active_arg: str | None) -> tuple[str, list[str]]:
    data = _load_json(output_path)
    errors = _schema_errors(data, RESULT_SCHEMA)

    status = data.get("status")
    checks = data.get("checks", {}) or {}

    if iteration is not None and data.get("iteration") not in (None, iteration):
        errors.append(f"[semantic] output iteration {data.get('iteration')} != --iteration {iteration}")

    # per-check internal consistency (status <-> violations)
    for key in CHECK_KEYS:
        c = checks.get(key, {}) or {}
        viol = c.get("violations")
        if isinstance(viol, list):
            expect = "PASS" if len(viol) == 0 else "FAIL"
            if c.get("status") != expect:
                errors.append(f"[semantic] checks.{key}.status={c.get('status')} but {len(viol)} violations implies {expect}")

    # overall: PASS iff every check PASS
    all_pass = all((checks.get(k, {}) or {}).get("status") == "PASS" for k in CHECK_KEYS)
    expected = "PASS" if all_pass else "REJECT"
    if status != expected:
        errors.append(f"[semantic] status={status} but the checks imply {expected} (PASS iff every check PASS)")

    # cross-check objective + step-set preservation against the immutable baseline
    original, o_err = _load_optional(original_arg, "immutable original plan")
    active, a_err = _load_optional(active_arg, "active plan")
    if original_arg and o_err:
        errors.append(f"[semantic] {o_err}")
    if active_arg and a_err:
        errors.append(f"[semantic] {a_err}")
    if original is not None and active is not None:
        ob = _plan_body(original)
        ab = _plan_body(active)
        orig_obj = _objective(ob)
        act_obj = _objective(ab)
        if orig_obj and act_obj and orig_obj != act_obj:
            if (checks.get("objective_preserved", {}) or {}).get("status") == "PASS":
                errors.append(
                    "[semantic] objective_preserved.status=PASS but the active plan's objective differs "
                    "from the immutable original — an objective change must FAIL and route to the Planner"
                )
        orig_steps = _step_ids(ob)
        act_steps = _step_ids(ab)
        dropped = orig_steps - act_steps
        if dropped and (checks.get("required_steps_present", {}) or {}).get("status") == "PASS":
            errors.append(
                f"[semantic] required_steps_present.status=PASS but the active plan dropped original steps: {sorted(dropped)}"
            )

    if errors:
        return "REJECT", errors
    return "PASS", []


# --------------------------------------------------------------------------- #
def _report(title: str, status: str, errors: list[str]) -> None:
    print(f"=== {title}: {status} ===")
    if errors:
        for e in errors:
            print(f"  - {e}")
    else:
        print("  (no violations)")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate the deterministic Plan Integrity gate input and/or output.")
    ap.add_argument("--input", type=Path, help="Path to active_plan.json (the committed revision).")
    ap.add_argument("--output", type=Path, help="Path to the plan-integrity-result.json.")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--original", type=str, help="Path to immutable original_test_plan.json.")
    ap.add_argument("--active", type=str, help="Path to active_plan.json (for the output cross-check).")
    args = ap.parse_args()

    if not args.input and not args.output:
        ap.error("provide --input and/or --output")

    ok = True
    try:
        if args.input:
            status, errs = validate_input(args.input, args.iteration, args.original)
            _report("INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(args.output, args.iteration, args.original, args.active)
            _report("OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
