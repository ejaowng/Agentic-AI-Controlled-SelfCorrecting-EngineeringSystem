#!/usr/bin/env python3
"""One command, one cycle: emit contract -> subloop driver (C1/C2/C3 gate +
TRUSTED execute + record) -> print summary.

Stage-2 command-execution INTEGRITY (Option B): execution is owned by
subloop_driver.py, NOT by this wrapper. The driver validates the contract,
and ONLY on C2 APPROVED executes exactly that approved command itself (fixed
read-only `lt all` preamble + the one approved command) via the existing
stdin-pipe moshell executor, then records the result. This wrapper no longer
builds its own .mos, never runs moshell directly, and never feeds
caller-supplied stdout/exit back — so the executed command is provably the
approved command recorded in history.

Honors "one objective per .mos": each invocation runs exactly ONE moshell command
(the driver prepends the fixed read-only preamble).

Usage:
  cmd_cycle.py <seq> <milestone> <intent> <expected> <affected_csv> <reason> <moshell_command>
    intent: verify_state|modify_state|collect_evidence|setup|teardown|observe
    affected_csv: semicolon-separated MO ids (use "" for none)
    moshell_command: the single get/set/action line (the preamble is auto-prepended by the driver)
Prints the driver's gate + execution summary.
"""
import json, os, subprocess, sys

SCAFFOLD = os.path.dirname(os.path.abspath(__file__))
V = os.path.join(SCAFFOLD, "validation")
MISSION = os.environ["MISSION_DIR"]
IT = int(os.environ.get("ATTEMPT", "1"))

seq = sys.argv[1]; milestone = sys.argv[2]; intent = sys.argv[3]
expected = sys.argv[4]; affected = [x for x in sys.argv[5].split(";") if x]; reason = sys.argv[6]
mos_cmd = sys.argv[7]

contract = {"command": mos_cmd, "execution_intent": intent, "target_milestone": milestone,
            "expected_observation": expected, "affected_mos": affected, "reason": reason,
            "sequence": int(seq)}
cpath = os.path.join(V, "command-contract.json")
json.dump(contract, open(cpath, "w"), indent=2)

driver = os.path.join(V, "subloop_driver.py")

# The driver now owns gate + execute + record in ONE trusted call. No separate
# execution step and no --exec-out/--exit feedback (those are rejected).
r = subprocess.run(["python3", driver, str(IT), seq, cpath, milestone],
                   capture_output=True, text=True)
sys.stdout.write(r.stdout)
if r.stderr.strip():
    sys.stderr.write(r.stderr)
sys.exit(r.returncode)
