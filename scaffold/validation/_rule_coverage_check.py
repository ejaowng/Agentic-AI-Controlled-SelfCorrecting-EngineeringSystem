#!/usr/bin/env python3
"""
Rule-coverage check for the 6-agent validation framework.

WHY THIS EXISTS
---------------
Running the workflow exercises only ONE iteration on the PASS path, so it triggers the
"accept" branch of a handful of rules and never triggers a single rejection. A validator
that says PASS on good input proves nothing about whether it correctly REJECTS bad input.

This script verifies each hard-coded SEMANTIC / ENGINEERING rule the way a validator must be
tested: with BOTH a positive and a negative case per rule.

  * Positive case: the unmodified .example.json fixture -> expect ACCEPT (exit 0).
  * Negative case: a copy of that fixture with EXACTLY the one field the rule guards
                   mutated to violate it -> expect REJECT (exit 1), and (optionally) the
                   expected message fragment must appear in the output.

It is SELF-CONTAINED and PORTABLE: it only uses the validation/*.example.json fixtures
(and the two results/*.example.json failure/final fixtures the FAIL path needs), staging
every mutated instance under a temp dir. It does not touch results/ and needs no live node.

USAGE
-----
  python3 validation/_rule_coverage_check.py            # run all, summary + per-rule PASS/FAIL
  python3 validation/_rule_coverage_check.py --verbose  # also print validator output on mismatch
  python3 validation/_rule_coverage_check.py --agent analyzer   # filter to one agent

Exit codes: 0 = every rule behaved as expected (both cases), 1 = at least one rule did not.
"""
from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent          # validation/
MISSION = HERE.parent                            # mission dir
VAL = HERE
RES = MISSION / "results"
PY = sys.executable

# Fixtures (portable: the .example.json set + the two staged FAIL/final fixtures).
FIX = {
    "planner_in":   VAL / "test-planner-input.json",
    "planner_out":  VAL / "test-planner-output.example.json",
    "coder_in":     VAL / "test-coder-input.example.json",
    "coder_out":    VAL / "test-coder-output.example.json",
    "analyzer_in":  VAL / "test-analyzer-input.example.json",
    "analyzer_out": VAL / "test-analyzer-output.example.json",
    "report_in":    VAL / "test-report-generator-input.example.json",
    "report_out":   VAL / "test-report-generator-output.example.json",
    "rca_in":       VAL / "test-rca-analyzer-input.example.json",
    "rca_out":      VAL / "test-rca-analyzer-output.example.json",
    "ticket_in":    VAL / "test-ticket-generator-input.example.json",
    "ticket_out":   VAL / "test-ticket-generator-output.example.json",
    # staged fixtures used by the FAIL path
    "analyzer_fail": RES / "test-analyzer-output.failed.example.json",
    "rca_final":     RES / "test-rca-analyzer-output.final.example.json",
}

TMP = Path(tempfile.mkdtemp(prefix="rulecov_"))

results: list[dict] = []  # one dict per case with full metadata


def _load(key: str) -> dict:
    return json.loads(FIX[key].read_text(encoding="utf-8"))


def _write(obj: dict, name: str) -> Path:
    p = TMP / name
    p.write_text(json.dumps(obj, indent=2), encoding="utf-8")
    return p


def _run(args: list[str]) -> tuple[int, str]:
    """Run a validator from the MISSION dir so relative paths resolve. Return (exit, output)."""
    proc = subprocess.run([PY, *args], cwd=MISSION, capture_output=True, text=True)
    return proc.returncode, proc.stdout + proc.stderr


