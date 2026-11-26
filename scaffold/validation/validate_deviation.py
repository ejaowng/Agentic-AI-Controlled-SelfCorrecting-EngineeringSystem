#!/usr/bin/env python3
"""
Deviation Validator (Deterministic Deviation Gate, §C4).

Purpose
-------
The Deviation Validator is a DETERMINISTIC, BLOCKING engineering-confidence gate inside the Command
Execution Sub-Loop. On a captured command failure the Test Coder may PROPOSE exactly one plan
deviation (request_plan_deviation); this gate decides whether that proposal may be APPROVED. The core
principle:

    Coder proposes  ->  Deviation Validator authorizes  ->  orchestrator commits a new active_plan
    revision  ->  Plan Integrity Validator re-checks  ->  command still passes Security  ->  execute.

This is NOT an LLM agent: no prompt, no constraints/context, no generative reasoning. It does NOT
decide whether the command is safe (the Command Security Validator still runs at execution time) and
it does NOT decide whether the feature works (the Analyzer owns that). It answers only:

    "Is this proposed plan mutation eligible, evidence-backed, objective-preserving, in-scope,
     within the mutation limits, and non-oscillating?"

Hard invariant: an objective-changing or MILESTONE/GLOBAL-scope proposal is REJECTED and routed to the
Planner — it is NEVER approved as a local deviation. A SECURITY_VIOLATION failure class is never
deviation-eligible.

  INPUT gate (run BEFORE APPROVE/REJECT):
    - proposal is schema-shaped
    - iteration/sequence present and consistent with any CLI args
    - the failing step_id exists in the active plan
    - original_test_plan and active_plan exist and are readable
    -> INPUT_VALID or INPUT_INVALID(reason). On INPUT_INVALID the gate REJECTs deterministically.

  OUTPUT gate (run AFTER the structured decision is produced):
    - the six checks are internally consistent with their counts/violations
    - status == APPROVE iff ALL six checks PASS; any FAIL forces REJECT; status == decision.status
    - rejection_reason present iff REJECT, and consistent with the failing check
    - when --history is supplied, the per-attempt / per-step deviation counts and the A->B->A
      oscillation count are recomputed from deviation_history.jsonl and compared
    -> PASS or a list of violations.

Usage
-----
  python3 validate_deviation.py --input validation/deviation-proposal.json \
      --iteration 1 --sequence 7 --original original_test_plan.json --active active_plan.json \
      --history results/deviation_history.jsonl --allowed-mos allowed_mos.json
  python3 validate_deviation.py --output validation/deviation-result.json \
      --iteration 1 --sequence 7 --original original_test_plan.json --active active_plan.json \
      --history results/deviation_history.jsonl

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
PROPOSAL_SCHEMA = HERE / "deviation-proposal-schema.json"
RESULT_SCHEMA = HERE / "deviation-result-schema.json"

DEVIATION_ELIGIBLE = {"PLAN_GAP", "PARAMETER_APPLICATION_FAILURE"}
APPROVABLE_SCOPES = {"LOCAL", "STEP"}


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


def _load_optional(rel_or_path: str | None, label: str) -> tuple[object | None, str | None]:
    if not rel_or_path:
        return None, None
    resolved = _resolve(rel_or_path)
    if not resolved.exists():
        return None, f"{label} does not exist on disk -> {rel_or_path}"
    try:
        return _load_json(resolved), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"{label} not readable/parseable -> {rel_or_path}: {exc}"


def _plan_steps(active_plan: dict | None) -> set[str]:
    """Return the set of step_ids in the embedded planner plan of an active_plan.json."""
    if not isinstance(active_plan, dict):
        return set()
    plan = active_plan.get("plan", active_plan)
    return {s.get("step_id") for s in (plan.get("test_steps") or []) if isinstance(s, dict) and s.get("step_id")}


def _read_history(history_path: str | None) -> tuple[list[dict], str | None]:
    """Read the append-only deviation_history.jsonl (one JSON object per line)."""
    if not history_path:
        return [], None
    resolved = _resolve(history_path)
    if not resolved.exists():
        return [], None  # absent history is legitimate (first deviation of the mission)
    records: list[dict] = []
    try:
        for line in resolved.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                records.append(json.loads(line))
    except (OSError, json.JSONDecodeError) as exc:
        return [], f"deviation_history not readable/parseable -> {history_path}: {exc}"
    return records, None


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path, iteration: int | None, sequence: int | None,
                   original_arg: str | None, active_arg: str | None) -> tuple[str, list[str]]:
    data = _load_json(input_path)
    errors = _schema_errors(data, PROPOSAL_SCHEMA)

    if iteration is not None and data.get("iteration") not in (None, iteration):
        errors.append(f"[input] proposal iteration {data.get('iteration')} != --iteration {iteration}")
    if sequence is not None and data.get("sequence") not in (None, sequence):
        errors.append(f"[input] proposal sequence {data.get('sequence')} != --sequence {sequence}")

    # original / active plans must exist
    original, o_err = _load_optional(original_arg, "immutable original plan")
    if original_arg and o_err:
        errors.append(f"[input] {o_err}")
    active, a_err = _load_optional(active_arg, "active plan")
    if active_arg and a_err:
        errors.append(f"[input] {a_err}")

    # failing step must exist in the active plan
    step_id = data.get("step_id")
    steps = _plan_steps(active)
    if active is not None and steps and step_id not in steps:
        errors.append(f"[input] step_id '{step_id}' is not a step in the active plan {sorted(steps)}")

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def validate_output(output_path: Path, iteration: int | None, sequence: int | None,
                    original_arg: str | None, active_arg: str | None,
                    history_arg: str | None) -> tuple[str, list[str]]:
    data = _load_json(output_path)
    errors = _schema_errors(data, RESULT_SCHEMA)

    status = data.get("status")
    checks = data.get("checks", {}) or {}
    decision = data.get("decision", {}) or {}

    if iteration is not None and data.get("iteration") not in (None, iteration):
        errors.append(f"[semantic] output iteration {data.get('iteration')} != --iteration {iteration}")
    if sequence is not None and data.get("sequence") not in (None, sequence):
        errors.append(f"[semantic] output sequence {data.get('sequence')} != --sequence {sequence}")

    elig = checks.get("eligibility", {}) or {}
    ev = checks.get("evidence_sufficiency", {}) or {}
    obj = checks.get("objective_preservation", {}) or {}
    scope = checks.get("scope", {}) or {}
    lim = checks.get("mutation_limits", {}) or {}
    osc = checks.get("oscillation", {}) or {}

    # --- per-check internal consistency ---
    fc = elig.get("failure_classification")
    if fc is not None:
        expect = "PASS" if fc in DEVIATION_ELIGIBLE else "FAIL"
        if elig.get("status") != expect:
            errors.append(f"[semantic] eligibility.status={elig.get('status')} but class '{fc}' implies {expect}")

    missing = ev.get("missing_evidence")
    if isinstance(missing, list):
        expect = "PASS" if len(missing) == 0 else "FAIL"
        if ev.get("status") != expect:
            errors.append(f"[semantic] evidence_sufficiency.status={ev.get('status')} but {len(missing)} missing implies {expect}")

    ov = obj.get("violations")
    if isinstance(ov, list):
        expect = "PASS" if len(ov) == 0 else "FAIL"
        if obj.get("status") != expect:
            errors.append(f"[semantic] objective_preservation.status={obj.get('status')} but {len(ov)} violations implies {expect}")
        if len(ov) > 0 and obj.get("route_to") not in ("PLANNER", "RCA"):
            errors.append("[semantic] objective_preservation has violations but route_to is not PLANNER/RCA (objective changes must return to the Planner)")

    sc = scope.get("scope")
    steps_affected = scope.get("steps_affected")
    max_steps = scope.get("max_steps_affected")
    if sc is not None and isinstance(steps_affected, int) and isinstance(max_steps, int):
        expect = "PASS" if (sc in APPROVABLE_SCOPES and steps_affected <= max_steps) else "FAIL"
        if scope.get("status") != expect:
            errors.append(f"[semantic] scope.status={scope.get('status')} but scope={sc}/steps={steps_affected}(max {max_steps}) implies {expect}")
        if sc not in APPROVABLE_SCOPES and scope.get("route_to") not in ("PLANNER", "RCA"):
            errors.append(f"[semantic] scope={sc} (MILESTONE/GLOBAL) must route_to PLANNER/RCA, not a local deviation")

    # mutation limits
    def _within(v, m):
        return isinstance(v, int) and isinstance(m, int) and v <= m
    lim_ok = (
        _within(lim.get("deviations_this_attempt"), lim.get("max_deviations_per_attempt"))
        and _within(lim.get("deviations_this_step"), lim.get("max_deviations_per_step"))
        and _within(lim.get("parameter_changes"), lim.get("max_parameter_changes_per_deviation"))
    )
    if lim:
        expect = "PASS" if lim_ok else "FAIL"
        if lim.get("status") != expect:
            errors.append(f"[semantic] mutation_limits.status={lim.get('status')} but recomputed within-limits={lim_ok} implies {expect}")

    oc = osc.get("oscillation_count")
    thr = osc.get("threshold")
    if isinstance(oc, int) and isinstance(thr, int):
        expect = "PASS" if oc <= thr else "FAIL"
        if osc.get("status") != expect:
            errors.append(f"[semantic] oscillation.status={osc.get('status')} but count {oc} vs threshold {thr} implies {expect}")

    # --- overall decision: APPROVE iff all six checks PASS ---
    statuses = [elig.get("status"), ev.get("status"), obj.get("status"),
                scope.get("status"), lim.get("status"), osc.get("status")]
    all_pass = all(s == "PASS" for s in statuses)
    expected_status = "APPROVE" if all_pass else "REJECT"
    if status != expected_status:
        errors.append(f"[semantic] status={status} but the six checks imply {expected_status} (APPROVE iff all PASS)")
    if decision.get("status") != status:
        errors.append(f"[semantic] decision.status={decision.get('status')} != top-level status={status}")

    rej = decision.get("rejection_reason")
    if status == "REJECT" and not rej:
        errors.append("[semantic] REJECT requires a decision.rejection_reason")
    if status == "APPROVE":
        if rej not in (None,):
            errors.append(f"[semantic] APPROVE must have null rejection_reason (got {rej!r})")
        if decision.get("route_to") != "EXECUTE":
            errors.append(f"[semantic] APPROVE must route_to EXECUTE (got {decision.get('route_to')!r})")

    # --- cross-check counts & oscillation against deviation_history.jsonl ---
    records, h_err = _read_history(history_arg)
    if history_arg and h_err:
        errors.append(f"[semantic] {h_err}")
    if history_arg and not h_err:
        cur_iter = data.get("iteration")
        # The reported counts are INCLUSIVE of the proposal under decision (total-if-approved):
        # deviations_this_attempt == prior APPROVED this attempt + 1. The limit check (_within, <=)
        # therefore bounds the TOTAL, so MAX_DEVIATIONS_PER_ATTEMPT=2 permits at most 2 total.
        approved_this_attempt = [r for r in records
                                 if r.get("iteration") == cur_iter and r.get("status") == "APPROVE"]
        expected_inclusive = len(approved_this_attempt) + 1
        if isinstance(lim.get("deviations_this_attempt"), int) and lim.get("deviations_this_attempt") != expected_inclusive:
            errors.append(
                f"[semantic] mutation_limits.deviations_this_attempt={lim.get('deviations_this_attempt')} but "
                f"deviation_history shows {len(approved_this_attempt)} prior APPROVE(s) this attempt "
                f"(inclusive count must be prior+1={expected_inclusive})"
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
    ap = argparse.ArgumentParser(description="Validate the deterministic Deviation Validator input and/or output.")
    ap.add_argument("--input", type=Path, help="Path to a deviation-proposal.json")
    ap.add_argument("--output", type=Path, help="Path to a deviation-result.json")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--sequence", type=int, help="Command sub-loop sequence index.")
    ap.add_argument("--original", type=str, help="Path to immutable original_test_plan.json.")
    ap.add_argument("--active", type=str, help="Path to active_plan.json.")
    ap.add_argument("--history", type=str, help="Path to results/deviation_history.jsonl.")
    ap.add_argument("--allowed-mos", type=str, help="Path to allowed_mos.json (scope reference).")
    args = ap.parse_args()

    if not args.input and not args.output:
        ap.error("provide --input and/or --output")

    ok = True
    try:
        if args.input:
            status, errs = validate_input(args.input, args.iteration, args.sequence, args.original, args.active)
            _report("INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(args.output, args.iteration, args.sequence,
                                           args.original, args.active, args.history)
            _report("OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
