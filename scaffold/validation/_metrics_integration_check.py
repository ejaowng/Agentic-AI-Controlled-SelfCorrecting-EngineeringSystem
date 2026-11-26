#!/usr/bin/env python3
"""
Engineering-Confidence Metrics Layer INTEGRATION test.

Proves the PASSIVE metrics layer INTEGRATES across the workflow in the order the orchestrator
drives it, using validate_metrics.py exactly as the workflow-prompt invokes it:

    Step 1.3   create metrics.json (initial shape)              -> --validate  (OBSERVED, exit 0)
    §2.1.2 7b  per-command updates (execution health only)      -> --validate  (OBSERVED, exit 0)
    §3.10      analyzer verdict + confidence + evidence + log    -> --validate  (OBSERVED, exit 0)
    §4b        deterministic finalize -> metrics + health_score  -> --finalize  (OBSERVED, exit 0)

It also proves the hard invariants from the read-once Engineering-Confidence Metrics Layer:
  * PASSIVE: every invocation exits 0 (never blocks), even when consistency findings exist.
  * Deterministic health = 0.25*cov + 0.35*exec + 0.10*log + 0.30*conf   (worked example = 93.35).
  * Health != verdict: FAIL+high-health and PASS+low-health both compute.
  * Missing => pessimistic default (0/false), recorded in workflow.missing_metrics[].
  * Consistency findings are surfaced (total<succ, exit_code<->success, coverage/confidence bounds).
  * Evidence/Confidence Gate (Step 2c) decision derived from the recorded metrics.

Exit 0 only if every expectation holds.
"""
import copy
import json
import subprocess
import sys
import tempfile
from pathlib import Path

MISSION = Path(__file__).resolve().parent.parent
VAL = MISSION / "validation"
PY = sys.executable
failures = []

CONFIDENCE_THRESHOLD = 0.70  # workflow Test Parameters default


def run_validate(desc, metrics_path):
    proc = subprocess.run(
        [PY, "validation/validate_metrics.py", "--validate", "--metrics", metrics_path],
        cwd=MISSION, capture_output=True, text=True,
    )
    ok = proc.returncode == 0  # PASSIVE: must ALWAYS exit 0
    tag = "OK " if ok else "XX "
    print(f"  [{tag}] {desc}  (exit={proc.returncode}, PASSIVE=>expect 0)")
    if not ok:
        failures.append(desc)
        print("        " + proc.stdout.replace("\n", "\n        "))
    return proc.stdout


def run_finalize(desc, metrics_path, health_path):
    proc = subprocess.run(
        [PY, "validation/validate_metrics.py", "--finalize",
         "--metrics", metrics_path, "--health", health_path],
        cwd=MISSION, capture_output=True, text=True,
    )
    ok = proc.returncode == 0
    tag = "OK " if ok else "XX "
    print(f"  [{tag}] {desc}  (exit={proc.returncode}, PASSIVE=>expect 0)")
    if not ok:
        failures.append(desc)
        print("        " + proc.stdout.replace("\n", "\n        "))
    return proc.stdout


def check(desc, cond):
    tag = "OK " if cond else "XX "
    print(f"  [{tag}] {desc}")
    if not cond:
        failures.append(desc)


def evidence_confidence_gate(metrics):
    """Deterministic Step 2c decision from recorded metrics (mirrors the workflow table)."""
    an = metrics.get("analyzer", {})
    verdict = an.get("suggested_verdict")
    conf = an.get("confidence_score")
    complete = an.get("evidence_complete")
    # pessimistic default
    conf = 0.0 if conf is None else conf
    complete = False if complete is None else complete
    if verdict == "PASS" and complete and conf >= CONFIDENCE_THRESHOLD:
        return "PASS"  # ACCEPT -> Report
    return "CONTINUE"  # HOLD -> RCA


def load(name):
    return json.load((VAL / name).open())


