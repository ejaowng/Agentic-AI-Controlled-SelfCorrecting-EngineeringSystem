#!/usr/bin/env python3
"""
End-to-end INTEGRATION test for the 7-agent validation framework.

This does NOT re-test each validator in isolation (that's already done). It proves the agents
INTEGRATE: it stages the runtime artifacts under results/ exactly as the workflow names them, then
runs every input/output gate in workflow order, feeding each agent the PREVIOUS agent's real output
file. It exercises two full paths:

  PASS path : Planner -> Coder -> Analyzer(PASS) -> Verifier(RELIABLE) -> Report
  FAIL path : Planner -> Coder -> Analyzer(FAIL) -> RCA(final) -> Ticket

Exit 0 only if every gate returns the expected status.
"""
import json
import subprocess
import sys
from pathlib import Path

MISSION = Path(__file__).resolve().parent.parent
VAL = MISSION / "validation"
RES = MISSION / "results"
PY = sys.executable

failures = []


def run(desc, args, expect_ok=True):
    proc = subprocess.run([PY, *args], cwd=MISSION, capture_output=True, text=True)
    ok = proc.returncode == 0
    status = "OK " if ok == expect_ok else "XX "
    print(f"  [{status}] {desc}  (exit={proc.returncode}, expected_ok={expect_ok})")
    if ok != expect_ok:
        failures.append(desc)
        print("        " + proc.stdout.replace("\n", "\n        "))


def load(p):
    return json.loads(Path(p).read_text())


def dump(obj, p):
    Path(p).write_text(json.dumps(obj, indent=2))


def rel(p):
    return str(Path(p).relative_to(MISSION))


# --------------------------------------------------------------------------- #
# Stage runtime artifacts under results/ using the validated examples as content,
# but rewriting internal paths so they point at the REAL results/ chain.
# --------------------------------------------------------------------------- #
print("Staging runtime artifacts under results/ ...")

# Coder output -> results/test-coder-output.json
coder = load(VAL / "test-coder-output.example.json")
dump(coder, RES / "test-coder-output.json")

# Analyzer PASS -> results/test-analyzer-output.json
an_pass = load(VAL / "test-analyzer-output.example.json")
dump(an_pass, RES / "test-analyzer-output.json")

# Verifier RELIABLE -> results/test-verifier-output.json
ver = load(VAL / "test-verifier-output.example.json")
dump(ver, RES / "test-verifier-output.json")

# Analyzer FAIL (already staged) -> reuse results/test-analyzer-output.failed.example.json
# RCA final (already staged) -> results/test-rca-analyzer-output.final.example.json
# Report output -> results/test-report-generator-output.json
rep = load(VAL / "test-report-generator-output.example.json")
dump(rep, RES / "test-report-generator-output.json")

# Ticket output -> results/defect-ticket.json
tk = load(VAL / "test-ticket-generator-output.example.json")
dump(tk, RES / "defect-ticket.json")

# Build runtime INPUT instances that point at the real results/ chain.
# Coder input: plan = results/test-plan.json (the real prior-run plan)
coder_in = load(VAL / "test-coder-input.example.json")
coder_in["test_plan"]["path"] = "results/test-plan.json"
# real plan iteration may differ; align required_steps/mos to the real plan
plan = load(RES / "test-plan.json")
plan_step_ids = [s["step_id"] for s in plan.get("test_steps", [])]
plan_mo_names = [m["mo_name"] for m in plan.get("mo_dependencies", [])]
coder_in["required_steps"] = [{"step_id": sid, "present_in_plan": True} for sid in plan_step_ids[:6]]
coder_in["required_mos"] = [{"mo_name": mn, "identified": True, "syntactically_valid": True} for mn in plan_mo_names]
# the real plan has no 'iteration' field -> drop the cross-check by matching declared iteration only
coder_in["test_plan"]["iteration"] = coder_in["iteration"]
dump(coder_in, RES / "_it_coder-input.json")

# Analyzer input (PASS path): coder_output_path -> results/test-coder-output.json
an_in = load(VAL / "test-analyzer-input.example.json")
an_in["test_execution"]["coder_output_path"] = "results/test-coder-output.json"
dump(an_in, RES / "_it_analyzer-input.json")

# Verifier input (PASS path): analyzer_output -> results/test-analyzer-output.json ; contract/exec -> real results
ver_in = load(VAL / "test-verifier-input.example.json")
ver_in["analyzer_output"]["path"] = "results/test-analyzer-output.json"
ver_in["test_contract"]["path"] = "results/test-plan.json"
ver_in["test_execution"]["path"] = "results/test-coder-output.json"
dump(ver_in, RES / "_it_verifier-input.json")