def check(agent: str, rule: str, argv: list[str], expect_accept: bool,
          expect_msg: str | None, verbose: bool, mutation: str = "-") -> None:
    """Run one case; record full metadata about the verdict vs expectation."""
    code, out = _run(argv)
    accepted = (code == 0)
    ok = (accepted == expect_accept)
    msg_found = None
    if expect_msg and not expect_accept:
        msg_found = expect_msg in out
        if ok:
            ok = msg_found  # an expected rejection must also carry the right message
    results.append({
        "agent": agent,
        "rule": rule,
        "ok": ok,
        "mutation": mutation,
        "argv": argv,
        "expect": "ACCEPT" if expect_accept else "REJECT",
        "actual": "ACCEPT" if accepted else "REJECT",
        "exit": code,
        "expect_msg": expect_msg,
        "msg_found": msg_found,
        "output": out.strip(),
        "verbose": verbose,
    })


# --------------------------------------------------------------------------- #
# PLANNER
# --------------------------------------------------------------------------- #
def planner_cases(verbose: bool) -> None:
    A = "planner"
    vin = ["validation/validate_test_planner.py", "--input"]
    vout = ["validation/validate_test_planner.py", "--output"]

    # Positive baselines
    check(A, "POSITIVE input", vin + [str(FIX["planner_in"])], True, None, verbose)
    check(A, "POSITIVE output", vout + [str(FIX["planner_out"])], True, None, verbose)

    # INPUT: snapshot must be reference_only
    d = _load("planner_in"); d["network_snapshots"][0]["reference_only"] = False
    check(A, "input: snapshot not reference_only", vin + [str(_write(d, "pl_in_snap.json"))],
          False, "must be reference_only=true", verbose, mutation='network_snapshots[0].reference_only = False')

    # INPUT: dependency chain link not established
    d = _load("planner_in"); d["dependency_chain"]["required_traffic"]["established"] = False
    check(A, "input: dependency link not established", vin + [str(_write(d, "pl_in_chain.json"))],
          False, "is not established", verbose, mutation='dependency_chain.required_traffic.established = False')

    # OUTPUT: MO dependency references a non-existent check-and-create step
    d = _load("planner_out"); d["mo_dependencies"][0]["check_and_create_step_id"] = "9.9"
    check(A, "output: MO check-and-create step missing", vout + [str(_write(d, "pl_out_mo.json"))],
          False, "does not exist in test_steps", verbose, mutation='mo_dependencies[0].check_and_create_step_id = "9.9" (no such step)')

    # OUTPUT: step missing expected_result
    d = _load("planner_out"); d["test_steps"][0]["expected_result"] = ""
    check(A, "output: step missing expected_result", vout + [str(_write(d, "pl_out_exp.json"))],
          False, "missing expected_result", verbose, mutation='test_steps[0].expected_result = ""')

    # OUTPUT: step missing evidence
    d = _load("planner_out"); d["test_steps"][0]["evidence"] = ""
    check(A, "output: step missing evidence", vout + [str(_write(d, "pl_out_ev.json"))],
          False, "missing evidence", verbose, mutation='test_steps[0].evidence = ""')

    # OUTPUT: pass criterion missing evidence_source
    d = _load("planner_out"); d["pass_criteria"][0]["evidence_source"] = ""
    check(A, "output: pass criterion missing evidence_source", vout + [str(_write(d, "pl_out_pc.json"))],
          False, "missing evidence_source", verbose, mutation='pass_criteria[0].evidence_source = ""')

    # OUTPUT: snapshot rule — reference_only value but no live_check step.
    d = _load("planner_out")
    for nc in d["network_configuration"]:
        nc["source"] = "snapshot"; nc["reference_only"] = True
    # remove any live-read action tokens so no step counts as a live check
    for s in d["test_steps"]:
        s["action"] = s.get("action", "").replace("lt all", "enumerate").replace("get ", "read ")
    check(A, "output: reference_only w/o live_check", vout + [str(_write(d, "pl_out_snaplive.json"))],
          False, "snapshot rule", verbose, mutation='all network_configuration set reference_only w/ no live-read step')


