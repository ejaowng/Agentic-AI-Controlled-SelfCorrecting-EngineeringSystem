#!/usr/bin/env python3
"""
Focused tests for V1 Option B — obligation-level coverage.

Exercises BOTH sides:
  * Feature Author inventory well-formedness: validate_feature_author._obligation_inventory_violations
  * Planner deterministic coverage: validate_test_planner.check_obligation_coverage
    (reads validation/feature-requirements.json from MISSION_DIR, so each case
     writes a tiny temp mission dir and points the module's MISSION_DIR at it).

Cases (the eight approved + the five additional):
  1  All mandatory obligations linked -> PASS
  2  One mandatory obligation omitted -> REJECT
  3  Unknown obligation ID -> REJECT
  4  Duplicate/conflicting obligation IDs -> REJECT (inventory) / duplicate link -> REJECT (plan)
  5  Requirement with multiple obligations, only one linked -> REJECT
  6  Missing obligation inventory in OBLIGATIONS mode (critical req w/o obligations) -> REJECT
  7  Valid LEGACY inventory -> existing behaviour preserved (planner check inert) -> PASS
  8  Corrected plan with complete links -> PASS
  9  New inventory missing inventory_mode (but has obligations) -> REJECT (no silent downgrade)
  10 Criterion reference with out-of-range index -> REJECT
  11 Valid step-ID reference -> PASS
  12 Plan that reorders criteria is revalidated against current contents

Run:  python3 _obligation_coverage_check.py
Exit: 0 all pass, 1 a case failed.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import validate_test_planner as VP      # noqa: E402
import validate_feature_author as FA     # noqa: E402

FAILS = 0


def _expect(name: str, violations: list[str], expect_blocked: bool) -> None:
    global FAILS
    blocked = len(violations) > 0
    ok = blocked == expect_blocked
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: "
          f"{'violations' if blocked else 'none'} (expected {'violations' if expect_blocked else 'none'})")
    if not ok:
        FAILS += 1
        for v in violations:
            print(f"        - {v}")


def _mission_with_inventory(inv: dict) -> Path:
    d = Path(tempfile.mkdtemp(prefix="oblcov_"))
    (d / "validation").mkdir(parents=True, exist_ok=True)
    (d / "validation" / "feature-requirements.json").write_text(json.dumps(inv), encoding="utf-8")
    return d


def _planner_check(inv: dict, plan: dict) -> list[str]:
    """Run the planner obligation-coverage check with MISSION_DIR pointed at a
    temp mission containing the given inventory."""
    d = _mission_with_inventory(inv)
    saved = VP.MISSION_DIR
    try:
        VP.MISSION_DIR = d
        return VP.check_obligation_coverage(plan)
    finally:
        VP.MISSION_DIR = saved


# --- inventory fixtures ----------------------------------------------------- #
def _req(rid, importance="CRITICAL", in_scope=True, obligations=None):
    r = {
        "id": rid, "statement": f"{rid} the source node must block carrier aggregation to a barred cell",
        "importance": importance, "in_scope": in_scope,
        "source_refs": ["deck quote about blocking carrier aggregation"],
        "covered_by_sections": ["scope"],
    }
    if obligations is not None:
        r["obligations"] = obligations
    return r


def _inv(requirements, mode="OBLIGATIONS", include_mode=True):
    inv = {
        "schema": "feature-requirements/v1",
        "feature_id": "FAJ 000 0000",
        "test_goal": {"value": "block carrier aggregation to a barred cell", "source": "PREFILLED_GOAL"},
        "requirements": requirements,
    }
    if include_mode:
        inv["inventory_mode"] = mode
    return inv


OB_A = {"obligation_id": "REQ-003-a", "statement": "block intra-gNB carrier aggregation to the barred cell"}
OB_B = {"obligation_id": "REQ-003-b", "statement": "block inter-gNB carrier aggregation to the barred cell"}

PLAN_STEPS = {
    "test_steps": [
        {"step_id": "2.1", "action": "set NRCellDU=...11 cellBarred BARRED", "expected_result": "x", "evidence": "y"},
        {"step_id": "4.1", "action": "inspect trace for SCell add", "expected_result": "x", "evidence": "y"},
    ],
    "pass_criteria": [{"criterion": "barred cell not added as SCell", "evidence_source": "trace"}],
    "failure_criteria": [{"criterion": "barred cell added as SCell", "evidence_source": "trace"}],
}


def _plan(covered):
    p = dict(PLAN_STEPS)
    p["covered_obligations"] = covered
    return p


# --- cases ------------------------------------------------------------------ #
def case1_all_linked():
    inv = _inv([_req("REQ-003", obligations=[OB_A, OB_B])])
    plan = _plan([
        {"obligation_id": "REQ-003-a", "covered_by": ["2.1"]},
        {"obligation_id": "REQ-003-b", "covered_by": ["pass_criteria[0]"]},
    ])
    _expect("1 all mandatory obligations linked", _planner_check(inv, plan), expect_blocked=False)


def case2_one_omitted():
    inv = _inv([_req("REQ-003", obligations=[OB_A, OB_B])])
    plan = _plan([{"obligation_id": "REQ-003-a", "covered_by": ["2.1"]}])  # -b missing
    _expect("2 one mandatory obligation omitted", _planner_check(inv, plan), expect_blocked=True)


def case3_unknown_id():
    inv = _inv([_req("REQ-003", obligations=[OB_A])])
    plan = _plan([
        {"obligation_id": "REQ-003-a", "covered_by": ["2.1"]},
        {"obligation_id": "REQ-999-z", "covered_by": ["2.1"]},  # unknown
    ])
    _expect("3 unknown obligation id", _planner_check(inv, plan), expect_blocked=True)


def case4_duplicate_inventory_ids():
    # same obligation_id under two requirements -> inventory well-formedness REJECT
    inv = _inv([_req("REQ-003", obligations=[OB_A]), _req("REQ-004", obligations=[{"obligation_id": "REQ-003-a", "statement": "block carrier aggregation duplicate"}])])
    _expect("4 duplicate obligation id (inventory)", FA._obligation_inventory_violations(inv), expect_blocked=True)


def case4b_duplicate_plan_link():
    inv = _inv([_req("REQ-003", obligations=[OB_A, OB_B])])
    plan = _plan([
        {"obligation_id": "REQ-003-a", "covered_by": ["2.1"]},
        {"obligation_id": "REQ-003-a", "covered_by": ["4.1"]},  # duplicate link
        {"obligation_id": "REQ-003-b", "covered_by": ["pass_criteria[0]"]},
    ])
    _expect("4b duplicate plan link", _planner_check(inv, plan), expect_blocked=True)


def case5_partial_coverage():
    # REQ-003 has two obligations; only intra-gNB (-a) linked -> REJECT (the REQ-003 example)
    inv = _inv([_req("REQ-003", obligations=[OB_A, OB_B])])
    plan = _plan([{"obligation_id": "REQ-003-a", "covered_by": ["2.1"]}])
    _expect("5 multiple obligations, only one linked", _planner_check(inv, plan), expect_blocked=True)


def case6_missing_obligations_in_obligations_mode():
    # OBLIGATIONS mode but an in-scope CRITICAL requirement declares no obligations
    inv = _inv([_req("REQ-003", obligations=None)])
    _expect("6 missing obligations in OBLIGATIONS mode (author gate)", FA._obligation_inventory_violations(inv), expect_blocked=True)


def case7_legacy_inventory():
    # LEGACY mode -> planner obligation check inert even with no covered_obligations
    inv = _inv([_req("REQ-003", obligations=None)], mode="LEGACY")
    plan = dict(PLAN_STEPS)  # no covered_obligations
    _expect("7 valid LEGACY inventory (planner check inert)", _planner_check(inv, plan), expect_blocked=False)
    # and author gate does not require obligations in LEGACY
    _expect("7b LEGACY author gate requires no obligations", FA._obligation_inventory_violations(inv), expect_blocked=False)


def case8_corrected_plan_complete():
    inv = _inv([_req("REQ-003", obligations=[OB_A, OB_B])])
    corrected = _plan([
        {"obligation_id": "REQ-003-a", "covered_by": ["2.1"]},
        {"obligation_id": "REQ-003-b", "covered_by": ["failure_criteria[0]"]},
    ])
    _expect("8 corrected plan with complete links", _planner_check(inv, corrected), expect_blocked=False)


def case9_missing_mode_with_obligations():
    inv = _inv([_req("REQ-003", obligations=[OB_A])], include_mode=False)  # obligations but no mode
    _expect("9 new inventory missing inventory_mode (no silent downgrade)",
            FA._obligation_inventory_violations(inv), expect_blocked=True)


def case10_criterion_index_out_of_range():
    inv = _inv([_req("REQ-003", obligations=[OB_A])])
    plan = _plan([{"obligation_id": "REQ-003-a", "covered_by": ["pass_criteria[5]"]}])  # only 1 pass criterion
    _expect("10 criterion reference out-of-range index", _planner_check(inv, plan), expect_blocked=True)


def case11_valid_step_id_reference():
    inv = _inv([_req("REQ-003", obligations=[OB_A])])
    plan = _plan([{"obligation_id": "REQ-003-a", "covered_by": ["4.1"]}])  # real step id
    _expect("11 valid step-ID reference", _planner_check(inv, plan), expect_blocked=False)


def case12_reordered_criteria_revalidated():
    # A plan links failure_criteria[1], then the plan is shortened to 1 failure
    # criterion; the SAME link must now be out of range (revalidated vs current).
    inv = _inv([_req("REQ-003", obligations=[OB_A])])
    plan_two_fail = _plan([{"obligation_id": "REQ-003-a", "covered_by": ["failure_criteria[1]"]}])
    plan_two_fail["failure_criteria"] = [
        {"criterion": "f0", "evidence_source": "t"},
        {"criterion": "f1", "evidence_source": "t"},
    ]
    _expect("12a index valid against 2 failure criteria", _planner_check(inv, plan_two_fail), expect_blocked=False)
    plan_one_fail = _plan([{"obligation_id": "REQ-003-a", "covered_by": ["failure_criteria[1]"]}])
    plan_one_fail["failure_criteria"] = [{"criterion": "f0", "evidence_source": "t"}]
    _expect("12b same index now out of range after criteria shrink", _planner_check(inv, plan_one_fail), expect_blocked=True)


def main() -> int:
    case1_all_linked()
    case2_one_omitted()
    case3_unknown_id()
    case4_duplicate_inventory_ids()
    case4b_duplicate_plan_link()
    case5_partial_coverage()
    case6_missing_obligations_in_obligations_mode()
    case7_legacy_inventory()
    case8_corrected_plan_complete()
    case9_missing_mode_with_obligations()
    case10_criterion_index_out_of_range()
    case11_valid_step_id_reference()
    case12_reordered_criteria_revalidated()
    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED")
        return 1
    print("all obligation-coverage cases PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
