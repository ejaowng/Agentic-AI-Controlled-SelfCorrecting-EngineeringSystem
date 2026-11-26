#!/usr/bin/env python3
"""
Deviation Impact Analyzer (Deterministic Gate, §C6).

Purpose
-------
Runs on an APPROVED deviation proposal — AFTER the §C4 Deviation Validator returns APPROVE and BEFORE
the mutated active_plan.json revision is executed — and records, per dimension, whether the approved
deviation leaves that dimension UNCHANGED or MODIFIED. It makes the blast radius of a plan mutation
auditable without introducing an LLM "quality score": the record is a bounded, explainable set of
structured booleans/enums, exactly like the deterministic quality fields the workflow already prefers.

    §C4 Deviation Validator (APPROVE)  ->  §C6 Impact Analyzer (this gate)  ->  orchestrator commits
    the revision  ->  §C5 Plan Integrity  ->  command still passes §C2 Security  ->  execute.

Seven dimensions (mirroring what §C4 / §C5 protect):
    IMMUTABLE (must be UNCHANGED for an approved deviation):
      - objective
      - evidence_requirements
      - pass_fail_criteria
    LEGITIMATELY MUTABLE by a LOCAL/STEP deviation:
      - preconditions
      - dependencies
      - parameters (with a fully-itemized changed_parameters blast radius)
      - mos

HARD INVARIANT: an approved deviation that reports any IMMUTABLE dimension as MODIFIED is a
contradiction with the §C4 APPROVE (that proposal should have been rejected and routed to the Planner),
so the gate returns REJECT. This is a deterministic consistency check, NOT a re-decision of §C4.

This is NOT an LLM agent: no prompt, no constraints/context, no generative reasoning. It does not decide
whether the command is safe (§C2 still runs at execution time) and it does not decide whether the
feature works (the Analyzer owns that).

  INPUT gate (validate the approved proposal is well-formed & impact-analyzable):
    - proposal is schema-shaped (deviation-proposal-schema.json)
    - iteration/sequence present and consistent with any CLI args
    - scope is LOCAL or STEP (MILESTONE/GLOBAL never reach §C6 — they are rejected at §C4)
    -> INPUT_VALID or INPUT_INVALID(reason). On INPUT_INVALID the gate REJECTs deterministically.

  OUTPUT gate (validate the impact RESULT is well-formed and grounded):
    - result is schema-shaped (plan-impact-schema.json)
    - status == PASS iff no IMMUTABLE dimension is MODIFIED; any immutable MODIFIED forces REJECT
    - parameters.state==MODIFIED iff changed_parameters is non-empty (and vice-versa)
    - when --proposal is supplied, the reported (mo, parameter, from, to) is recomputed from the
      proposal's original_action/proposed_action and compared (a silently under-reported blast
      radius is a violation)
    -> PASS or a list of violations.

Usage
-----
  python3 validate_deviation_impact.py --input validation/deviation-proposal.json \
      --iteration 1 --sequence 7
  python3 validate_deviation_impact.py --output validation/plan-impact-result.json \
      --iteration 1 --sequence 7 --proposal validation/deviation-proposal.json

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
IMPACT_SCHEMA = HERE / "plan-impact-schema.json"

APPROVABLE_SCOPES = {"LOCAL", "STEP"}
IMMUTABLE_DIMENSIONS = ("objective", "evidence_requirements", "pass_fail_criteria")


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


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path, iteration: int | None, sequence: int | None) -> tuple[str, list[str]]:
    data = _load_json(input_path)
    errors = _schema_errors(data, PROPOSAL_SCHEMA)

    if iteration is not None and data.get("iteration") not in (None, iteration):
        errors.append(f"[input] proposal iteration {data.get('iteration')} != --iteration {iteration}")
    if sequence is not None and data.get("sequence") not in (None, sequence):
        errors.append(f"[input] proposal sequence {data.get('sequence')} != --sequence {sequence}")

    scope = data.get("scope")
    if scope is not None and scope not in APPROVABLE_SCOPES:
        errors.append(
            f"[input] scope '{scope}' is MILESTONE/GLOBAL — such proposals are rejected at §C4 and never "
            f"reach the Impact Analyzer (§C6 only sees LOCAL/STEP approved deviations)"
        )

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def validate_output(output_path: Path, iteration: int | None, sequence: int | None,
                    proposal_arg: str | None) -> tuple[str, list[str]]:
    data = _load_json(output_path)
    errors = _schema_errors(data, IMPACT_SCHEMA)

    status = data.get("status")
    impact = data.get("impact", {}) or {}

    if iteration is not None and data.get("iteration") not in (None, iteration):
        errors.append(f"[semantic] output iteration {data.get('iteration')} != --iteration {iteration}")
    if sequence is not None and data.get("sequence") not in (None, sequence):
        errors.append(f"[semantic] output sequence {data.get('sequence')} != --sequence {sequence}")

    # --- HARD INVARIANT: no IMMUTABLE dimension may be MODIFIED for an approved deviation ---
    immutable_modified = []
    for dim in IMMUTABLE_DIMENSIONS:
        d = impact.get(dim, {}) or {}
        if d.get("state") == "MODIFIED":
            immutable_modified.append(dim)
    expected_status = "REJECT" if immutable_modified else "PASS"
    if status != expected_status:
        if immutable_modified:
            errors.append(
                f"[semantic] status={status} but immutable dimension(s) {immutable_modified} are MODIFIED "
                f"— an approved deviation MUST NOT modify objective/evidence_requirements/pass_fail_criteria "
                f"(contradiction with §C4; route to the Planner) => status must be REJECT"
            )
        else:
            errors.append(f"[semantic] status={status} but no immutable dimension is MODIFIED => status must be PASS")

    # --- parameters.state <-> changed_parameters consistency ---
    params = impact.get("parameters", {}) or {}
    changed = params.get("changed_parameters")
    if isinstance(changed, list):
        expect = "MODIFIED" if len(changed) > 0 else "UNCHANGED"
        if params.get("state") != expect:
            errors.append(
                f"[semantic] parameters.state={params.get('state')} but changed_parameters has "
                f"{len(changed)} entries implies {expect}"
            )

    # --- cross-check the reported blast radius against the proposal ---
    proposal, p_err = _load_optional(proposal_arg, "deviation proposal")
    if proposal_arg and p_err:
        errors.append(f"[semantic] {p_err}")
    if proposal is not None:
        # deviation_id consistency
        if proposal.get("deviation_id") and data.get("deviation_id") != proposal.get("deviation_id"):
            errors.append(
                f"[semantic] impact.deviation_id={data.get('deviation_id')} != "
                f"proposal.deviation_id={proposal.get('deviation_id')}"
            )
        # scope consistency
        if proposal.get("scope") and data.get("scope") != proposal.get("scope"):
            errors.append(f"[semantic] impact.scope={data.get('scope')} != proposal.scope={proposal.get('scope')}")

        oa = proposal.get("original_action", {}) or {}
        pa = proposal.get("proposed_action", {}) or {}
        exp_mo = pa.get("mo") or oa.get("mo")
        exp_param = pa.get("parameter") or oa.get("parameter")
        exp_from = oa.get("value")
        exp_to = pa.get("value")

        param_changed = (
            exp_mo is not None
            and (oa.get("mo") != pa.get("mo")
                 or oa.get("parameter") != pa.get("parameter")
                 or oa.get("value") != pa.get("value"))
        )

        if param_changed:
            # the impact record must report parameters MODIFIED and include the (mo, parameter, from, to)
            if params.get("state") != "MODIFIED":
                errors.append(
                    "[semantic] proposal changes a parameter value but impact.parameters.state != MODIFIED "
                    "(blast radius under-reported)"
                )
            match = any(
                cp.get("mo") == exp_mo and cp.get("parameter") == exp_param
                and cp.get("from") == exp_from and cp.get("to") == exp_to
                for cp in (changed or []) if isinstance(cp, dict)
            )
            if not match:
                errors.append(
                    f"[semantic] impact.parameters.changed_parameters does not include the proposal's change "
                    f"({exp_mo} {exp_param}: {exp_from!r} -> {exp_to!r})"
                )
            # the touched MO must appear in impact.mos
            mos = impact.get("mos")
            if isinstance(mos, list) and exp_mo not in mos:
                errors.append(f"[semantic] proposal touches MO '{exp_mo}' but it is absent from impact.mos {mos}")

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
    ap = argparse.ArgumentParser(description="Validate the deterministic Deviation Impact Analyzer input and/or output.")
    ap.add_argument("--input", type=Path, help="Path to an APPROVED deviation-proposal.json.")
    ap.add_argument("--output", type=Path, help="Path to a plan-impact-result.json.")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--sequence", type=int, help="Command sub-loop sequence index.")
    ap.add_argument("--proposal", type=str, help="Path to the deviation-proposal.json (for the output cross-check).")
    args = ap.parse_args()

    if not args.input and not args.output:
        ap.error("provide --input and/or --output")

    ok = True
    try:
        if args.input:
            status, errs = validate_input(args.input, args.iteration, args.sequence)
            _report("INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(args.output, args.iteration, args.sequence, args.proposal)
            _report("OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
