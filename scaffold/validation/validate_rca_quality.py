#!/usr/bin/env python3
"""
RCA Quality Pipeline validator (Workflow §RCA.5).

Purpose
-------
The RCA Quality Enhancement adds evidence-grounded multi-perspective sampling + Critic reflection
*inside* the Test RCA Analyzer agent, between the §RCA.0 input gate and the §RCA.9 output gate. This
validator gives that internal pipeline deterministic guarantees. It is NOT a replacement for
validate_test_rca_analyzer.py — the authoritative validated RCA is still
results/test-rca-analyzer-output.json (§RCA.9), and the Fix Validator remains the sole authorizer of
any fix entering the retry loop. This validator only checks the quality pipeline's own bookkeeping and
its selection/refinement invariants.

  OUTPUT gate (run AFTER the pipeline emits results/rca-quality/rca-final-quality.json):
    - strict JSON-schema structural validation (rca-quality-output-schema.json)
    - semantic invariants:
        * a candidate marked REJECTED must carry >=1 blocking (ERROR) failure; ACCEPTED must carry 0
          (blocking_failures must equal the ERROR-fail count)
        * eligibility must agree with blocking failures (a hard failure can never be scored eligible —
          the score never overrides an evidence guardrail)
        * selection.total == i_pathway + i_fix + i_evidence for each candidate
        * the selected candidate is eligible AND has the maximum total among eligible candidates
        * the selected candidate must not carry a blocking FAILURE_PATHWAY / FIX_ALIGNMENT /
          EVIDENCE_CATEGORY / ROOT_CAUSE_SUPPORT failure
        * refinement, if performed, is exactly one pass (pass_number <= 1)
        * final_quality.blocking_failures == 0  iff  final_guardrail_status == PASS
        * status PASS requires final_guardrail_status PASS + a non-null selection;
          status STOP requires no eligible candidate OR final_guardrail_status FAIL
    -> PASS or a list of violations

Usage
-----
  python3 validate_rca_quality.py --output results/rca-quality/rca-final-quality.json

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
OUTPUT_SCHEMA = HERE / "rca-quality-output-schema.json"

BLOCKING_CATEGORIES = {"FAILURE_PATHWAY", "EVIDENCE_REFERENCE", "EVIDENCE_CATEGORY",
                       "ROOT_CAUSE_SUPPORT", "FIX_ALIGNMENT", "FIX_SCOPE"}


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
    n = 0
    for c in check_result.get("checks", []) or []:
        if isinstance(c, dict) and c.get("status") == "FAIL" and c.get("severity") == "ERROR":
            n += 1
    return n


def validate_output(output_path: Path) -> tuple[str, list[str]]:
    data = _load_json(output_path)
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    checks_by_cid: dict[str, dict] = {}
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

    selection = data.get("selection", {}) or {}
    scores = selection.get("scores", []) or []
    eligible_totals: dict[str, int] = {}
    for s in scores:
        if not isinstance(s, dict):
            continue
        cid = s.get("candidate_id")
        total = s.get("total")
        computed = (s.get("i_pathway", 0) or 0) + (s.get("i_fix", 0) or 0) + (s.get("i_evidence", 0) or 0)
        if total is not None and total != computed:
            errors.append(f"[semantic] candidate {cid}: total {total} != i_pathway+i_fix+i_evidence ({computed})")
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
                    f"highest eligible score ({best}) — a high score must not override an evidence guardrail"
                )
        cr = checks_by_cid.get(sel_cid)
        if cr is not None:
            for c in cr.get("checks", []) or []:
                if (isinstance(c, dict) and c.get("status") == "FAIL" and c.get("severity") == "ERROR"
                        and c.get("category") in BLOCKING_CATEGORIES):
                    errors.append(
                        f"[semantic] selected candidate '{sel_cid}' has a blocking {c.get('category')} failure "
                        f"({c.get('check_id')}) — it must not be selected"
                    )

    refinement = data.get("refinement")
    if isinstance(refinement, dict) and refinement.get("performed") is True:
        if (refinement.get("pass_number") or 0) > 1:
            errors.append("[semantic] refinement.pass_number > 1 — only a single refinement pass is allowed")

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
                "[semantic] status STOP requires either no eligible candidate or final_guardrail_status FAIL"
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
    ap = argparse.ArgumentParser(description="Validate the RCA Quality Pipeline output (§RCA.5).")
    ap.add_argument("--output", type=Path, required=True, help="Path to rca-final-quality.json")
    args = ap.parse_args()

    try:
        status, errs = validate_output(args.output)
        _report("RCA QUALITY VALIDATION", status, errs)
        return 0 if status == "PASS" else 1
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
