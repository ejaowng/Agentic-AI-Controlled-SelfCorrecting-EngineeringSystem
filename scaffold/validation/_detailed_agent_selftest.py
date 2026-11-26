#!/usr/bin/env python3
"""
DETAILED 6-agent input/output self-test.

Unlike _rule_coverage_check.py (which prints one PASS/FAIL line per case), this prints the ACTUAL
validator output for every case — the VALID/REJECT verdict AND the violation reason(s) — so you can
read exactly what each input/output gate checked and why it accepted/rejected.

For each of the 6 agents it runs, per gate (INPUT then OUTPUT):
  * POSITIVE case: the unmodified .example fixture   -> expect ACCEPT, prints the validator output.
  * NEGATIVE case: the fixture with ONE field mutated -> expect REJECT, prints the REJECT reason.

Self-contained + portable (temp copies; no live node). Exit 0 iff every case matched expectation.

Usage:
  python3 validation/_detailed_agent_selftest.py                 # all agents
  python3 validation/_detailed_agent_selftest.py --agent analyzer # one agent
"""
from __future__ import annotations
import argparse, copy, json, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
MISSION = HERE.parent
VAL = HERE
RES = MISSION / "results"
PY = sys.executable
TMP = Path(tempfile.mkdtemp(prefix="detailed_selftest_"))
mismatches: list[str] = []


