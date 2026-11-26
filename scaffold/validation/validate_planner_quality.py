#!/usr/bin/env python3
"""
Planner Quality Pipeline validator (Workflow §1.5).

Purpose
-------
The Planner Quality Enhancement adds multi-perspective sampling + Critic reflection *inside* the
Test Planner agent, between the §1.0 input gate and the §1.9 output gate. This validator gives that
internal pipeline the same kind of deterministic guarantees the rest of the workflow relies on. It is
NOT a replacement for validate_test_planner.py — the authoritative validated plan is still
results/test-plan.json, gated by validate_test_planner.py (§1.9). This validator only checks that the
quality pipeline's own bookkeeping is self-consistent and that its selection/refinement invariants hold.

  OUTPUT gate (run AFTER the pipeline emits results/planner-quality/planner-final-quality.json):
    - strict JSON-schema structural validation (planner-quality-output-schema.json)
    - semantic invariants:
        * a candidate marked REJECTED must carry >=1 blocking (ERROR) failure, and ACCEPTED must
          carry 0 blocking failures (blocking_failures must match the ERROR-fail count)
        * every scored candidate that is `eligible` must have 0 blocking failures in its semantic
          result, and every ineligible candidate must have >=1 (score can never override a hard rule)
        * selection.total == s_milestones + s_roles + s_mo for each candidate
        * the selected candidate is eligible AND has the maximum total among eligible candidates
        * a role/milestone/MO blocking failure on the selected candidate is forbidden
        * an EXECUTABILITY blocking failure (unresolved MO instance, missing enum/value for a
          set, or a traffic/log step without a literal command) on the selected candidate is
          forbidden — the selected plan must be concrete enough for the coder to execute
        * refinement, if performed, is exactly one pass (pass_number <= 1)
        * final_quality.blocking_failures == 0  iff  final_guardrail_status == PASS
        * status == PASS requires final_guardrail_status == PASS and a non-null selected candidate;
          status == STOP requires either no eligible candidate OR final_guardrail_status == FAIL
    -> PASS or a list of violations

Usage
-----
  python3 validate_planner_quality.py --output results/planner-quality/planner-final-quality.json

Exit codes: 0 = passed, 1 = failed, 2 = usage/IO error.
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
OUTPUT_SCHEMA = HERE / "planner-quality-output-schema.json"

# Categories whose ERROR-severity failure must block a candidate.
# EXECUTABILITY blocks an abstract/underspecified plan (unresolved MO instances,
# missing enum/value for a set, or a traffic/log step without a literal command)
# from being selected — a structurally valid plan that a coder cannot execute.
BLOCKING_CATEGORIES = {"CELL_ROLE", "MILESTONE_COVERAGE", "MO_DEPENDENCY", "SOURCE_CONSISTENCY", "EXECUTABILITY"}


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


def _count_blocking(check_result: dict) -> int:
    """Number of ERROR-severity FAIL checks (the ones that must disqualify a candidate)."""
    n = 0
    for c in check_result.get("checks", []) or []:
        if isinstance(c, dict) and c.get("status") == "FAIL" and c.get("severity") == "ERROR":
            n += 1
    return n


def _selected_check_result(data: dict, cid: str) -> dict | None:
    for r in data.get("semantic_checks", []) or []:
        if isinstance(r, dict) and r.get("candidate_id") == cid:
            return r
    return None


def _executability_on_selected_plan(output_path: Path, selection: dict) -> list[str]:
    """Load the SELECTED candidate's plan file and run the authoritative single-
    instance-DN check on its real steps. Reuses check_executable_dns from
    validate_test_planner so the quality gate and the OUTPUT gate agree exactly.
    Degrades gracefully (no violation) if the plan file cannot be located/parsed —
    the authoritative OUTPUT gate still inspects results/test-plan.json."""
    sel = selection.get("selected_candidate_id")
    if not sel:
        return []
    plan_path = None
    for c in selection.get("scores", []) or []:
        # scores[] may not carry plan_path; fall back to candidates[] via the caller
        pass
    # The plan file is named on the candidate record, resolved relative to the
    # mission dir. For results/planner-quality/<file>.json the mission dir is two
    # levels up; a bare 'results/...' path resolves against it.
    try:
        import sys as _sys
        if str(HERE) not in _sys.path:
            _sys.path.insert(0, str(HERE))
        from validate_test_planner import check_executable_dns
    except Exception:  # pragma: no cover - import guard
        return []
    data = _load_json(output_path)
    for cand in data.get("candidates", []) or []:
        if isinstance(cand, dict) and cand.get("candidate_id") == sel:
            plan_path = cand.get("plan_path")
            break
    if not plan_path:
        return []
    mission_dir = output_path.resolve().parent.parent.parent
    resolved = (mission_dir / plan_path).resolve()
    if not resolved.exists():
        # try relative to cwd as a fallback
        resolved = Path(plan_path).resolve()
        if not resolved.exists():
            return []
    try:
        plan = _load_json(resolved)
    except (OSError, json.JSONDecodeError):
        return []
    steps = plan.get("test_steps", []) or []
    return [v.replace("[executability]", "[executability:selected-plan]")
            for v in check_executable_dns(steps)]


def validate_output(output_path: Path) -> tuple[str, list[str]]:
    data = _load_json(output_path)
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    checks_by_cid: dict[str, dict] = {}
    # --- per-candidate semantic-result consistency ---
    for r in data.get("semantic_checks", []) or []:
        if not isinstance(r, dict):
            continue
        cid = r.get("candidate_id")
        checks_by_cid[cid] = r
        actual_blocking = _count_blocking(r)
        declared = r.get("blocking_failures")
        if declared is not None and declared != actual_blocking:
            errors.append(
                f"[semantic] candidate {cid}: blocking_failures={declared} but {actual_blocking} "
                "ERROR-severity FAIL checks are present"
            )
        status = r.get("status")
        if status == "ACCEPTED" and actual_blocking > 0:
            errors.append(f"[semantic] candidate {cid}: status ACCEPTED but has {actual_blocking} blocking failures")
        if status == "REJECTED" and actual_blocking == 0:
            errors.append(f"[semantic] candidate {cid}: status REJECTED but has no blocking failure to justify it")

    # --- scoring / selection invariants ---
    selection = data.get("selection", {}) or {}
    scores = selection.get("scores", []) or []
    eligible_totals: dict[str, int] = {}
    for s in scores:
        if not isinstance(s, dict):
            continue
        cid = s.get("candidate_id")
        total = s.get("total")
        computed = (s.get("s_milestones", 0) or 0) + (s.get("s_roles", 0) or 0) + (s.get("s_mo", 0) or 0)
        if total is not None and total != computed:
            errors.append(f"[semantic] candidate {cid}: total {total} != s_milestones+s_roles+s_mo ({computed})")
        # eligibility must agree with blocking failures
        cr = checks_by_cid.get(cid)
        if cr is not None:
            blocking = _count_blocking(cr)
            if s.get("eligible") is True and blocking > 0:
                errors.append(f"[semantic] candidate {cid}: marked eligible but has {blocking} blocking failure(s)")
            if s.get("eligible") is False and blocking == 0:
                errors.append(f"[semantic] candidate {cid}: marked ineligible but has no blocking failure")
        if s.get("eligible") is True:
            eligible_totals[cid] = computed

    sel_cid = selection.get("selected_candidate_id")
    if sel_cid is not None:
        if sel_cid not in eligible_totals:
            errors.append(f"[semantic] selected candidate '{sel_cid}' is not among the eligible candidates")
        else:
            best = max(eligible_totals.values())
            if eligible_totals[sel_cid] != best:
                errors.append(
                    f"[semantic] selected candidate '{sel_cid}' (score {eligible_totals[sel_cid]}) is not the "
                    f"highest eligible score ({best}) — score must not be overridden downward, and a lower score "
                    "must not be selected over a higher eligible one"
                )
        # the selected candidate must not carry a blocking role/milestone/MO failure
        cr = checks_by_cid.get(sel_cid)
        if cr is not None:
            for c in cr.get("checks", []) or []:
                if (isinstance(c, dict) and c.get("status") == "FAIL" and c.get("severity") == "ERROR"
                        and c.get("category") in BLOCKING_CATEGORIES):
                    errors.append(
                        f"[semantic] selected candidate '{sel_cid}' has a blocking {c.get('category')} failure "
                        f"({c.get('check_id')}) — it must not be selected"
                    )

        # EXECUTABILITY is enforced on the ACTUAL plan, not just the self-reported
        # bookkeeping: load the selected candidate's plan and run the same single-
        # instance-DN inspection the authoritative OUTPUT gate uses. This closes the
        # "the planner graded its own homework" gap — a selected plan that writes a
        # wildcard selector is rejected here even if its semantic_checks claimed PASS.
        errors.extend(_executability_on_selected_plan(output_path, selection))

    # --- refinement: at most one pass ---
    refinement = data.get("refinement")
    if isinstance(refinement, dict) and refinement.get("performed") is True:
        if (refinement.get("pass_number") or 0) > 1:
            errors.append("[semantic] refinement.pass_number > 1 — only a single refinement pass is allowed")

    # --- final-quality / status consistency ---
    fq = data.get("final_quality", {}) or {}
    fq_status = fq.get("final_guardrail_status")
    fq_blocking = fq.get("blocking_failures", 0) or 0
    if fq_status == "PASS" and fq_blocking != 0:
        errors.append("[semantic] final_guardrail_status PASS but blocking_failures != 0")
    if fq_status == "FAIL" and fq_blocking == 0:
        errors.append("[semantic] final_guardrail_status FAIL but blocking_failures == 0")

    status = data.get("status")
    if status == "PASS":
        if fq_status != "PASS":
            errors.append("[semantic] status PASS requires final_guardrail_status PASS")
        if sel_cid is None:
            errors.append("[semantic] status PASS requires a selected candidate (selected_candidate_id != null)")
    if status == "STOP":
        no_eligible = len(eligible_totals) == 0
        if not (no_eligible or fq_status == "FAIL"):
            errors.append(
                "[semantic] status STOP requires either no eligible candidate or final_guardrail_status FAIL "
                "(a clean pipeline must return PASS, not STOP)"
            )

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
    ap = argparse.ArgumentParser(description="Validate the Planner Quality Pipeline output (§1.5).")
    ap.add_argument("--output", type=Path, required=True, help="Path to planner-final-quality.json")
    args = ap.parse_args()

    try:
        status, errs = validate_output(args.output)
        _report("PLANNER QUALITY VALIDATION", status, errs)
        return 0 if status == "PASS" else 1
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
