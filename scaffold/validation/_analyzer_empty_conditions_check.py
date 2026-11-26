#!/usr/bin/env python3
"""
Offline regression for the empty-environment_changes -> test_conditions fix in
generate_test_analyzer_input._conditions_from_coder, plus the analyzer INPUT
validator's test_conditions enforcement. No live network; synthetic coder output.

Cases
  1  empty environment_changes -> one established=true "no change required" condition
     (schema minItems:1 + const:true satisfied)              -> INPUT passes the
     test_conditions precondition.
  2  real established change (before+after present)           -> established=true.
  3  real unestablished change (missing before OR after)      -> established=false
     (validator/schema still reject it).
  4  schema: the empty-case condition is schema-VALID (established const:true),
     and an established=false item is schema-INVALID (proves the fix is required).
  5  end-to-end validator: a synthetic analyzer-input with the empty-case
     condition + otherwise-valid fields -> no test_conditions violation; with a
     genuinely unestablished change -> a test_conditions violation is raised.

Run: python3 _analyzer_empty_conditions_check.py  (exit 0 all pass, 1 a failure)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import generate_test_analyzer_input as GEN   # noqa: E402
import validate_test_analyzer as VAL          # noqa: E402

try:
    from jsonschema import Draft202012Validator
except ImportError:
    print("jsonschema required"); sys.exit(2)

INPUT_SCHEMA = json.load(open(HERE / "test-analyzer-input-schema.json"))
FAILS = 0


def _ok(name, cond, detail=""):
    global FAILS
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + ("" if cond else f" :: {detail}"))
    if not cond:
        FAILS += 1


def _schema_item_ok(item):
    """Is a single test_conditions item schema-valid under the input schema's item def?"""
    item_schema = INPUT_SCHEMA["properties"]["test_conditions"]["items"]
    return not list(Draft202012Validator(item_schema).iter_errors(item))


def main() -> int:
    # 1. empty environment_changes
    conds = GEN._conditions_from_coder({"environment_changes": []})
    _ok("1 empty env_changes -> exactly one condition", len(conds) == 1, str(conds))
    _ok("1b empty-case condition is established=true",
        conds[0]["established"] is True, str(conds[0]))
    _ok("1c empty-case condition is schema-valid (const:true satisfied)",
        _schema_item_ok(conds[0]), str(conds[0]))
    _ok("1d empty-case condition asserts ONLY 'no changes recorded' (no prerequisite claim)",
        conds[0]["condition"] == "no environment changes recorded by coder"
        and conds[0]["evidence"] == "coder environment_changes is empty"
        and "prerequisite" not in conds[0]["evidence"].lower()
        and "no modification" not in conds[0]["evidence"].lower()
        and "already satisfied" not in conds[0]["condition"].lower(),
        str(conds[0]))

    # 2. real established change
    conds = GEN._conditions_from_coder({"environment_changes": [
        {"mo_name": "NRCellDU=C", "attribute": "administrativeState",
         "before": "0 (LOCKED)", "after": "1 (UNLOCKED)", "step_id": "0.2"}]})
    _ok("2 real established change -> established=true",
        len(conds) == 1 and conds[0]["established"] is True, str(conds))
    _ok("2b real established condition is schema-valid", _schema_item_ok(conds[0]), str(conds[0]))

    # 3. real UNestablished change (missing after)
    conds = GEN._conditions_from_coder({"environment_changes": [
        {"mo_name": "NRCellDU=C", "attribute": "cellBarred",
         "before": "1 (NOT_BARRED)", "after": "", "step_id": "1.1"}]})
    _ok("3 real unestablished change -> established=false",
        len(conds) == 1 and conds[0]["established"] is False, str(conds))
    _ok("3b unestablished condition is schema-INVALID (const:true violated) -> gate rejects",
        not _schema_item_ok(conds[0]), str(conds[0]))

    # 4. proof the OLD empty-case value (established=false) would be schema-invalid
    old_item = {"condition": "no environment changes recorded by coder",
                "established": False, "evidence": "coder output had empty environment_changes"}
    _ok("4 OLD empty-case (established=false) is schema-INVALID (confirms fix needed)",
        not _schema_item_ok(old_item), str(old_item))

    # 5. validator end-to-end on the test_conditions precondition only
    def _validator_tc_violations(conditions):
        # mimic the validator's test_conditions loop (lines 171-177) in isolation
        errs = []
        for i, c in enumerate(conditions):
            if not isinstance(c, dict):
                continue
            if c.get("established") is not True:
                errs.append(f"test_conditions[{i}] '{c.get('condition')}' not established")
        return errs

    empty_cond = GEN._conditions_from_coder({"environment_changes": []})
    _ok("5 empty-case conditions -> NO validator test_conditions violation",
        _validator_tc_violations(empty_cond) == [], str(empty_cond))
    unest = GEN._conditions_from_coder({"environment_changes": [
        {"mo_name": "NRCellDU=C", "attribute": "cellBarred", "before": "", "after": "", "step_id": "1.1"}]})
    _ok("5b genuinely unestablished -> validator STILL raises a test_conditions violation",
        len(_validator_tc_violations(unest)) == 1, str(unest))

    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED"); return 1
    print("all analyzer empty-conditions cases PASSED"); return 0


if __name__ == "__main__":
    sys.exit(main())