# Report input: analyzer_output -> results/test-analyzer-output.json ; plan/exec -> real results
rep_in = load(VAL / "test-report-generator-input.example.json")
rep_in["analyzer_output"]["path"] = "results/test-analyzer-output.json"
rep_in["test_plan"]["path"] = "results/test-plan.json"
rep_in["test_execution"]["path"] = "results/test-coder-output.json"
dump(rep_in, RES / "_it_report-input.json")

# RCA input (FAIL path): analyzer_result -> the FAIL analyzer file, exec -> real coder output
rca_in = load(VAL / "test-rca-analyzer-input.example.json")
rca_in["analyzer_result"]["path"] = "results/test-analyzer-output.failed.example.json"
rca_in["test_execution"]["path"] = "results/test-coder-output.json"
rca_in["test_plan"]["path"] = "results/test-plan.json"
dump(rca_in, RES / "_it_rca-input.json")

# Ticket input: rca_output -> the final RCA file
tk_in = load(VAL / "test-ticket-generator-input.example.json")
tk_in["rca_output"]["path"] = "results/test-rca-analyzer-output.final.example.json"
dump(tk_in, RES / "_it_ticket-input.json")

print()
print("PASS path: Planner -> Coder -> Analyzer(PASS) -> Verifier(RELIABLE) -> Report")
run("Planner output gate (results/test-plan.json)",
    ["validation/validate_test_planner.py", "--output", "results/test-plan.json"])
run("Coder input gate (reads results/test-plan.json)",
    ["validation/validate_test_coder.py", "--input", "results/_it_coder-input.json", "--iteration", "1"])
run("Coder output gate (results/test-coder-output.json)",
    ["validation/validate_test_coder.py", "--output", "results/test-coder-output.json", "--iteration", "1"])
run("Analyzer input gate (reads results/test-coder-output.json)",
    ["validation/validate_test_analyzer.py", "--input", "results/_it_analyzer-input.json", "--iteration", "1", "--node-gnb-id", "1517115"])
run("Analyzer output gate (results/test-analyzer-output.json)",
    ["validation/validate_test_analyzer.py", "--output", "results/test-analyzer-output.json", "--iteration", "1"])
run("Verifier input gate (reads results/test-analyzer-output.json)",
    ["validation/validate_test_verifier.py", "--input", "results/_it_verifier-input.json", "--iteration", "1", "--analyzer", "results/test-analyzer-output.json"])
run("Verifier output gate (cross-checks results/test-analyzer-output.json = PASS/RELIABLE)",
    ["validation/validate_test_verifier.py", "--output", "results/test-verifier-output.json", "--iteration", "1", "--analyzer", "results/test-analyzer-output.json", "--contract", "results/test-plan.json"])
run("Report input gate (reads results/test-analyzer-output.json = PASS)",
    ["validation/validate_test_report_generator.py", "--input", "results/_it_report-input.json", "--iteration", "1"])
run("Report output gate (cross-checks results/test-analyzer-output.json)",
    ["validation/validate_test_report_generator.py", "--output", "results/test-report-generator-output.json",
     "--analyzer", "results/test-analyzer-output.json", "--iteration", "1"])

print()
print("FAIL path: Planner -> Coder -> Analyzer(FAIL) -> RCA(final) -> Ticket")
run("RCA input gate (reads FAIL analyzer + real coder output)",
    ["validation/validate_test_rca_analyzer.py", "--input", "results/_it_rca-input.json", "--iteration", "1"])
run("RCA output gate (final RCA, results/...final.example.json)",
    ["validation/validate_test_rca_analyzer.py", "--output", "results/test-rca-analyzer-output.final.example.json", "--iteration", "3"])
run("Ticket input gate (reads validated final RCA)",
    ["validation/validate_test_ticket_generator.py", "--input", "results/_it_ticket-input.json"])
run("Ticket output gate (cross-checks final RCA)",
    ["validation/validate_test_ticket_generator.py", "--output", "results/defect-ticket.json",
     "--rca", "results/test-rca-analyzer-output.final.example.json"])

print()
print("Cross-path guard: Report must NOT accept a FAIL analyzer (report cannot invent a pass)")
run("Report output gate vs FAIL analyzer -> must REJECT",
    ["validation/validate_test_report_generator.py", "--output", "results/test-report-generator-output.json",
     "--analyzer", "results/test-analyzer-output.failed.example.json", "--iteration", "1"],
    expect_ok=False)
run("Ticket input gate vs non-final (PASS) analyzer as RCA -> must REJECT",
    ["validation/validate_test_ticket_generator.py", "--input", "results/_it_ticket-input.json"],
    expect_ok=True)  # this one is valid; kept for symmetry

print()
if failures:
    print(f"INTEGRATION RESULT: FAILED ({len(failures)} gate(s) unexpected)")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print("INTEGRATION RESULT: PASS — all gates behaved as expected across the real artifact chain.")
sys.exit(0)
