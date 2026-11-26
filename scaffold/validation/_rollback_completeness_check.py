#!/usr/bin/env python3
"""
Focused tests for the deterministic planning-time ROLLBACK COMPLETENESS check
(validate_test_planner.check_rollback_completeness).

Covers the six approved cases:
  1. Valid mutation with matching rollback.
  2. Mutation with missing rollback.
  3. Conditional mutation with conditional rollback.
  4. Conditional mutation without rollback.
  5. Read-only plan.
  6. Mutation present in test_steps[] but MISSING from mo_dependencies[]
     (must still be validated — it must not silently escape).

Feature-independent: the check names no MO/attribute/feature. These fixtures use
telecom-shaped DNs only because the matcher operates on DN/attribute STRUCTURE.

Run:  python3 _rollback_completeness_check.py
Exit: 0 all pass, 1 a case failed.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import validate_test_planner as V  # noqa: E402

FAILS = 0


def _expect(name: str, got_violations: list[str], expect_blocked: bool) -> None:
    global FAILS
    blocked = len(got_violations) > 0
    ok = blocked == expect_blocked
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {name}: "
          f"{'violations' if blocked else 'no violations'} "
          f"(expected {'violations' if expect_blocked else 'none'})")
    if not ok:
        FAILS += 1
        for v in got_violations:
            print(f"        - {v}")


DN_A = "GNBDUFunction=1,NRCellDU=X_0001_11"
DN_B = "GNBDUFunction=1,NRSectorCarrier=27"


def case1_valid_with_rollback() -> None:
    plan = {
        "test_steps": [
            {"step_id": "2.1", "action": f"set {DN_A} cellBarred BARRED",
             "mo_ref": DN_A, "expected_result": "barred", "evidence": "log"},
        ],
        "rollback_steps": [
            f"Restore {DN_A} cellBarred to baseline NOT_BARRED (1)",
        ],
    }
    _expect("1 valid mutation with matching rollback", V.check_rollback_completeness(plan), expect_blocked=False)


def case2_missing_rollback() -> None:
    plan = {
        "test_steps": [
            {"step_id": "2.1", "action": f"set {DN_A} cellBarred BARRED",
             "mo_ref": DN_A, "expected_result": "barred", "evidence": "log"},
        ],
        "rollback_steps": [],
    }
    _expect("2 mutation with missing rollback", V.check_rollback_completeness(plan), expect_blocked=True)


def case2b_mention_only_not_enough() -> None:
    # A rollback that NAMES the MO+attribute but has NO restoration intent must NOT count.
    plan = {
        "test_steps": [
            {"step_id": "2.1", "action": f"set {DN_A} cellBarred BARRED",
             "mo_ref": DN_A, "expected_result": "barred", "evidence": "log"},
        ],
        "rollback_steps": [f"Check {DN_A} cellBarred after the test"],  # mention only
    }
    _expect("2b mention-only rollback is rejected", V.check_rollback_completeness(plan), expect_blocked=True)


def case2c_wrong_instance_not_enough() -> None:
    # Rollback names the right attribute + a restore intent but a DIFFERENT instance.
    plan = {
        "test_steps": [
            {"step_id": "2.1", "action": f"set {DN_A} cellBarred BARRED",
             "mo_ref": DN_A, "expected_result": "barred", "evidence": "log"},
        ],
        "rollback_steps": ["Restore GNBDUFunction=1,NRCellDU=X_0001_10 cellBarred to NOT_BARRED"],
    }
    _expect("2c wrong-instance rollback is rejected", V.check_rollback_completeness(plan), expect_blocked=True)


def case3_conditional_with_conditional_rollback() -> None:
    plan = {
        "test_steps": [
            {"step_id": "0.5", "action": f"get {DN_B} administrativeState; if LOCKED set administrativeState UNLOCKED",
             "mo_ref": DN_B, "expected_result": "unlocked", "evidence": "log"},
        ],
        "rollback_steps": [
            f"Restore {DN_B} administrativeState if it was changed",
        ],
    }
    _expect("3 conditional mutation with conditional rollback", V.check_rollback_completeness(plan), expect_blocked=False)


def case4_conditional_without_rollback() -> None:
    plan = {
        "test_steps": [
            {"step_id": "0.5", "action": f"get {DN_B} administrativeState; if LOCKED set administrativeState UNLOCKED",
             "mo_ref": DN_B, "expected_result": "unlocked", "evidence": "log"},
        ],
        "rollback_steps": ["Set UE airplane mode OFF and confirm normal attach"],  # unrelated
    }
    _expect("4 conditional mutation without rollback", V.check_rollback_completeness(plan), expect_blocked=True)


def case5_read_only_plan() -> None:
    plan = {
        "test_steps": [
            {"step_id": "0.1", "action": "lt all then confirm node reachable",
             "expected_result": "reachable", "evidence": "log"},
            {"step_id": "0.3", "action": f"get {DN_A} ssbFrequency to confirm the live frequency",
             "mo_ref": DN_A, "expected_result": "read", "evidence": "log"},
            {"step_id": "3.5", "action": "run DL traffic via iperf3 -c ... -R",
             "expected_result": "traffic", "evidence": "iperf"},
        ],
        "rollback_steps": [],
    }
    _expect("5 read-only plan (no writes)", V.check_rollback_completeness(plan), expect_blocked=False)


def case6_write_missing_from_mo_dependencies() -> None:
    # The write is in test_steps[] but there is NO mo_dependencies[] entry for it.
    # Enumerating from test_steps[] must still catch it (no silent escape).
    plan = {
        "mo_dependencies": [],  # deliberately empty / omits the write
        "test_steps": [
            {"step_id": "9.9", "action": f"set {DN_A} connModeUeAllowedToBarredCellType NONE",
             "mo_ref": DN_A, "expected_result": "set", "evidence": "log"},
        ],
        "rollback_steps": [],  # no rollback -> must be flagged
    }
    viols = V.check_rollback_completeness(plan)
    _expect("6 write only in test_steps (not mo_dependencies) is validated", viols, expect_blocked=True)


def main() -> int:
    case1_valid_with_rollback()
    case2_missing_rollback()
    case2b_mention_only_not_enough()
    case2c_wrong_instance_not_enough()
    case3_conditional_with_conditional_rollback()
    case4_conditional_without_rollback()
    case5_read_only_plan()
    case6_write_missing_from_mo_dependencies()
    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED")
        return 1
    print("all rollback-completeness cases PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
