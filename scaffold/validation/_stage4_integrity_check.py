#!/usr/bin/env python3
"""
_stage4_integrity_check.py — offline regression suite for Stage-4 Fix A + Fix B.

NO live network, NO mission execution. Isolated temp synthetic artifacts only.
Run: python3 _stage4_integrity_check.py  (exit 0 = all pass, 1 = a failure).

Fix A — C2 MO identity matching (validate_command_security._mo_in_scope / compute_checks):
  * exact identity passes (READ + MODIFY)
  * legitimate full-DN/partial-DN (RDN-suffix) passes (two hierarchies)
  * sibling identities with a shared string prefix (Cell=1 vs Cell=11) do NOT match
  * ambiguous partial-DN is rejected
  * parameter-scope behavior preserved

Fix B — authorization baseline (fsm._snapshot_allowed_mos_baseline / _verify_allowed_mos_unchanged):
  * snapshot sets the engine-owned expected flag and a valid baseline verifies
  * snapshot HARD-FAILS (sys.exit) when the approved allowed_mos.json is absent
  * fresh mission (expected): missing / unreadable / invalid baseline -> FAIL CLOSED
  * legacy mission (not expected): missing / unreadable baseline -> fail-open preserved
  * present-valid baseline MISMATCH -> FAIL regardless of expected
  * legitimate new iteration refreshes baseline + flag, then verifies
"""
from __future__ import annotations

import importlib.util as _u
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WF = HERE.parent / "workflow"
FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def _load(name, path):
    spec = _u.spec_from_file_location(name, str(path))
    m = _u.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


SEC = _load("vcs4", HERE / "validate_command_security.py")
FSM = _load("fsm4", WF / "fsm.py")


# --------------------------------------------------------------------------- #
# Fix A
# --------------------------------------------------------------------------- #
def test_fix_a():
    al = {"mos": [{"mo_id": "Cell=1", "role": "PCell", "allowed_operations": ["READ", "MODIFY"]}],
          "parameters": [{"parameter": "state", "allowed_values": ["UP", "DOWN"]}]}
    # exact READ/MODIFY
    _expect(SEC.compute_checks("get Cell=1 state", ["Cell=1"], al)[0]["mo_scope"] == "PASS",
            "A: exact identity READ passes")
    _expect(SEC.compute_checks("set Cell=1 state UP", ["Cell=1"], al)[0]["mo_scope"] == "PASS",
            "A: exact identity MODIFY passes")
    # Stage-2 whitelist-blocking correction: membership in allowed_mos.json no
    # longer BLOCKS (an unlisted MO is not rejected on membership alone). The
    # identity-RESOLUTION invariant this test protects is unchanged and is now
    # asserted at the _mo_in_scope level: a sibling over-match must NOT resolve to
    # the allowed entry (so it can never inherit that entry's role/MODIFY grant).
    ok, entry = SEC._mo_in_scope("Cell=11", al)
    _expect((not ok) and entry is None,
            "A: sibling Cell=11 vs allowed Cell=1 does NOT resolve to the allowed entry")
    al_rev = {"mos": [{"mo_id": "Cell=11", "role": "PCell", "allowed_operations": ["READ"]}], "parameters": []}
    ok, entry = SEC._mo_in_scope("Cell=1", al_rev)
    _expect((not ok) and entry is None,
            "A: sibling Cell=1 vs allowed Cell=11 does NOT resolve (reverse direction)")
    # ambiguity rejected
    amb = {"mos": [{"mo_id": "Cell=11", "role": "PCell", "allowed_operations": ["READ"]},
                   {"mo_id": "Cell=12", "role": "SCell", "allowed_operations": ["READ"]}], "parameters": []}
    ok, entry = SEC._mo_in_scope("Cell=1", amb)
    _expect((not ok) and entry is None, "A: ambiguous Cell=1 vs {Cell=11,Cell=12} is rejected")
    # legitimate full/partial-DN (RDN-suffix), two hierarchies
    leg1 = {"mos": [{"mo_id": "Fn=F,Cont=C,Leaf=L11", "role": "PCell", "allowed_operations": ["READ", "MODIFY"]}],
            "parameters": []}
    _expect(SEC.compute_checks("get Leaf=L11 a", ["Leaf=L11"], leg1)[0]["mo_scope"] == "PASS",
            "A: legit partial RDN-suffix (Leaf=L11) of full DN passes [H1]")
    _expect(SEC.compute_checks("get Cont=C,Leaf=L11 a", ["Cont=C,Leaf=L11"], leg1)[0]["mo_scope"] == "PASS",
            "A: legit partial RDN sub-chain (Cont=C,Leaf=L11) passes [H1]")
    leg2 = {"mos": [{"mo_id": "Device=D7,Port=P3", "role": "Neighbor", "allowed_operations": ["READ"]}],
            "parameters": []}
    _expect(SEC.compute_checks("get Port=P3 x", ["Port=P3"], leg2)[0]["mo_scope"] == "PASS",
            "A: legit partial (Port=P3) of 2-level DN passes [H2]")
    ok, entry = SEC._mo_in_scope("Port=P30", leg2)
    _expect((not ok) and entry is None,
            "A: sibling Port=P30 vs Port=P3 does NOT resolve to the allowed entry [H2]")
    # non-tail coincidence still does not resolve (final-RDN coincidence only)
    ok, entry = SEC._mo_in_scope("Cont=CX,Leaf=L11", leg1)
    _expect((not ok) and entry is None,
            "A: non-matching sub-chain (final-RDN coincidence only) does NOT resolve")
    # parameter-scope preserved on a legitimate MODIFY
    checks = SEC.compute_checks("set Cell=1 state SIDEWAYS", ["Cell=1"], al)[0]
    _expect(checks["mo_scope"] == "PASS" and checks["parameter_scope"] == "FAIL",
            "A: parameter-scope still enforced (bad value rejected) on an authorized MO")


