#!/usr/bin/env python3
"""
Focused self-test for mo_ownership (attribute ownership + generic role consistency).

Covers the Step-2 required cases:
  1. verified owner            -> VERIFIED
  2. proven mismatch           -> MISMATCH (block)
  3. unknown owner             -> UNKNOWN (never falsely VERIFIED)
  4. incomplete snapshot       -> UNKNOWN (missing attr), not a false mismatch
  5. legitimate shared-role    -> no role conflict (many MOs share a role; one
                                  attribute owned by many classes stays VERIFIED)
  6. conflicting declarations  -> [role] conflict (one MO, two base roles)
  7. read-only operation       -> UNKNOWN read raises no mutation-unresolved error

Run:  python3 _ownership_role_check.py   (exit 0 = all pass, 1 = fail)
No network, no live node; builds owner maps from in-memory snapshot text.
"""
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import mo_ownership as mo

PASS = 0
FAIL = 0


def _expect(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}")


# A tiny snapshot in the real moshell dump shape: an FDN header line between
# rules, then "attribute   value" lines belonging to that MO block.
SNAP = """\
==================================================
123                                  GNBDUFunction=1,NRCellDU=cell_10
==================================================
cellBarred                           1 (NOT_BARRED)
ssbFrequency                         647328
administrativeState                  1 (UNLOCKED)
==================================================
124                                  GNBCUCPFunction=1,UeMC=1,UeMCCellProfile=Default
==================================================
connModeUeAllowedToBarredCellType    0 (ALL)
==================================================
125                                  GNBDUFunction=1,NRSectorCarrier=26
==================================================
administrativeState                  1 (UNLOCKED)
configuredMaxTxPower                 250
"""


def _write_snapshot(text):
    d = tempfile.mkdtemp()
    p = Path(d) / "SNAP.txt"
    p.write_text(text, encoding="utf-8")
    return [p]


def main():
    print("=== mo_ownership ownership + role self-test ===")

    full = mo.build_owner_map(_write_snapshot(SNAP))

    # 1. verified owner
    _expect(mo.classify_ownership("NRCellDU", "cellBarred", full) == "VERIFIED",
            "verified owner: NRCellDU.cellBarred -> VERIFIED")
    _expect(mo.classify_ownership("UeMCCellProfile", "connModeUeAllowedToBarredCellType", full) == "VERIFIED",
            "verified owner: UeMCCellProfile.connModeUeAllowedToBarredCellType -> VERIFIED")

    # 2. proven mismatch (the confirmed historical failure shape)
    _expect(mo.classify_ownership("NRCellDU", "connModeUeAllowedToBarredCellType", full) == "MISMATCH",
            "proven mismatch: NRCellDU.connModeUeAllowedToBarredCellType -> MISMATCH")

    # 3. unknown owner (attribute never present in snapshot)
    _expect(mo.classify_ownership("NRCellDU", "madeUpAttr", full) == "UNKNOWN",
            "unknown owner: NRCellDU.madeUpAttr -> UNKNOWN (not VERIFIED)")

    # 4. incomplete snapshot: a snapshot that OMITS connMode... must yield UNKNOWN
    #    for it, NOT a false MISMATCH, even though cellBarred is present.
    partial_text = "\n".join(
        ln for ln in SNAP.splitlines() if "connModeUeAllowedToBarredCellType" not in ln
    )
    partial = mo.build_owner_map(_write_snapshot(partial_text))
    _expect(mo.classify_ownership("UeMCCellProfile", "connModeUeAllowedToBarredCellType", partial) == "UNKNOWN",
            "incomplete snapshot: missing attr -> UNKNOWN (not false mismatch)")
    _expect(mo.classify_ownership("NRCellDU", "cellBarred", partial) == "VERIFIED",
            "incomplete snapshot: still VERIFIED for a present attr")

    # 4b. NO snapshot at all -> everything UNKNOWN (degrade safe)
    empty = mo.build_owner_map([])
    _expect(mo.classify_ownership("NRCellDU", "cellBarred", empty) == "UNKNOWN",
            "no snapshot -> UNKNOWN (degrade safe, no false verdict)")

    # 5. legitimate shared-role mapping: many MOs with the SAME role is fine; and a
    #    shared attribute (administrativeState under several classes) stays VERIFIED.
    _expect(mo.classify_ownership("NRSectorCarrier", "administrativeState", full) == "VERIFIED"
            and mo.classify_ownership("NRCellDU", "administrativeState", full) == "VERIFIED",
            "shared ownership: administrativeState VERIFIED under multiple classes")
    allowed_shared = {"mos": [
        {"mo_id": "GNBDUFunction=1,NRCellDU=cell_10", "role": "SCell", "allowed_operations": ["READ", "MODIFY"]},
        {"mo_id": "GNBDUFunction=1,NRSectorCarrier=26", "role": "SCell_carrier", "allowed_operations": ["READ"]},
        {"mo_id": "GNBDUFunction=1,NRCellDU=cell_20", "role": "SCell", "allowed_operations": ["READ"]},
    ]}
    plan_shared = {"mo_dependencies": [], "test_steps": [], "network_configuration": []}
    _expect(mo.role_consistency_violations(plan_shared, allowed_shared) == [],
            "legitimate shared role: two MOs both 'SCell' + 'SCell_carrier' base-SCELL -> no conflict")

    # 6. conflicting declarations: same MO instance given two different base roles.
    allowed_conflict = {"mos": [
        {"mo_id": "GNBDUFunction=1,NRCellDU=cell_10", "role": "PCell", "allowed_operations": ["READ", "MODIFY"]},
    ]}
    plan_conflict = {
        "mo_dependencies": [
            {"mo_name": "GNBDUFunction=1,NRCellDU=cell_10", "attribute": "cellBarred", "role": "SCell"}
        ],
        "network_configuration": [],
        "test_steps": [],
    }
    conflict_viol = mo.role_consistency_violations(plan_conflict, allowed_conflict)
    _expect(any(v.startswith("[role]") for v in conflict_viol),
            "conflicting declarations: one MO as PCell + SCell -> [role] conflict")

    # 7. read-only on an UNKNOWN attribute raises NO mutation-unresolved concern.
    #    (plan_attr_pairs marks is_set=False for a get step.)
    plan_read = {
        "mo_dependencies": [],
        "network_configuration": [],
        "test_steps": [
            {"step_id": "0.1", "action": "get GNBDUFunction=1,NRCellDU=cell_10 madeUpAttr",
             "expected_result": "read", "evidence": "out", "mo_ref": "GNBDUFunction=1,NRCellDU=cell_10"},
        ],
    }
    pairs = mo.plan_attr_pairs(plan_read)
    _expect(all(not is_set for (_c, _a, is_set) in pairs) and any(a == "madeUpAttr" for (_c, a, _s) in pairs),
            "read-only op: get on UNKNOWN attr parsed as is_mutation=False (never blocks)")

    print(f"\n=== mo_ownership self-test: {PASS} passed, {FAIL} failed ===")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
