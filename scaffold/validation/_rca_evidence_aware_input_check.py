#!/usr/bin/env python3
"""
RCA evidence-aware recovery input regression (deterministic, offline). Exercises
the REAL generate_test_rca_analyzer_input.build() + the RCA input schema. No live
LLM, no network. Verifies deterministic input propagation and the schema contract.

Cases (the approved list):
  1 Primary measurement SUFFICIENT + a supplementary source present: RCA input
    carries BOTH the measurement_result (sufficiency) AND the plan's declared
    evidence_requirements/pass_criteria, so RCA can target supplementary recovery.
  2 Primary measurement INSUFFICIENT: the measurement_result is still surfaced
    verbatim (so RCA can recommend re-collecting the primary evidence).
  3 Trace declared primary (feature whose pass_criteria name the trace): the plan
    pass_criteria/evidence_requirements are surfaced verbatim (trace recovery stays
    supportable; no built-in hierarchy overrides the feature's declaration).
  4 Feature WITHOUT PM counters / no measurement block + no plan evidence reqs:
    generation stays valid; evidence_summary is omitted entirely (optional).
  5 Multiple mandatory evidence sources: all declared sources are surfaced
    verbatim (nothing collapses a multi-source requirement to one).
  6 Schema: every produced manifest validates against the RCA input schema.

Run: python3 _rca_evidence_aware_input_check.py   (exit 0 all pass, 1 a failure)
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import generate_test_rca_analyzer_input as GEN  # noqa: E402

try:
    from jsonschema import Draft202012Validator
except ImportError:
    print("jsonschema required"); sys.exit(2)

SCHEMA = json.load(open(HERE / "test-rca-analyzer-input-schema.json"))
FAILS = 0


def _ok(name, cond, detail=""):
    global FAILS
    print(("[PASS] " if cond else "[FAIL] ") + name + ("" if cond else f" :: {detail}"))
    if not cond:
        FAILS += 1


def _schema_ok(manifest) -> list:
    return list(Draft202012Validator(SCHEMA).iter_errors(manifest))


def _mission(tmp: Path, name: str, *, plan: dict, analyzer_input: dict | None,
             verdict="INCONCLUSIVE") -> Path:
    m = tmp / name
    (m / "results").mkdir(parents=True, exist_ok=True)
    (m / "validation").mkdir(parents=True, exist_ok=True)
    (m / "mission.env").write_text("MAX_ITERATIONS=3\n", encoding="utf-8")
    (m / "results" / "test-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    # analyzer result (the file the generator reads for status/verdict)
    (m / "results" / "results.json").write_text(json.dumps(
        {"status": "CONTINUE", "verdict": verdict, "iteration": 1}), encoding="utf-8")
    # coder execution output (minimal)
    (m / "results" / "test-execution-plan.json").write_text(json.dumps(
        {"iteration": 1, "environment_changes": []}), encoding="utf-8")
    # a readable non-empty log (gate requires >=1)
    (m / "results" / "trace.log").write_text("x\n", encoding="utf-8")
    # verifier output for INCONCLUSIVE trigger
    (m / "results" / "test-verifier-output.json").write_text(json.dumps(
        {"analyzer_verdict": verdict, "verification_status": "INCONCLUSIVE"}), encoding="utf-8")
    if analyzer_input is not None:
        (m / "validation" / "test-analyzer-input.json").write_text(
            json.dumps(analyzer_input), encoding="utf-8")
    return m


def _pm(suff_pcell="VALID", suff_scell="VALID"):
    return {"available": True, "traffic_window_applied": True, "carriers": [
        {"file": "results/pm_samples/PCell.jsonl",
         "result": {"carrier_id": "PCell", "sufficiency": suff_pcell,
                    "overall": {"throughput_bps": 1.46e9}}},
        {"file": "results/pm_samples/SCell.jsonl",
         "result": {"carrier_id": "SCell", "sufficiency": suff_scell,
                    "overall": {"throughput_bps": 0.076e9}}},
    ]}


_PLAN_PM = {
    "evidence_requirements": [
        {"evidence": "PCell NRCellDU DL volume PM counter samples", "type": "counter"},
        {"evidence": "SCell NRCellDU DL volume PM counter samples", "type": "counter"},
        {"evidence": "Trace log capturing SCell addition / 2CC config", "type": "trace"},
        {"evidence": "UE-side iPerf3 summary (complementary)", "type": "log"},
    ],
    "pass_criteria": [
        {"criterion": "CA formed (SCell added, 2CC via RRC)", "evidence_source": "trace log / UE context"},
        {"criterion": "DL traffic on BOTH carriers", "evidence_source": "per-carrier PM sample files"},
        {"criterion": "aggregated throughput in band", "evidence_source": "per-carrier PM + iperf3"},
    ],
}

_PLAN_TRACE_PRIMARY = {
    "evidence_requirements": [
        {"evidence": "Call-flow trace: RRC Setup + handover decision", "type": "trace"},
    ],
    "pass_criteria": [
        {"criterion": "handover completes correctly", "evidence_source": "call-flow trace (primary)"},
    ],
}

_PLAN_NO_EVIDENCE = {"test_steps": [{"step_id": "1"}]}  # no evidence_requirements/pass_criteria


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # ---- 1: primary sufficient + supplementary declared ----
        m1 = _mission(tmp, "m1", plan=_PLAN_PM, analyzer_input={"pm_throughput": _pm("VALID", "VALID")})
        man1 = GEN.build(m1, 1, "results/results.json", "results/test-execution-plan.json", "results/test-plan.json")
        es1 = man1.get("evidence_summary", {})
        mr1 = es1.get("measurement_result", {})
        suffs = [c["result"].get("sufficiency") for c in mr1.get("carriers", [])]
        _ok("1 measurement_result present with sufficiency surfaced", mr1 and suffs == ["VALID", "VALID"], str(suffs))
        _ok("1 declared supplementary sources (trace+log) surfaced verbatim",
            any(e["type"] == "trace" for e in es1.get("evidence_requirements", []))
            and any(e["type"] == "log" for e in es1.get("evidence_requirements", [])), str(es1.get("evidence_requirements")))
        _ok("1 schema valid", not _schema_ok(man1), str(_schema_ok(man1)))

        # ---- 2: primary measurement INSUFFICIENT surfaced ----
        m2 = _mission(tmp, "m2", plan=_PLAN_PM, analyzer_input={"pm_throughput": _pm("INSUFFICIENT", "INSUFFICIENT")})
        man2 = GEN.build(m2, 1, "results/results.json", "results/test-execution-plan.json", "results/test-plan.json")
        suffs2 = [c["result"].get("sufficiency") for c in man2["evidence_summary"]["measurement_result"]["carriers"]]
        _ok("2 INSUFFICIENT measurement surfaced verbatim (RCA can recollect primary)",
            suffs2 == ["INSUFFICIENT", "INSUFFICIENT"], str(suffs2))
        _ok("2 schema valid", not _schema_ok(man2), str(_schema_ok(man2)))

        # ---- 3: trace declared primary ----
        m3 = _mission(tmp, "m3", plan=_PLAN_TRACE_PRIMARY, analyzer_input=None)
        man3 = GEN.build(m3, 1, "results/results.json", "results/test-execution-plan.json", "results/test-plan.json")
        es3 = man3.get("evidence_summary", {})
        _ok("3 trace-primary plan: evidence_requirements/pass_criteria surfaced verbatim (trace recovery supportable)",
            any(e["type"] == "trace" for e in es3.get("evidence_requirements", []))
            and any("trace" in str(pc.get("evidence_source", "")).lower() for pc in es3.get("pass_criteria", [])),
            str(es3))
        _ok("3 no measurement_result invented when analyzer input absent",
            "measurement_result" not in es3, str(es3.get("measurement_result")))
        _ok("3 schema valid", not _schema_ok(man3), str(_schema_ok(man3)))

        # ---- 4: feature without PM counters / no plan evidence reqs ----
        m4 = _mission(tmp, "m4", plan=_PLAN_NO_EVIDENCE, analyzer_input=None)
        man4 = GEN.build(m4, 1, "results/results.json", "results/test-execution-plan.json", "results/test-plan.json")
        _ok("4 no evidence declarations + no measurement -> evidence_summary OMITTED (optional)",
            "evidence_summary" not in man4, str(man4.get("evidence_summary")))
        _ok("4 manifest still schema valid without evidence_summary", not _schema_ok(man4), str(_schema_ok(man4)))

        # ---- 5: multiple mandatory sources surfaced (no collapse) ----
        # _PLAN_PM has 4 evidence_requirements across counter/trace/log; all must appear.
        types1 = sorted({e["type"] for e in es1.get("evidence_requirements", [])})
        _ok("5 multiple declared sources all surfaced (counter+trace+log; none collapsed)",
            types1 == ["counter", "log", "trace"], str(types1))
        _ok("5 multi-source pass_criteria preserved (3 criteria, distinct sources)",
            len(es1.get("pass_criteria", [])) == 3, str(es1.get("pass_criteria")))

        # ---- 6: schema validity already asserted per case; explicit aggregate ----
        _ok("6 all four manifests schema-valid",
            all(not _schema_ok(m) for m in (man1, man2, man3, man4)), "a manifest failed schema")

    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED")
        return 1
    print("all RCA evidence-aware input cases PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
