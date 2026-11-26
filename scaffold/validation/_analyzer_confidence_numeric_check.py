#!/usr/bin/env python3
"""
Self-test for the deterministic numeric analyzer.confidence_score pipeline.

Covers the Stage-2 fix (missing numeric Analyzer confidence_score):
  1. populate_analyzer_evidence.py DERIVES a numeric analyzer.confidence_score in [0,1]
     from the VALIDATED evidence_coverage quality (NOT the qualitative confidence.level,
     NOT a hardcoded constant), and writes confidence_justification alongside it.
  2. Band behaviour: full coverage -> 0.90; partial -> 0.25 + 0.50*fraction; none -> 0.10.
  3. Fail-closed: legacy (no evidence_coverage), plan with no evidence_requirements, and an
     INCONCLUSIVE verdict leave confidence absent (None) -> the gate keeps failing closed.
  4. Propagation + comparison against CONFIDENCE_THRESHOLD=0.70: the derived score reaches
     the Confidence/Evidence/Semantic Gate via metrics.json and is compared against 0.70
     (>=0.70 can ACCEPT when all other preconditions hold; <0.70 / missing fails closed).

Run:  python3 _analyzer_confidence_numeric_check.py   (exit 0 = all pass, 1 = a failure)
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
POP = HERE / "populate_analyzer_evidence.py"
GATE = HERE / "confidence_evidence_semantic_gate.py"
PY = sys.executable

FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def _write(p: Path, obj: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj), encoding="utf-8")


def _plan(n_reqs: int) -> dict:
    return {"evidence_requirements": [{"evidence": f"ER{i}", "type": "trace"} for i in range(n_reqs)]}


def _coverage(flags: list[bool], polarity=None) -> list[dict]:
    """Build evidence_coverage with one entry per ER; flags[i]=True means satisfied."""
    out = []
    for i, ok in enumerate(flags):
        e = {"er_id": f"ER{i}", "requirement_index": i,
             "collected": bool(ok), "sufficient": bool(ok),
             "evidence_refs": [{"claim_index": 0, "evidence_index": 0}]}
        if polarity:
            e["polarity"] = polarity[i]
            if polarity[i] == "NEGATIVE":
                e["window_valid"] = bool(ok)
        out.append(e)
    return out


def _results(verdict: str, coverage) -> dict:
    r = {"status": "PASS" if verdict == "PASS" else "CONTINUE", "verdict": verdict, "iteration": 1,
         "claims": [{"claim": "c", "result": True, "mandatory": True,
                     "evidence": [{"source": "s", "location": "l", "observation": "o"}]}],
         "confidence": {"level": "HIGH", "reason": "qualitative-only, must NOT be used numerically"}}
    if coverage is not None:
        r["evidence_coverage"] = coverage
    return r


def _run_pop(d: Path, results: dict, plan: dict) -> dict:
    _write(d / "results.json", results)
    _write(d / "plan.json", plan)
    _write(d / "metrics.json", {"analyzer": {}})
    proc = subprocess.run(
        [PY, str(POP), "--metrics", str(d / "metrics.json"),
         "--results", str(d / "results.json"), "--plan", str(d / "plan.json")],
        capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads((d / "metrics.json").read_text())


def _run_gate(d: Path, metrics: dict, consistency: int = 87, semantic_status: str = "PASS") -> dict:
    # Minimal PASS+RELIABLE+semantic-PASS context so confidence is the discriminator.
    _write(d / "an.json", {"status": "PASS", "verdict": "PASS", "iteration": 1})
    _write(d / "ve.json", {"status": "PASS", "analyzer_verdict": "PASS",
                           "verification_status": "RELIABLE", "iteration": 1})
    _write(d / "se.json", {"status": semantic_status, "analyzer_verdict": "PASS",
                           "verification_status": "RELIABLE", "iteration": 1,
                           "consistency_score": consistency,
                           "semantic_verdict": "CONSISTENT", "hallucination_risk": "LOW",
                           "dimensions": {}, "raw_confidence": 0.9})
    _write(d / "me.json", metrics)
    gi = {"iteration": 1, "attempts_exhausted": False,
          "analyzer_output": {"path": str(d / "an.json")},
          "verifier_output": {"path": str(d / "ve.json")},
          "semantic_evaluation": {"path": str(d / "se.json")},
          "metrics": {"path": str(d / "me.json")},
          "thresholds": {"semantic_pass_threshold": 70, "semantic_review_threshold": 70,
                         "confidence_threshold": 0.70}}
    _write(d / "gi.json", gi)
    out = d / "gd.json"
    proc = subprocess.run([PY, str(GATE), "--input", str(d / "gi.json"), "--out", str(out)],
                          capture_output=True, text=True)
    assert out.exists(), proc.stdout + proc.stderr
    return json.loads(out.read_text())


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # 1) Full coverage -> numeric 0.90 + justification; evidence-based, not the HIGH label.
        m = _run_pop(base / "full", _results("PASS", _coverage([True, True, True])), _plan(3))
        an = m["analyzer"]
        _expect(isinstance(an.get("confidence_score"), (int, float)), "full: confidence_score is numeric")
        _expect(an.get("confidence_score") == 0.9, f"full: confidence_score == 0.90 (got {an.get('confidence_score')})")
        _expect(0.0 <= an["confidence_score"] <= 1.0, "full: confidence in [0,1]")
        _expect(isinstance(an.get("confidence_justification"), dict), "full: justification present (schema requires it)")
        _expect(an["confidence_justification"].get("method") == "evidence_coverage_fraction",
                "full: justification cites evidence-coverage method (not the HIGH label)")

        # 2) Partial coverage (1/3) -> 0.25 + 0.50*(1/3) = 0.4167; genuinely below 0.70.
        m = _run_pop(base / "partial", _results("FAIL", _coverage([True, False, False])), _plan(3))
        cs = m["analyzer"].get("confidence_score")
        _expect(cs == round(0.25 + 0.50 * (1 / 3), 4), f"partial: confidence == 0.4167 (got {cs})")
        _expect(cs < 0.70, "partial: partial-coverage confidence is below 0.70")

        # 3a) Legacy (no evidence_coverage) -> confidence stays absent (fail-closed).
        m = _run_pop(base / "legacy", _results("PASS", None), _plan(3))
        _expect(m["analyzer"].get("confidence_score") is None, "legacy: confidence_score absent (fail-closed)")

        # 3b) INCONCLUSIVE verdict -> confidence absent (fail-closed).
        m = _run_pop(base / "incon", _results("INCONCLUSIVE", _coverage([True, True, True])), _plan(3))
        _expect(m["analyzer"].get("confidence_score") is None, "inconclusive: confidence_score absent (fail-closed)")

        # 3c) Plan with no evidence_requirements -> confidence absent (cannot measure).
        m = _run_pop(base / "noreq", _results("PASS", _coverage([])), _plan(0))
        _expect(m["analyzer"].get("confidence_score") is None, "no-requirements: confidence_score absent (fail-closed)")

        # 4a) Propagation: full-coverage 0.90 reaches the gate and clears 0.70 (ACCEPT_PASS).
        m_full = _run_pop(base / "p_full", _results("PASS", _coverage([True, True, True])), _plan(3))
        gd = _run_gate(base / "g_full", m_full)
        _expect(gd["confidence_score"] == 0.9, f"gate: received numeric confidence 0.90 (got {gd['confidence_score']})")
        _expect(gd["route"] == "ACCEPT_PASS", f"gate: 0.90 >= 0.70 + all preconditions -> ACCEPT_PASS (got {gd['route']})")

        # 4b) Propagation: partial-coverage 0.4167 reaches the gate and FAILS the 0.70 condition.
        m_part = _run_pop(base / "p_part", _results("PASS", _coverage([True, False, False])), _plan(3))
        # force evidence_complete so confidence is the sole discriminator (partial sets it false otherwise)
        gd = _run_gate(base / "g_part", {"analyzer": {"confidence_score": m_part["analyzer"]["confidence_score"],
                                                      "evidence_complete": True}})
        _expect(gd["route"] != "ACCEPT_PASS", f"gate: <0.70 confidence must NOT ACCEPT (got {gd['route']})")

        # 4c) Fail-closed at the gate: absent numeric confidence (legacy) -> never ACCEPT.
        gd = _run_gate(base / "g_legacy", {"analyzer": {"evidence_complete": True}})
        _expect("analyzer.confidence_score" in gd.get("missing_metrics", []),
                "gate: missing confidence recorded in missing_metrics (fail-closed)")
        _expect(gd["route"] != "ACCEPT_PASS", "gate: missing confidence -> never ACCEPT (fail-closed)")

    print()
    if FAILURES:
        print(f"=== {len(FAILURES)} confidence-numeric case(s) FAILED ===")
        return 1
    print("=== all analyzer confidence-numeric cases passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