# --------------------------------------------------------------------------- #
# CODER
# --------------------------------------------------------------------------- #
def coder_cases(verbose: bool) -> None:
    A = "coder"
    vin = ["validation/validate_test_coder.py", "--input", ]
    vout = ["validation/validate_test_coder.py", "--output"]
    it = ["--iteration", "1"]

    check(A, "POSITIVE input", vin + [str(FIX["coder_in"])] + it, True, None, verbose)
    check(A, "POSITIVE output", vout + [str(FIX["coder_out"])] + it, True, None, verbose)

    # INPUT: an environment probe is not reachable
    d = _load("coder_in"); d["environment_probe"]["node_reachable"] = False
    check(A, "input: probe not reachable", vin + [str(_write(d, "cd_in_probe.json"))] + it,
          False, "must NOT modify the environment", verbose, mutation='environment_probe.node_reachable = False')

    # INPUT: aggregate environment_valid inconsistent with a false probe
    d = _load("coder_in"); d["environment_probe"]["ue_available"] = False
    check(A, "input: environment_valid inconsistent", vin + [str(_write(d, "cd_in_incons.json"))] + it,
          False, "inconsistent", verbose, mutation='environment_probe.ue_available = False (aggregate still true)')

    # INPUT: plan iteration != current iteration
    d = _load("coder_in"); d["test_plan"]["iteration"] = 2
    check(A, "input: plan iteration mismatch", vin + [str(_write(d, "cd_in_iter.json"))] + it,
          False, "is not from the current iteration", verbose, mutation='test_plan.iteration = 2 (current = 1)')

    # OUTPUT: executed step with no matching evidence entry
    d = _load("coder_out"); d["execution"]["steps"][0]["evidence_ref"] = "ev-nope"
    check(A, "output: executed step missing evidence", vout + [str(_write(d, "cd_out_ev.json"))] + it,
          False, "no matching", verbose, mutation='steps[0].evidence_ref = "ev-nope" (no matching evidence)')

    # OUTPUT: environment change missing before-state
    d = _load("coder_out"); d["environment_changes"][0]["before"] = ""
    check(A, "output: env change missing before", vout + [str(_write(d, "cd_out_before.json"))] + it,
          False, "missing before-state", verbose, mutation='environment_changes[0].before = ""')

    # OUTPUT: environment change missing after-state
    d = _load("coder_out"); d["environment_changes"][0]["after"] = ""
    check(A, "output: env change missing after", vout + [str(_write(d, "cd_out_after.json"))] + it,
          False, "missing after-state", verbose, mutation='environment_changes[0].after = ""')

    # OUTPUT: no log generated
    d = _load("coder_out")
    for l in d["logs"]:
        l["generated"] = False
    check(A, "output: no log generated", vout + [str(_write(d, "cd_out_nolog.json"))] + it,
          False, "no log file was generated", verbose, mutation='logs[*].generated = False')

    # OUTPUT: generated log path does not exist on disk
    d = _load("coder_out"); d["logs"][0]["path"] = "validation/does_not_exist.log"
    check(A, "output: generated log missing on disk", vout + [str(_write(d, "cd_out_logmiss.json"))] + it,
          False, "does not exist on disk", verbose, mutation='logs[0].path -> nonexistent file')

    # OUTPUT: artifact path does not exist
    d = _load("coder_out"); d["artifacts"][0]["path"] = "validation/nope.py"
    check(A, "output: artifact path missing", vout + [str(_write(d, "cd_out_art.json"))] + it,
          False, "does not exist on disk", verbose, mutation='artifacts[0].path -> nonexistent file')

    # OUTPUT: SUCCESS but executed=false (contradiction)
    d = _load("coder_out"); d["execution"]["steps"][0]["executed"] = False
    check(A, "output: SUCCESS w/ executed=false", vout + [str(_write(d, "cd_out_contra.json"))] + it,
          False, "executed is not true", verbose, mutation='steps[0].executed = False while execution_status=SUCCESS')