with tempfile.TemporaryDirectory(dir=MISSION) as tmp:
    tmp = Path(tmp)

    # ---------------------------------------------------------------- Step 1.3
    print("Step 1.3: create metrics.json (initial shape) and validate")
    m = load("metrics.example.json")
    mp = tmp / "metrics.json"
    mp.write_text(json.dumps(m, indent=2))
    run_validate("initial metrics.json validates (all null)", str(mp))

    # ---------------------------------------------------------------- §2.1.2 7b + §3.10 (happy path)
    print("\nHappy path: populate coverage + commands + analyzer, then finalize")
    m = load("metrics.populated.example.json")
    mp.write_text(json.dumps(m, indent=2))
    run_validate("populated metrics.json validates (no findings expected)", str(mp))

    hp = tmp / "health_score.json"
    out = run_finalize("finalize computes health + writes health_score.json", str(mp), str(hp))
    health = json.loads(hp.read_text())
    check("worked example health score == 93.35", abs(health["score"] - 93.35) < 1e-6)
    check("health components normalized 0-100",
          health["components"] == {"coverage": 90.0, "execution_rate": 95.0,
                                    "log_ok": 100.0, "analyzer_confidence": 92.0})
    check("weights are the fixed 0.25/0.35/0.10/0.30",
          health["weights"] == {"coverage": 0.25, "execution_rate": 0.35,
                                 "log_ok": 0.10, "analyzer_confidence": 0.30})
    # finalize must ALSO write workflow_health_score back into metrics.json (audit record)
    m_after = json.loads(mp.read_text())
    check("finalize wrote workflow_health_score back into metrics.json",
          m_after["workflow_health_score"]["score"] == 93.35)
    check("Evidence/Confidence Gate ACCEPTs a complete high-confidence PASS",
          evidence_confidence_gate(m_after) == "PASS")

    # ---------------------------------------------------------------- health != verdict
    print("\nHealth != feature verdict (both directions must compute)")
    a = copy.deepcopy(load("metrics.populated.example.json"))
    a["analyzer"]["suggested_verdict"] = "FAIL"
    a["final_status"]["test_verdict"] = "FAIL"
    ap = tmp / "m_fail.json"; ahp = tmp / "h_fail.json"
    ap.write_text(json.dumps(a, indent=2))
    run_finalize("FAIL feature still finalizes (high health possible)", str(ap), str(ahp))
    hf = json.loads(ahp.read_text())
    check("FAIL verdict + high health (93.35) coexist", hf["score"] == 93.35 and hf["test_verdict"] == "FAIL")

    b = copy.deepcopy(load("metrics.populated.example.json"))
    b["command_loop"]["successful_commands"] = 6
    b["command_loop"]["execution_success_rate"] = 0.3
    b["planner"]["coverage_score"] = 40
    b["analyzer"]["confidence_score"] = 0.4
    b["analyzer"]["log_download_success"] = False
    bp = tmp / "m_low.json"; bhp = tmp / "h_low.json"
    bp.write_text(json.dumps(b, indent=2))
    run_finalize("PASS feature with poor execution/evidence finalizes (low health)", str(bp), str(bhp))
    hl = json.loads(bhp.read_text())
    # 0.25*40 + 0.35*30 + 0.10*0 + 0.30*40 = 10 + 10.5 + 0 + 12 = 32.5
    check("PASS verdict + low health (32.5) coexist", hl["score"] == 32.5 and hl["test_verdict"] == "PASS")
    check("Evidence/Confidence Gate HOLDs a low-confidence PASS",
          evidence_confidence_gate(json.loads(bp.read_text())) == "CONTINUE")

    # ---------------------------------------------------------------- missing => pessimistic default
    print("\nMissing metrics => pessimistic default (0 / false), recorded")
    c = load("metrics.example.json")  # everything null
    cp = tmp / "m_missing.json"; chp = tmp / "h_missing.json"
    cp.write_text(json.dumps(c, indent=2))
    run_finalize("all-null metrics finalize to health 0.0", str(cp), str(chp))
    hm = json.loads(chp.read_text())
    check("missing metrics score to 0.0", hm["score"] == 0.0)
    check("missing metrics recorded in health_score.missing_metrics",
          set(hm["missing_metrics"]) == {
              "planner.coverage_score", "command_loop.execution_success_rate",
              "analyzer.log_download_success", "analyzer.confidence_score"})
    cm = json.loads(cp.read_text())
    check("missing metrics also recorded back into metrics.workflow.missing_metrics",
          set(cm["workflow"]["missing_metrics"]) == set(hm["missing_metrics"]))
    check("Evidence/Confidence Gate HOLDs when confidence/evidence are missing",
          evidence_confidence_gate(cm) == "CONTINUE")

    # ---------------------------------------------------------------- consistency findings surfaced
    print("\nConsistency findings are surfaced (still PASSIVE, exit 0)")
    d = load("metrics.populated.example.json")
    # break: successful > total, and a success/exit_code mismatch
    d["command_loop"]["successful_commands"] = 999
    d["command_loop"]["attempts"][0]["commands"][0]["success"] = False  # exit_code 0 but success false
    dp = tmp / "m_bad.json"
    dp.write_text(json.dumps(d, indent=2))
    stdout = run_validate("inconsistent metrics still exit 0 (PASSIVE)", str(dp))
    check("finding: total < successful surfaced", "total_commands" in stdout and "successful_commands" in stdout)
    check("finding: success<->exit_code mismatch surfaced", "exit_code" in stdout)

print()
if failures:
    print(f"METRICS INTEGRATION RESULT: FAIL — {len(failures)} expectation(s) not met:")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print("METRICS INTEGRATION RESULT: PASS — the metrics layer integrates and all invariants hold.")
sys.exit(0)