def load(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def write(obj: dict, name: str) -> Path:
    p = TMP / name
    p.write_text(json.dumps(obj, indent=2))
    return p


def run(args: list[str]) -> tuple[int, str]:
    proc = subprocess.run([PY, *args], cwd=MISSION, capture_output=True, text=True)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def mutate(obj: dict, path: list, value) -> dict:
    o = copy.deepcopy(obj)
    ref = o
    for k in path[:-1]:
        ref = ref[k]
    ref[path[-1]] = value
    return o


def show(agent: str, gate: str, kind: str, expect_accept: bool, argv: list[str], note: str = ""):
    code, out = run(argv)
    accepted = code == 0
    matched = accepted == expect_accept
    verdict = "ACCEPT" if accepted else "REJECT"
    want = "ACCEPT" if expect_accept else "REJECT"
    flag = "OK" if matched else "MISMATCH"
    print(f"\n  --- {agent} {gate} [{kind}] --- expect {want}, got {verdict}  [{flag}]")
    if note:
        print(f"      mutation: {note}")
    # indent the validator's own output so the reason is visible
    for line in out.splitlines():
        if line.strip():
            print(f"      | {line}")
    if not matched:
        mismatches.append(f"{agent} {gate} [{kind}]")


# --------------------------------------------------------------------------- #
def do_planner():
    print("\n" + "=" * 78 + "\nAGENT 1 — TEST PLANNER\n" + "=" * 78)
    vin = "validation/test-planner-input.json"
    show("planner", "INPUT", "positive", True, ["validation/validate_test_planner.py", "--input", vin])
    # negative input: dependency link not established
    d = load(VAL / "test-planner-input.json")
    d["dependency_chain"]["required_evidence"]["established"] = False
    p = write(d, "planner_in_bad.json")
    show("planner", "INPUT", "negative", False,
         ["validation/validate_test_planner.py", "--input", str(p)],
         "dependency_chain.required_evidence.established = false")

    vout = "validation/test-planner-output.example.json"
    show("planner", "OUTPUT", "positive", True, ["validation/validate_test_planner.py", "--output", vout])
    d = load(VAL / "test-planner-output.example.json")
    d["mo_dependencies"][0]["check_and_create_step_id"] = "9.9"  # non-existent step
    p = write(d, "planner_out_bad.json")
    show("planner", "OUTPUT", "negative", False,
         ["validation/validate_test_planner.py", "--output", str(p)],
         "mo_dependencies[0].check_and_create_step_id -> non-existent '9.9'")


def do_coder():
    print("\n" + "=" * 78 + "\nAGENT 2 — TEST CODER\n" + "=" * 78)
    vin = "validation/test-coder-input.example.json"
    show("coder", "INPUT", "positive", True, ["validation/validate_test_coder.py", "--input", vin, "--iteration", "1"])
    d = load(VAL / "test-coder-input.example.json")
    d["environment_probe"]["node_reachable"] = False
    p = write(d, "coder_in_bad.json")
    show("coder", "INPUT", "negative", False,
         ["validation/validate_test_coder.py", "--input", str(p), "--iteration", "1"],
         "environment_probe.node_reachable = false")

    vout = "validation/test-coder-output.example.json"
    show("coder", "OUTPUT", "positive", True, ["validation/validate_test_coder.py", "--output", vout, "--iteration", "1"])
    d = load(VAL / "test-coder-output.example.json")
    # break: an environment change missing after-state
    d["environment_changes"][0]["after"] = ""
    p = write(d, "coder_out_bad.json")
    show("coder", "OUTPUT", "negative", False,
         ["validation/validate_test_coder.py", "--output", str(p), "--iteration", "1"],
         "environment_changes[0].after = '' (missing after-state)")


def do_analyzer():
    print("\n" + "=" * 78 + "\nAGENT 3 — TEST ANALYZER\n" + "=" * 78)
    vin = "validation/test-analyzer-input.example.json"
    show("analyzer", "INPUT", "positive", True,
         ["validation/validate_test_analyzer.py", "--input", vin, "--iteration", "1", "--node-gnb-id", "1517115"])
    d = load(VAL / "test-analyzer-input.example.json")
    d["traffic"]["ran"] = False
    p = write(d, "analyzer_in_bad.json")
    show("analyzer", "INPUT", "negative", False,
         ["validation/validate_test_analyzer.py", "--input", str(p), "--iteration", "1", "--node-gnb-id", "1517115"],
         "traffic.ran = false (verdict about SCell-during-traffic is meaningless)")

    vout = "validation/test-analyzer-output.example.json"
    show("analyzer", "OUTPUT", "positive", True, ["validation/validate_test_analyzer.py", "--output", vout, "--iteration", "1"])
    d = load(VAL / "test-analyzer-output.example.json")
    # No evidence -> No PASS: strip evidence from a satisfied mandatory claim
    d["claims"][0]["evidence"] = []
    p = write(d, "analyzer_out_bad.json")
    show("analyzer", "OUTPUT", "negative", False,
         ["validation/validate_test_analyzer.py", "--output", str(p), "--iteration", "1"],
         "claims[0].evidence = [] on a satisfied mandatory claim (No evidence -> No PASS)")


def do_report():
    print("\n" + "=" * 78 + "\nAGENT 4 — TEST REPORT GENERATOR\n" + "=" * 78)
    vin = "validation/test-report-generator-input.example.json"
    show("report", "INPUT", "positive", True, ["validation/validate_test_report_generator.py", "--input", vin, "--iteration", "1"])
    d = load(VAL / "test-report-generator-input.example.json")
    d["analyzer_output"]["verdict"] = "FAIL"
    p = write(d, "report_in_bad.json")
    show("report", "INPUT", "negative", False,
         ["validation/validate_test_report_generator.py", "--input", str(p), "--iteration", "1"],
         "analyzer_output.verdict = FAIL (report only runs on PASS)")

    vout = "validation/test-report-generator-output.example.json"
    an = "validation/test-analyzer-output.example.json"
    show("report", "OUTPUT", "positive", True,
         ["validation/validate_test_report_generator.py", "--output", vout, "--analyzer", an, "--iteration", "1"])
    d = load(VAL / "test-report-generator-output.example.json")
    d["evidence"].append({"source": "FABRICATED.log", "location": "t", "observation": "not in analyzer"})
    p = write(d, "report_out_bad.json")
    show("report", "OUTPUT", "negative", False,
         ["validation/validate_test_report_generator.py", "--output", str(p), "--analyzer", an, "--iteration", "1"],
         "evidence[] gains a record absent from the analyzer output (fabricated evidence)")


def do_rca():
    print("\n" + "=" * 78 + "\nAGENT 5 — TEST RCA ANALYZER\n" + "=" * 78)
    vin = "validation/test-rca-analyzer-input.example.json"
    show("rca", "INPUT", "positive", True, ["validation/validate_test_rca_analyzer.py", "--input", vin, "--iteration", "1"])
    d = load(VAL / "test-rca-analyzer-input.example.json")
    d["environment_state"]["source"] = "snapshot"
    p = write(d, "rca_in_bad.json")
    show("rca", "INPUT", "negative", False,
         ["validation/validate_test_rca_analyzer.py", "--input", str(p), "--iteration", "1"],
         "environment_state.source = 'snapshot' (must be live, never a snapshot)")

    vout = "validation/test-rca-analyzer-output.example.json"
    show("rca", "OUTPUT", "positive", True, ["validation/validate_test_rca_analyzer.py", "--output", vout, "--iteration", "1"])
    # Rule 4: FEATURE_BUG requires >=1 CONFIRMED root-cause evidence record. Use the final RCA fixture
    # (already STOP/FEATURE_BUG-shaped, iteration 3) and downgrade its root-cause evidence to OBSERVED.
    rca_final = RES / "test-rca-analyzer-output.final.example.json"
    d = load(rca_final)
    for e in d.get("root_cause", {}).get("evidence", []):
        e["category"] = "OBSERVED"  # no longer CONFIRMED
    p = write(d, "rca_out_bad.json")
    show("rca", "OUTPUT", "negative", False,
         ["validation/validate_test_rca_analyzer.py", "--output", str(p), "--iteration", "3"],
         "FEATURE_BUG final RCA with root_cause.evidence[*].category downgraded CONFIRMED -> OBSERVED (violates Rule 4)")


def do_ticket():
    print("\n" + "=" * 78 + "\nAGENT 6 — TEST TICKET GENERATOR\n" + "=" * 78)
    vin = "validation/test-ticket-generator-input.example.json"
    show("ticket", "INPUT", "positive", True, ["validation/validate_test_ticket_generator.py", "--input", vin])
    d = load(VAL / "test-ticket-generator-input.example.json")
    d["rca_output"]["status"] = "CONTINUE"
    p = write(d, "ticket_in_bad.json")
    show("ticket", "INPUT", "negative", False,
         ["validation/validate_test_ticket_generator.py", "--input", str(p)],
         "rca_output.status = CONTINUE (ticket needs a final RCA, status=STOP)")

    vout = "validation/test-ticket-generator-output.example.json"
    rca = "results/test-rca-analyzer-output.final.example.json"
    show("ticket", "OUTPUT", "positive", True,
         ["validation/validate_test_ticket_generator.py", "--output", vout, "--rca", rca])
    d = load(VAL / "test-ticket-generator-output.example.json")
    tk = d.get("ticket", d)
    tk["confidence"] = 0.99  # exceed RCA root-cause confidence
    p = write(d, "ticket_out_bad.json")
    show("ticket", "OUTPUT", "negative", False,
         ["validation/validate_test_ticket_generator.py", "--output", str(p), "--rca", rca],
         "ticket.confidence = 0.99 (exceeds the RCA root-cause confidence)")


AGENTS = {"planner": do_planner, "coder": do_coder, "analyzer": do_analyzer,
          "report": do_report, "rca": do_rca, "ticket": do_ticket}


def main() -> int:
    ap = argparse.ArgumentParser(description="Detailed 6-agent input/output self-test with validator output.")
    ap.add_argument("--agent", choices=list(AGENTS), help="Run only one agent.")
    args = ap.parse_args()
    for name, fn in AGENTS.items():
        if args.agent and name != args.agent:
            continue
        fn()
    print("\n" + "=" * 78)
    if mismatches:
        print(f"DETAILED SELF-TEST RESULT: FAIL — {len(mismatches)} mismatch(es): {mismatches}")
        return 1
    print("DETAILED SELF-TEST RESULT: PASS — every agent input/output gate accepted the good "
          "fixture and rejected the mutated one, with the reason shown above.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