# --------------------------------------------------------------------------- #
# ANALYZER
# --------------------------------------------------------------------------- #
def analyzer_cases(verbose: bool) -> None:
    A = "analyzer"
    vin = ["validation/validate_test_analyzer.py", "--input"]
    vout = ["validation/validate_test_analyzer.py", "--output"]
    it = ["--iteration", "1"]
    node = ["--node-gnb-id", "1517115"]

    check(A, "POSITIVE input", vin + [str(FIX["analyzer_in"])] + it + node, True, None, verbose)
    check(A, "POSITIVE output", vout + [str(FIX["analyzer_out"])] + it, True, None, verbose)

    # INPUT: wrong node gnb id
    check(A, "input: wrong node id", vin + [str(FIX["analyzer_in"])] + it + ["--node-gnb-id", "9999999"],
          False, "different node", verbose, mutation='--node-gnb-id 9999999 (fixture node = 1517115)')

    # INPUT: time window does not cover traffic
    d = _load("analyzer_in"); d["log"]["time_window"]["covers_traffic"] = False
    check(A, "input: window doesn't cover traffic", vin + [str(_write(d, "an_in_win.json"))] + it + node,
          False, "covers_traffic is not true", verbose, mutation='log.time_window.covers_traffic = False')

    # INPUT: traffic did not run
    d = _load("analyzer_in"); d["traffic"]["ran"] = False
    check(A, "input: traffic did not run", vin + [str(_write(d, "an_in_traffic.json"))] + it + node,
          False, "traffic.ran is not true", verbose, mutation='traffic.ran = False')

    # INPUT: a required test condition not established
    d = _load("analyzer_in"); d["test_conditions"][0]["established"] = False
    check(A, "input: condition not established", vin + [str(_write(d, "an_in_cond.json"))] + it + node,
          False, "not established", verbose, mutation='test_conditions[0].established = False')

    # OUTPUT: No evidence -> No PASS
    d = _load("analyzer_out"); d["claims"][0]["evidence"] = []
    check(A, "output: No evidence -> No PASS", vout + [str(_write(d, "an_out_noev.json"))] + it,
          False, "No evidence -> No PASS", verbose, mutation='claims[0].evidence = []')

    # OUTPUT: status/verdict inconsistency
    d = _load("analyzer_out"); d["verdict"] = "FAIL"
    check(A, "output: status/verdict inconsistent", vout + [str(_write(d, "an_out_incons.json"))] + it,
          False, "inconsistent with verdict", verbose, mutation='verdict = "FAIL" while status = "PASS"')

    # OUTPUT: HIGH confidence but a claim lacks evidence
    d = _load("analyzer_out"); d["claims"][1]["evidence"] = []
    check(A, "output: HIGH confidence w/o evidence", vout + [str(_write(d, "an_out_high.json"))] + it,
          False, "confidence.level=HIGH", verbose, mutation='claims[1].evidence = [] while confidence=HIGH')


# --------------------------------------------------------------------------- #
# REPORT GENERATOR
# --------------------------------------------------------------------------- #
def report_cases(verbose: bool) -> None:
    A = "report"
    vin = ["validation/validate_test_report_generator.py", "--input"]
    vout = ["validation/validate_test_report_generator.py", "--output"]
    it = ["--iteration", "1"]
    an = ["--analyzer", str(FIX["analyzer_out"])]

    check(A, "POSITIVE input", vin + [str(FIX["report_in"])] + it, True, None, verbose)
    check(A, "POSITIVE output", vout + [str(FIX["report_out"])] + an + it, True, None, verbose)

    # INPUT: analyzer verdict not PASS -> point at the FAIL analyzer
    d = _load("report_in"); d["analyzer_output"]["path"] = "results/test-analyzer-output.failed.example.json"
    check(A, "input: analyzer not PASS", vin + [str(_write(d, "rp_in_fail.json"))] + it,
          False, "not PASS", verbose, mutation='analyzer_output.path -> FAIL analyzer fixture')

    # INPUT: pass criterion references a non-existent analyzer claim
    d = _load("report_in"); d["pass_criteria"][0]["analyzer_claim"] = "totally different claim text"
    check(A, "input: pass criterion not a real claim", vin + [str(_write(d, "rp_in_pc.json"))] + it,
          False, "does not exist in the analyzer output", verbose, mutation='pass_criteria[0].analyzer_claim -> text not in analyzer')

    # OUTPUT: fabricated evidence not in analyzer
    d = _load("report_out")
    d["evidence"].append({"source": "FABRICATED.log", "location": "nowhere", "observation": "made up"})
    check(A, "output: fabricated evidence", vout + [str(_write(d, "rp_out_fab.json"))] + an + it,
          False, "report cannot fabricate evidence", verbose, mutation='append evidence record absent from analyzer')

    # OUTPUT: report PASS but analyzer FAIL (cross-check against the FAIL analyzer)
    check(A, "output: report PASS vs analyzer FAIL",
          vout + [str(FIX["report_out"])] + ["--analyzer", "results/test-analyzer-output.failed.example.json"] + it,
          False, "must not invent a successful result", verbose, mutation='--analyzer -> FAIL analyzer (report says PASS)')

    # OUTPUT: no --analyzer supplied -> cannot cross-check -> REJECT
    check(A, "output: missing --analyzer cross-check", vout + [str(FIX["report_out"])] + it,
          False, "cross-check", verbose, mutation='omit --analyzer argument')


