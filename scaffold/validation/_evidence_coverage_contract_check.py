#!/usr/bin/env python3
"""
F3 regression: feature-independent evidence_coverage contract.

Exercises the REAL extended Analyzer OUTPUT validator (validate_test_analyzer.py)
and the REAL deterministic populator (populate_analyzer_evidence.py) against
offline synthetic missions — CA and non-CA. No live network.

Scenarios (the 13 approved):
  1  CA full coverage, reliable FAIL (NEGATIVE windows valid)      -> OUTPUT PASS; derive complete=true
  2  non-CA synthetic (generic ER0/ER1 POSITIVE)                   -> OUTPUT PASS; derive complete=true
  3a missing ER entry (plain)                                      -> derive complete=false
  3b OBLIGATIONS mission omitting an ER                            -> OUTPUT REJECT
  4  partial (ER present, sufficient=false)                        -> derive complete=false
  5  duplicate er_id                                               -> OUTPUT REJECT + derive false
  6  empty evidence_coverage (OBLIGATIONS)                         -> OUTPUT REJECT; derive false
  7  NEGATIVE without window_valid                                 -> OUTPUT REJECT
  8a NEGATIVE window_valid contradicts on-disk covers_* (applies)  -> OUTPUT REJECT
  8b NEGATIVE where no window signal applies                       -> OUTPUT PASS (semantic judgment left to Analyzer)
  9  dangling evidence_ref (bad index)                             -> OUTPUT REJECT
  10 forged evidence_complete=true over incomplete map             -> populator overwrites to false
  11 legacy mission (no inventory, no coverage, triad metrics)     -> OUTPUT PASS; populator skip-legacy (untouched)
  12 anti-downgrade (obligations[] but no inventory_mode)          -> feature-author gate REJECT (existing path)
  13 unchanged routing: delegated to sibling tests (run in suite)

Run: python3 _evidence_coverage_contract_check.py   (exit 0 all pass, 1 a failure)
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
VAL = HERE / "validate_test_analyzer.py"
POP = HERE / "populate_analyzer_evidence.py"

FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def _mission(tmp: Path, name: str, *, plan_reqs: list, results: dict,
             obligations_mode: bool = True, input_window=None, metrics=None) -> Path:
    m = tmp / name
    (m / "results").mkdir(parents=True, exist_ok=True)
    (m / "validation").mkdir(parents=True, exist_ok=True)
    (m / "results" / "test-plan.json").write_text(json.dumps({"evidence_requirements": plan_reqs}))
    (m / "results" / "results.json").write_text(json.dumps(results))
    if metrics is not None:
        (m / "results" / "metrics.json").write_text(json.dumps(metrics))
    if obligations_mode:
        (m / "validation" / "feature-requirements.json").write_text(json.dumps({
            "schema": "feature-requirements/v1", "inventory_mode": "OBLIGATIONS",
            "feature_id": "F", "test_goal": {"value": "xxxxxxxxxx", "source": "PREFILLED_GOAL"},
            "requirements": [{"id": "REQ-001", "statement": "statement long enough here",
                              "importance": "CRITICAL", "in_scope": True,
                              "source_refs": ["slide 1"], "covered_by_sections": ["scope"],
                              "obligations": [{"obligation_id": "REQ-001-a", "statement": "obligation long enough"}]}],
        }))
    if input_window is not None:
        (m / "validation" / "test-analyzer-input.json").write_text(json.dumps({
            "log_validation": {"covers_attach": input_window.get("covers_attach"),
                               "time_window": {"covers_traffic": input_window.get("covers_traffic", True)}}}))
    return m


def _out_valid(m: Path):
    r = subprocess.run(["python3", str(VAL), "--mission-dir", str(m),
                        "--output", str(m / "results/results.json"), "--iteration", "1"],
                       capture_output=True, text=True)
    return r.returncode == 0, (r.stdout + r.stderr)


def _populate(m: Path) -> dict:
    subprocess.run(["python3", str(POP), "--metrics", str(m / "results/metrics.json"),
                    "--results", str(m / "results/results.json"),
                    "--plan", str(m / "results/test-plan.json")],
                   capture_output=True, text=True)
    return json.loads((m / "results/metrics.json").read_text())


def _ev():
    return {"source": "log", "location": "win", "observation": "observed"}


def _results(cov, *, verdict="FAIL", status="CONTINUE", claims=None, conf="HIGH"):
    return {"status": status, "verdict": verdict, "iteration": 1,
            "claims": claims if claims is not None else [
                {"claim": "mandatory claim zero", "result": False, "mandatory": True, "evidence": [_ev()]}],
            "confidence": {"level": conf, "reason": "reason text"},
            "evidence_coverage": cov}


def _er(i, **kw):
    e = {"er_id": f"ER{i}", "requirement_index": i, "collected": True,
         "sufficient": True, "polarity": "POSITIVE", "window_valid": None,
         "evidence_refs": [{"claim_index": 0, "evidence_index": 0}]}
    e.update(kw)
    return e


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        base = {"workflow": {"workflow_id": "T"}, "analyzer": {}}

        # 1. CA full coverage, reliable FAIL (NEGATIVE windows valid)
        m = _mission(tmp, "ca_full",
                     plan_reqs=[{"evidence": "trace A", "type": "trace"}, {"evidence": "trace B", "type": "trace"}],
                     results=_results([_er(0, polarity="NEGATIVE", window_valid=True),
                                       _er(1, polarity="NEGATIVE", window_valid=True)]),
                     input_window={"covers_attach": True, "covers_traffic": True}, metrics=dict(base))
        ok, out = _out_valid(m); _expect(ok, "1. CA full coverage reliable FAIL -> OUTPUT PASS")
        _expect(_populate(m)["analyzer"]["evidence_complete"] is True, "1. derive evidence_complete=true")

        # 2. non-CA synthetic POSITIVE
        m = _mission(tmp, "noncar",
                     plan_reqs=[{"evidence": "handover trace", "type": "trace"}, {"evidence": "counter X", "type": "counter"}],
                     results=_results([_er(0), _er(1)], verdict="PASS", status="PASS",
                                      claims=[{"claim": "mandatory claim zero", "result": True,
                                               "mandatory": True, "evidence": [_ev()]}]),
                     metrics=dict(base))
        ok, out = _out_valid(m); _expect(ok, "2. non-CA synthetic POSITIVE -> OUTPUT PASS")
        _expect(_populate(m)["analyzer"]["evidence_complete"] is True, "2. non-CA derive complete=true")

        # 3a. missing ER entry (plain) -> derive false
        m = _mission(tmp, "miss_plain",
                     plan_reqs=[{"evidence": "A", "type": "trace"}, {"evidence": "B", "type": "log"}],
                     results=_results([_er(0)]), obligations_mode=False, metrics=dict(base))
        _expect(_populate(m)["analyzer"]["evidence_complete"] is False, "3a. missing ER -> derive complete=false")

        # 3b. OBLIGATIONS omitting an ER -> OUTPUT REJECT
        m = _mission(tmp, "miss_obl",
                     plan_reqs=[{"evidence": "A", "type": "trace"}, {"evidence": "B", "type": "log"}],
                     results=_results([_er(0)]), metrics=dict(base))
        ok, out = _out_valid(m); _expect(not ok and "missing evidence_coverage" in out,
                                         "3b. OBLIGATIONS omitting an ER -> OUTPUT REJECT")

        # 4. partial (sufficient=false) -> derive false
        m = _mission(tmp, "partial", plan_reqs=[{"evidence": "A", "type": "trace"}],
                     results=_results([_er(0, sufficient=False)]), metrics=dict(base))
        ok, out = _out_valid(m); _expect(ok, "4. partial (sufficient=false) structurally valid")
        _expect(_populate(m)["analyzer"]["evidence_complete"] is False, "4. partial -> derive complete=false")

        # 5. duplicate er_id -> OUTPUT REJECT + derive false
        m = _mission(tmp, "dup", plan_reqs=[{"evidence": "A", "type": "trace"}],
                     results=_results([_er(0), _er(0)]), metrics=dict(base))
        ok, out = _out_valid(m); _expect(not ok and "duplicate er_id" in out, "5. duplicate er_id -> OUTPUT REJECT")
        _expect(_populate(m)["analyzer"]["evidence_complete"] is False, "5. duplicate -> derive complete=false")

        # 6. empty coverage (OBLIGATIONS) -> OUTPUT REJECT; derive false
        m = _mission(tmp, "empty", plan_reqs=[{"evidence": "A", "type": "trace"}],
                     results=_results([]), metrics=dict(base))
        ok, out = _out_valid(m); _expect(not ok, "6. empty coverage (OBLIGATIONS) -> OUTPUT REJECT")
        _expect(_populate(m)["analyzer"]["evidence_complete"] is False, "6. empty -> derive complete=false")

        # 7. NEGATIVE without window_valid -> OUTPUT REJECT
        m = _mission(tmp, "neg_nowin", plan_reqs=[{"evidence": "A", "type": "trace"}],
                     results=_results([_er(0, polarity="NEGATIVE", window_valid=None)]), metrics=dict(base))
        ok, out = _out_valid(m); _expect(not ok and "window_valid=true" in out,
                                         "7. NEGATIVE sufficient without window_valid -> OUTPUT REJECT")

        # 8a. NEGATIVE window_valid contradicts on-disk FALSE signal -> OUTPUT REJECT
        m = _mission(tmp, "neg_contra", plan_reqs=[{"evidence": "A", "type": "trace"}],
                     results=_results([_er(0, polarity="NEGATIVE", window_valid=True)]),
                     input_window={"covers_attach": False, "covers_traffic": False}, metrics=dict(base))
        ok, out = _out_valid(m); _expect(not ok and "contradicts the INPUT-gate window" in out,
                                         "8a. NEGATIVE window_valid vs on-disk FALSE signal -> OUTPUT REJECT")

        # 8b. NEGATIVE, no applicable window signal -> OUTPUT PASS
        m = _mission(tmp, "neg_nosig", plan_reqs=[{"evidence": "A", "type": "trace"}],
                     results=_results([_er(0, polarity="NEGATIVE", window_valid=True)]),
                     input_window=None, metrics=dict(base))
        ok, out = _out_valid(m); _expect(ok, "8b. NEGATIVE with no applicable window signal -> OUTPUT PASS")

        # 9. dangling evidence_ref -> OUTPUT REJECT
        m = _mission(tmp, "dangling", plan_reqs=[{"evidence": "A", "type": "trace"}],
                     results=_results([_er(0, evidence_refs=[{"claim_index": 9, "evidence_index": 0}])]),
                     metrics=dict(base))
        ok, out = _out_valid(m); _expect(not ok and "out of range" in out, "9. dangling evidence_ref -> OUTPUT REJECT")

        # 10. forged evidence_complete=true over incomplete map -> populator overwrites to false
        forged = {"workflow": {"workflow_id": "T"},
                  "analyzer": {"evidence_complete": True, "evidence": {"ER0": True}}}
        m = _mission(tmp, "forged", plan_reqs=[{"evidence": "A", "type": "trace"}],
                     results=_results([_er(0, collected=False, sufficient=False, evidence_refs=[])]),
                     metrics=forged)
        _expect(_populate(m)["analyzer"]["evidence_complete"] is False,
                "10. forged evidence_complete=true -> populator overwrites to false")

        # 11. legacy: no inventory, no coverage, triad metrics -> OUTPUT PASS; populator skip-legacy
        legacy_results = {"status": "PASS", "verdict": "PASS", "iteration": 1,
                          "claims": [{"claim": "mandatory claim x", "result": True, "mandatory": True,
                                      "evidence": [_ev()]}],
                          "confidence": {"level": "HIGH", "reason": "clear"}}
        legacy_metrics = {"workflow": {"workflow_id": "T"},
                          "analyzer": {"evidence_complete": True,
                                       "evidence": {"rrc": True, "scell_configuration": True, "traffic": True}}}
        m = _mission(tmp, "legacy", plan_reqs=[{"evidence": "A", "type": "trace"}],
                     results=legacy_results, obligations_mode=False, metrics=legacy_metrics)
        ok, out = _out_valid(m); _expect(ok, "11. legacy (no inventory/coverage) -> OUTPUT PASS")
        met = _populate(m)
        _expect(met["analyzer"]["evidence"] == {"rrc": True, "scell_configuration": True, "traffic": True}
                and met["analyzer"]["evidence_complete"] is True,
                "11. legacy populator skip-legacy leaves triad block untouched")

        # 12. anti-downgrade reuse: obligations[] but no inventory_mode -> existing FA gate REJECT
        sys.path.insert(0, str(HERE))
        import validate_feature_author as FA  # noqa: E402
        inv_no_mode = {"schema": "feature-requirements/v1", "feature_id": "F",
                       "test_goal": {"value": "xxxxxxxxxx", "source": "PREFILLED_GOAL"},
                       "requirements": [{"id": "REQ-001", "statement": "statement long enough here",
                                         "importance": "CRITICAL", "in_scope": True,
                                         "source_refs": ["slide 1"], "covered_by_sections": ["scope"],
                                         "obligations": [{"obligation_id": "REQ-001-a", "statement": "obligation long enough"}]}]}
        viols = FA._obligation_inventory_violations(inv_no_mode)
        _expect(any("silently downgraded" in v for v in viols),
                "12. anti-downgrade: obligations[] w/o inventory_mode -> existing FA gate REJECT")

    print()
    if FAILURES:
        print(f"=== {len(FAILURES)} evidence-coverage case(s) FAILED ===")
        return 1
    print("=== all evidence-coverage contract cases passed ===")
    print("note: scenario 13 (unchanged gate routing + missing-evidence->INCONCLUSIVE) is covered by "
          "_gate_routing_check.py and _fsm_evidence_recovery_check.py in the suite.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