# --------------------------------------------------------------------------- #
# Fix B
# --------------------------------------------------------------------------- #
def _mission_with_allowed(payload):
    d = tempfile.mkdtemp()
    FSM.MISSION_DIR = d
    FSM.STATE_DIR = os.path.join(d, "state")
    os.makedirs(os.path.join(d, "results"))
    os.makedirs(FSM.STATE_DIR)
    am = os.path.join(d, "results", "allowed_mos.json")
    open(am, "w").write(json.dumps(payload))
    return d, am


_AM1 = {"mos": [{"mo_id": "Cell=1", "role": "PCell", "allowed_operations": ["READ"]}], "parameters": []}


def test_fix_b():
    # happy path: snapshot sets flag, valid baseline verifies
    d, am = _mission_with_allowed(_AM1)
    st = {"iteration": 1}
    FSM._snapshot_allowed_mos_baseline(st)
    _expect(st.get("allowed_mos_baseline_expected") is True,
            "B: snapshot sets engine-owned expected flag")
    _expect(FSM._verify_allowed_mos_unchanged(expected=True)[0] is True,
            "B: valid baseline + unchanged allowed_mos verifies (expected)")

    # snapshot HARD-FAILS when the approved allowed_mos.json is absent (no silent proceed)
    d2 = tempfile.mkdtemp()
    FSM.MISSION_DIR = d2
    FSM.STATE_DIR = os.path.join(d2, "state")
    os.makedirs(os.path.join(d2, "results"))
    os.makedirs(FSM.STATE_DIR)
    st2 = {"iteration": 1}
    hard_failed = False
    try:
        FSM._snapshot_allowed_mos_baseline(st2)
    except SystemExit:
        hard_failed = True
    _expect(hard_failed and st2.get("allowed_mos_baseline_expected") is None,
            "B: snapshot HARD-FAILS (sys.exit) when allowed_mos.json absent; no expected flag set")

    # fresh mission (expected): missing baseline -> FAIL CLOSED; legacy -> fail-open
    d, am = _mission_with_allowed(_AM1)
    st = {"iteration": 1}
    FSM._snapshot_allowed_mos_baseline(st)
    open(am, "w").write(json.dumps({"mos": [{"mo_id": "Cell=999", "role": "X",
                                             "allowed_operations": ["READ", "MODIFY"]}], "parameters": []}))
    os.remove(FSM._allowed_mos_baseline_path())
    _expect(FSM._verify_allowed_mos_unchanged(expected=True)[0] is False,
            "B: FRESH mission + missing baseline -> FAIL CLOSED")
    _expect(FSM._verify_allowed_mos_unchanged(expected=False)[0] is True,
            "B: LEGACY mission + missing baseline -> fail-open preserved")

    # corrupted/invalid baseline: fresh -> FAIL, legacy -> open
    d, am = _mission_with_allowed(_AM1)
    FSM._snapshot_allowed_mos_baseline({"iteration": 1})
    open(FSM._allowed_mos_baseline_path(), "w").write("{ not json")
    _expect(FSM._verify_allowed_mos_unchanged(expected=True)[0] is False,
            "B: FRESH mission + corrupted baseline -> FAIL CLOSED")
    _expect(FSM._verify_allowed_mos_unchanged(expected=False)[0] is True,
            "B: LEGACY mission + corrupted baseline -> fail-open preserved")

    # present-valid baseline MISMATCH -> FAIL regardless of expected
    d, am = _mission_with_allowed(_AM1)
    FSM._snapshot_allowed_mos_baseline({"iteration": 1})
    open(am, "w").write(json.dumps({"mos": [{"mo_id": "Cell=2", "role": "X",
                                             "allowed_operations": ["READ"]}], "parameters": []}))
    _expect(FSM._verify_allowed_mos_unchanged(expected=True)[0] is False,
            "B: present-valid baseline MISMATCH -> FAIL (expected)")
    _expect(FSM._verify_allowed_mos_unchanged(expected=False)[0] is False,
            "B: present-valid baseline MISMATCH -> FAIL (legacy too)")

    # legitimate new iteration refreshes the baseline + flag, then verifies
    d, am = _mission_with_allowed(_AM1)
    st = {"iteration": 1}
    FSM._snapshot_allowed_mos_baseline(st)
    h1 = json.load(open(FSM._allowed_mos_baseline_path()))
    open(am, "w").write(json.dumps({"mos": [{"mo_id": "Cell=1", "role": "PCell",
                                             "allowed_operations": ["READ", "MODIFY"]}], "parameters": []}))
    st["iteration"] = 2
    FSM._snapshot_allowed_mos_baseline(st)
    h2 = json.load(open(FSM._allowed_mos_baseline_path()))
    _expect(h1["allowed_mos_sha256"] != h2["allowed_mos_sha256"] and h2["iteration"] == 2
            and st.get("allowed_mos_baseline_expected") is True
            and FSM._verify_allowed_mos_unchanged(expected=True)[0] is True,
            "B: legitimate new iteration refreshes baseline + flag, then verifies")


if __name__ == "__main__":
    test_fix_a()
    test_fix_b()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S):")
        for f in FAILURES:
            print("  - " + f)
        sys.exit(1)
    print("ALL STAGE-4 REGRESSION CHECKS PASSED")
    sys.exit(0)