# --------------------------------------------------------------------------- #
# RCA ANALYZER
# --------------------------------------------------------------------------- #
def rca_cases(verbose: bool) -> None:
    A = "rca"
    vin = ["validation/validate_test_rca_analyzer.py", "--input"]
    vout = ["validation/validate_test_rca_analyzer.py", "--output"]
    it1 = ["--iteration", "1"]
    it3 = ["--iteration", "3"]

    check(A, "POSITIVE input", vin + [str(FIX["rca_in"])] + it1, True, None, verbose)
    check(A, "POSITIVE output (CONTINUE/FIXABLE)", vout + [str(FIX["rca_out"])] + it1, True, None, verbose)
    check(A, "POSITIVE output (STOP/FEATURE_BUG final)", vout + [str(FIX["rca_final"])] + it3, True, None, verbose)

    # INPUT: analyzer_result is not a failure
    d = _load("rca_in"); d["analyzer_result"]["status"] = "PASS"; d["analyzer_result"]["verdict"] = "PASS"
    check(A, "input: not a failure", vin + [str(_write(d, "rc_in_nofail.json"))] + it1,
          False, "must not run on a non-failure", verbose, mutation='analyzer_result.status/verdict = PASS/PASS')

    # INPUT: environment_state.source == snapshot
    d = _load("rca_in"); d["environment_state"]["source"] = "snapshot"
    check(A, "input: env state from snapshot", vin + [str(_write(d, "rc_in_snap.json"))] + it1,
          False, "must not be 'snapshot'", verbose, mutation='environment_state.source = "snapshot"')

    # Rule 1/2: HIGH root cause with only INFERRED/UNKNOWN evidence
    d = _load("rca_out")
    for e in d["root_cause"]["evidence"]:
        e["category"] = "INFERRED"
    check(A, "output Rule 1/2: HIGH RC on weak evidence", vout + [str(_write(d, "rc_out_weak.json"))] + it1,
          False, "Rule", verbose, mutation='root_cause.evidence[*].category = INFERRED')

    # Rule 2c: HIGH root cause confirmed_hypothesis_id points at a non-existent hypothesis
    d = _load("rca_out"); d["root_cause"]["confirmed_hypothesis_id"] = "H99"
    check(A, "output Rule 2: bad confirmed_hypothesis_id", vout + [str(_write(d, "rc_out_badid.json"))] + it1,
          False, "not an existing hypothesis", verbose, mutation='root_cause.confirmed_hypothesis_id = "H99"')

    # Rule 3: fix suggestion references neither failure nor a hypothesis
    d = _load("rca_out"); d["fix_suggestions"][0]["references"] = "banana"
    check(A, "output Rule 3: bad fix reference", vout + [str(_write(d, "rc_out_fix.json"))] + it1,
          False, "Rule 3", verbose, mutation='fix_suggestions[0].references = "banana"')

    # Rule 4: FEATURE_BUG without a CONFIRMED root-cause evidence record
    d = _load("rca_final")
    for e in d["root_cause"]["evidence"]:
        e["category"] = "OBSERVED"   # not CONFIRMED
    check(A, "output Rule 4: FEATURE_BUG w/o CONFIRMED", vout + [str(_write(d, "rc_out_fb.json"))] + it3,
          False, "Rule 4", verbose, mutation='root_cause.evidence[*].category = OBSERVED (not CONFIRMED)')

    # Rule 5: STOP with no final report and no terminal_reason
    d = _load("rca_final"); d.pop("final_rca_report", None); d.pop("terminal_reason", None)
    check(A, "output Rule 5: STOP w/o report/reason", vout + [str(_write(d, "rc_out_stop.json"))] + it3,
          False, "Rule 5", verbose, mutation='remove final_rca_report and terminal_reason')

    # CONTINUE + FIXABLE but no fix suggestions
    d = _load("rca_out"); d["fix_suggestions"] = []
    check(A, "output: CONTINUE/FIXABLE w/o fix", vout + [str(_write(d, "rc_out_nofix.json"))] + it1,
          False, "no fix_suggestions", verbose, mutation='fix_suggestions = []')


