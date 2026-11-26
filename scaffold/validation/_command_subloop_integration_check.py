#!/usr/bin/env python3
"""
Command Execution Sub-Loop INTEGRATION test.

Proves the three per-command gates INTEGRATE in workflow order for a single command:

    Command Schema Validator (BLOCKING)  ->  Command Security Validator (BLOCKING)
                                          ->  Command Integrity Auditor (PASSIVE)

It exercises the SAFE path (all gates let the command through) and the two BLOCKING guards
(dangerous verb, out-of-scope MO) that MUST stop execution, plus the passivity guarantee (a LOW /
CRITICAL integrity score is still a valid PASS artifact — integrity never blocks).

Exit 0 only if every gate behaves as expected.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

MISSION = Path(__file__).resolve().parent.parent
VAL = MISSION / "validation"
PY = sys.executable
failures = []


def run(desc, args, expect_ok=True):
    proc = subprocess.run([PY, *args], cwd=MISSION, capture_output=True, text=True)
    ok = proc.returncode == 0
    tag = "OK " if ok == expect_ok else "XX "
    print(f"  [{tag}] {desc}  (exit={proc.returncode}, expected_ok={expect_ok})")
    if ok != expect_ok:
        failures.append(desc)
        print("        " + proc.stdout.replace("\n", "\n        "))


def write(tmp, name, obj):
    p = Path(tmp) / name
    p.write_text(json.dumps(obj, indent=2))
    return str(p.relative_to(MISSION)) if p.is_relative_to(MISSION) else str(p)


with tempfile.TemporaryDirectory(dir=MISSION) as tmp:
    ALLOWED = "validation/allowed_mos.example.json"
    MSTATE = "validation/milestone_state.example.json"
    # Security-constraints file resolved layout-independently. The validator
    # resolves relative paths against its own MISSION_DIR (= the scaffold root in
    # the shared layout), so point one level up into the repo-shared constraints/.
    _repo_constraints = MISSION.parent / "constraints" / "test-coder-constraints.md"
    CONSTRAINTS = (
        "../constraints/test-coder-constraints.md"
        if _repo_constraints.exists()
        else "../../constraints/test-coder-constraints.md"
    )

    # ------------------------------------------------------------------ SAFE path
    print("SAFE path: Schema -> Security -> Integrity (command let through)")
    safe_contract = {
        "command": "get NRCellDU=1517115_3001_0001_11 cellBarred",
        "execution_intent": "verify_state", "target_milestone": "M3",
        "expected_observation": "SCell cellBarred is BARRED",
        "affected_mos": ["NRCellDU=1517115_3001_0001_11"], "sequence": 7,
    }
    c = write(tmp, "safe_contract.json", safe_contract)
    run("Schema gate (well-formed)", ["validation/validate_command.py", "--input", c, "--sequence", "7"])

    sec_in = {
        "iteration": 1, "sequence": 7,
        "command": {"command": safe_contract["command"], "execution_intent": "verify_state",
                    "affected_mos": safe_contract["affected_mos"]},
        "allowed_mos": {"path": ALLOWED, "exists": True},
        "security_constraints": {"path": CONSTRAINTS, "exists": True},
    }
    s = write(tmp, "safe_sec.json", sec_in)
    run("Security gate (safe/authorized)", ["validation/validate_command_security.py", "--input", s,
                                            "--iteration", "1", "--sequence", "7", "--allowed-mos", ALLOWED])

    int_in = {
        "iteration": 1, "sequence": 7,
        "command": {k: safe_contract[k] for k in ("command", "execution_intent", "target_milestone",
                                                  "expected_observation", "affected_mos")},
        "test_plan": {"path": "validation/test-planner-output.example.json", "exists": True},
        "milestone_state": {"path": MSTATE, "exists": True},
    }
    i = write(tmp, "safe_int.json", int_in)
    run("Integrity gate input (passive)", ["validation/validate_command_integrity.py", "--input", i,
                                           "--iteration", "1", "--sequence", "7", "--milestone-state", MSTATE])

    # ------------------------------------------------------------------ BLOCKING guards
    print()
    print("BLOCKING guards: unsafe command must be stopped by Security")
    dangerous = {"iteration": 1, "sequence": 8,
                 "command": {"command": "delete NRCellDU=1517115_3001_0001_11",
                             "execution_intent": "modify_state",
                             "affected_mos": ["NRCellDU=1517115_3001_0001_11"]},
                 "allowed_mos": {"path": ALLOWED, "exists": True},
                 "security_constraints": {"path": CONSTRAINTS, "exists": True}}
    d = write(tmp, "danger.json", dangerous)
    run("Security gate rejects a delete -> must BLOCK", ["validation/validate_command_security.py",
        "--input", d, "--allowed-mos", ALLOWED], expect_ok=False)

    # Stage-2 whitelist-blocking correction: an MO ABSENT from allowed_mos.json is
    # no longer blocked on membership alone — autonomous discovery is permitted. A
    # `set` on an undiscovered MO with an in-bounds/unbounded value now PASSES.
    disc = {"iteration": 1, "sequence": 9,
            "command": {"command": "set NRCellDU=1517115_3001_0009_99 administrativeState UNLOCKED",
                        "execution_intent": "modify_state",
                        "affected_mos": ["NRCellDU=1517115_3001_0009_99"]},
            "allowed_mos": {"path": ALLOWED, "exists": True},
            "security_constraints": {"path": CONSTRAINTS, "exists": True}}
    o = write(tmp, "disc.json", disc)
    run("Security gate ALLOWS an unlisted (discovered) MO set -> must PASS", ["validation/validate_command_security.py",
        "--input", o, "--allowed-mos", ALLOWED], expect_ok=True)

    # Non-membership safety still BLOCKS: barring the PCell (role from allowed_mos)
    # is rejected regardless of membership relaxation.
    pcell_bar = {"iteration": 1, "sequence": 10,
                 "command": {"command": "set NRCellDU=1517115_3001_0001_10 cellBarred BARRED",
                             "execution_intent": "modify_state",
                             "affected_mos": ["NRCellDU=1517115_3001_0001_10"]},
                 "allowed_mos": {"path": ALLOWED, "exists": True},
                 "security_constraints": {"path": CONSTRAINTS, "exists": True}}
    pb = write(tmp, "pcell_bar.json", pcell_bar)
    run("Security gate rejects barring the PCell (role rule) -> must BLOCK", ["validation/validate_command_security.py",
        "--input", pb, "--allowed-mos", ALLOWED], expect_ok=False)

    # ------------------------------------------------------------------ PASSIVE guarantee
    print()
    print("PASSIVE guarantee: a LOW/CRITICAL integrity result is still a valid PASS artifact")
    low = {"status": "OBSERVED", "iteration": 1, "sequence": 8, "quality_score": 0.31,
           "alignment": "CRITICAL_ALIGNMENT_DEVIATION", "target_milestone": "M3",
           "execution_observation": "NOT_EVALUATED", "milestone_recommendation": None,
           "reason": "Command inspects an unrelated MO; recorded as a deviation but execution not blocked."}
    l = write(tmp, "low_int.json", low)
    run("Integrity output PASS despite LOW score (never blocks)", ["validation/validate_command_integrity.py",
        "--output", l, "--iteration", "1", "--sequence", "8"], expect_ok=True)

    print()
    print("Passivity contract: an integrity artifact that tries to BLOCK must be rejected")
    blocking = {"status": "REJECTED", "iteration": 1, "sequence": 8, "quality_score": 0.2,
                "alignment": "LOW", "target_milestone": "M3"}
    b = write(tmp, "block_int.json", blocking)
    run("Integrity artifact with status=REJECTED -> must be rejected", ["validation/validate_command_integrity.py",
        "--output", b, "--iteration", "1", "--sequence", "8"], expect_ok=False)

print()
if failures:
    print(f"SUB-LOOP INTEGRATION RESULT: FAILED ({len(failures)} gate(s) unexpected)")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print("SUB-LOOP INTEGRATION RESULT: PASS — all three per-command gates behaved as expected.")
sys.exit(0)