# --------------------------------------------------------------------------- #
# TICKET GENERATOR
# --------------------------------------------------------------------------- #
def ticket_cases(verbose: bool) -> None:
    A = "ticket"
    vin = ["validation/validate_test_ticket_generator.py", "--input"]
    vout = ["validation/validate_test_ticket_generator.py", "--output"]
    rca = ["--rca", str(FIX["rca_final"])]

    check(A, "POSITIVE input", vin + [str(FIX["ticket_in"])], True, None, verbose)
    check(A, "POSITIVE output", vout + [str(FIX["ticket_out"])] + rca, True, None, verbose)

    # INPUT: RCA status not STOP -> point at the CONTINUE (non-final) RCA example
    d = _load("ticket_in"); d["rca_output"]["path"] = "validation/test-rca-analyzer-output.example.json"
    check(A, "input: RCA not final (STOP)", vin + [str(_write(d, "tk_in_notstop.json"))],
          False, "not a final RCA", verbose, mutation='rca_output.path -> non-final (CONTINUE) RCA')

    # OUTPUT: ticket evidence not present in the RCA
    d = _load("ticket_out")
    d["ticket"]["evidence"].append({"source": "FAKE.log", "location": "nowhere", "observation": "invented"})
    check(A, "output: fabricated evidence", vout + [str(_write(d, "tk_out_fab.json"))] + rca,
          False, "cannot introduce evidence not in the RCA", verbose, mutation='append evidence record absent from analyzer')

    # OUTPUT: severity mismatch vs RCA
    d = _load("ticket_out"); d["ticket"]["severity"] = "MINOR"
    check(A, "output: severity mismatch", vout + [str(_write(d, "tk_out_sev.json"))] + rca,
          False, "!= RCA severity", verbose, mutation='ticket.severity = "MINOR" (RCA = MAJOR)')

    # OUTPUT: confidence higher than RCA (RCA is HIGH; there is no higher, so lower the RCA side)
    # Instead: make the RCA root-cause confidence MEDIUM via a temp RCA, ticket stays HIGH.
    rca_obj = _load("rca_final"); rca_obj["root_cause"]["confidence"] = "MEDIUM"
    tmp_rca = _write(rca_obj, "tk_rca_medium.json")
    check(A, "output: confidence exceeds RCA",
          vout + [str(FIX["ticket_out"]), "--rca", str(tmp_rca)],
          False, "higher than the RCA", verbose, mutation='RCA root_cause.confidence = MEDIUM, ticket = HIGH')

    # OUTPUT: no --rca supplied -> cannot cross-check -> REJECT
    check(A, "output: missing --rca cross-check", vout + [str(FIX["ticket_out"])],
          False, "ticket must not introduce information", verbose, mutation='omit --rca argument')


AGENTS = {
    "planner": planner_cases,
    "coder": coder_cases,
    "analyzer": analyzer_cases,
    "report": report_cases,
    "rca": rca_cases,
    "ticket": ticket_cases,
}


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify the hard-coded semantic rules of every validator.")
    ap.add_argument("--agent", choices=sorted(AGENTS), help="Run only one agent's rules.")
    ap.add_argument("--verbose", action="store_true", help="Print validator output on mismatch.")
    ap.add_argument("--detail", action="store_true",
                    help="Print full detail for EVERY case (command, mutation, expected/actual, output).")
    args = ap.parse_args()

    # Fixture sanity: everything we depend on must exist.
    missing = [k for k, p in FIX.items() if not p.exists()]
    if missing:
        print("Cannot run — missing fixtures (is this a full mission dir?):")
        for k in missing:
            print(f"  - {k}: {FIX[k]}")
        return 2

    todo = [args.agent] if args.agent else list(AGENTS)
    for name in todo:
        AGENTS[name](args.verbose or args.detail)

    def _relargv(argv: list[str]) -> str:
        # strip the leading interpreter path for readability
        return "python3 " + " ".join(argv)

    print("=" * 78)
    print("RULE-COVERAGE CHECK")
    print(f"  mission : {MISSION.name}")
    print(f"  fixtures: {VAL}")
    print(f"  staged  : {TMP}")
    print("  method  : each rule has a POSITIVE case (unmodified fixture -> accept) and a")
    print("            NEGATIVE case (one field mutated to violate the rule -> reject +")
    print("            expected message). A case passes only if the actual verdict matches.")
    print("=" * 78)
    print()

    by_agent: dict[str, list] = {}
    for r in results:
        by_agent.setdefault(r["agent"], []).append(r)

    total = passed = 0
    idx = 0
    for agent in todo:
        rows = by_agent.get(agent, [])
        agent_pass = sum(1 for r in rows if r["ok"])
        print(f"########## AGENT: {agent}   ({agent_pass}/{len(rows)} cases OK) ##########")
        print()
        for r in rows:
            idx += 1
            total += 1
            passed += 1 if r["ok"] else 0
            mark = "PASS" if r["ok"] else "FAIL"
            if args.detail:
                print(f"  [{idx:02d}] {mark}  {r['rule']}")
                print(f"       case type   : {'POSITIVE (expect ACCEPT)' if r['expect']=='ACCEPT' else 'NEGATIVE (expect REJECT)'}")
                print(f"       mutation    : {r['mutation']}")
                print(f"       command     : {_relargv(r['argv'])}")
                print(f"       expected    : {r['expect']}")
                print(f"       actual      : {r['actual']}  (exit={r['exit']})")
                if r["expect_msg"] is not None:
                    fnd = {True: 'yes', False: 'NO', None: 'n/a'}[r["msg_found"]]
                    print(f"       expect msg  : {r['expect_msg']!r}  (found: {fnd})")
                print(f"       result      : {'matched expectation' if r['ok'] else '*** MISMATCH ***'}")
                out = r["output"] or "(no output)"
                print("       validator output:")
                for line in out.splitlines():
                    print(f"         | {line}")
                print()
            else:
                extra = ""
                if not r["ok"] and r["verbose"]:
                    extra = "\n        " + r["output"].replace("\n", "\n        ")
                print(f"  [{mark}] {r['rule']}  (exit={r['exit']} expected={r['expect']}){extra}")
        print()

    print("=" * 78)
    print(f"SUMMARY: {passed}/{total} rule-cases behaved as expected"
          f"  ({total - passed} mismatch{'es' if (total-passed)!=1 else ''}).")
    # Per-agent tally
    for agent in todo:
        rows = by_agent.get(agent, [])
        ap_ = sum(1 for r in rows if r["ok"])
        print(f"    {agent:9s}: {ap_}/{len(rows)}")
    print("=" * 78)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
