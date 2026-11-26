#!/usr/bin/env python3
"""
Self-test for confidence_evidence_semantic_gate.py — covers every routing row and the hard invariants.

Builds temporary analyzer/verifier/semantic/metrics artifacts per case, runs the Gate, and asserts the
resulting route. Also asserts, across ALL cases, that the Gate never fabricates or flips a feature
verdict (feature_verdict == analyzer_verdict) and never emits ACCEPT_PASS unless every acceptance
precondition holds.

Run:  python3 _gate_routing_check.py     (exit 0 = all pass, 1 = a failure)
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
GATE = HERE / "confidence_evidence_semantic_gate.py"


def _write(p: Path, obj: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj), encoding="utf-8")


def _analyzer(verdict):
    return {"status": "PASS" if verdict == "PASS" else "CONTINUE", "verdict": verdict, "iteration": 1,
            "claims": [], "confidence": {"level": "HIGH", "reason": "x"}}


def _verifier(vstatus, averdict="PASS"):
    return {"status": "PASS", "analyzer_verdict": averdict, "verification_status": vstatus, "iteration": 1,
            "verified_claims": [], "failed_claims": [], "evidence_validation": "PASS"}


def _semantic(status, score, averdict="PASS", vstatus="RELIABLE"):
    dims = {"evidence_grounding": 0, "causal_consistency": 0, "objective_alignment": 0,
            "expected_actual_consistency": 0, "temporal_consistency": 0, "configuration_consistency": 0,
            "alternative_explanation": 0, "unsupported_claim_penalty": 0}
    return {"status": status, "analyzer_verdict": averdict, "verification_status": vstatus, "iteration": 1,
            "consistency_score": score, "semantic_verdict": "CONSISTENT" if status == "PASS" else "INSUFFICIENT",
            "hallucination_risk": "LOW" if status != "UNAVAILABLE" else "UNKNOWN",
            "dimensions": dims, "logical_chain": [], "unsupported_claims": [], "missing_evidence": [],
            "contradicting_evidence": [], "raw_confidence": 0.9,
            "semantic_adjusted_confidence": None, "evaluator_version": {}}


def _metrics(conf, ev):
    return {"analyzer": {"confidence_score": conf, "evidence_complete": ev}}


CASES = [
    # name, analyzer_verdict, verification_status, semantic_status, score, conf, ev, attempts_exhausted, expected_route
    ("accept_pass",            "PASS", "RELIABLE",     "PASS",        87,  0.92, True,  False, "ACCEPT_PASS"),
    ("pass_but_low_conf",      "PASS", "RELIABLE",     "PASS",        87,  0.50, True,  False, "RETRY_SEMANTIC"),
    ("pass_but_evidence_gap",  "PASS", "RELIABLE",     "PASS",        87,  0.92, False, False, "RETRY_SEMANTIC"),
    ("semantic_review_band",   "PASS", "RELIABLE",     "CONTINUE",    74,  0.92, True,  False, "RETRY_SEMANTIC"),
    ("semantic_reject",        "PASS", "RELIABLE",     "CONTINUE",    54,  0.92, True,  False, "RCA"),
    ("reliable_fail",          "FAIL", "RELIABLE",     "PASS",        95,  0.92, True,  False, "RCA"),
    ("unreliable_pass",        "PASS", "UNRELIABLE",   "PASS",        87,  0.92, True,  False, "CONTINUE"),
    ("unreliable_fail",        "FAIL", "UNRELIABLE",   "CONTINUE",    30,  0.10, False, False, "CONTINUE"),
    ("inconclusive",           "INCONCLUSIVE", "INCONCLUSIVE", "CONTINUE", 40, 0.4, False, False, "RCA"),
    ("unavailable_retries",    "PASS", "RELIABLE",     "UNAVAILABLE", None, 0.92, True, False, "RETRY_SEMANTIC"),
    ("unavailable_exhausted",  "PASS", "RELIABLE",     "UNAVAILABLE", None, 0.92, True, True,  "RCA"),
    # positive-but-evidence-gap with exhausted M -> RCA (cannot retry further)
    ("review_exhausted",       "PASS", "RELIABLE",     "PASS",        87,  0.50, True,  True,  "RCA"),
    ("missing_metrics_pessim", "PASS", "RELIABLE",     "PASS",        87,  None, None,  False, "RETRY_SEMANTIC"),
    # missing metrics.json -> pessimistic: a PASS/RELIABLE/semantic-PASS must NOT accept; it re-validates (RETRY_SEMANTIC), never accepts.
    # --- CONFIDENCE_THRESHOLD boundary cases (threshold = 0.70; score 87 >= pass 70, evidence complete, PASS+RELIABLE+semantic-PASS so confidence is the ONLY discriminator) ---
    ("conf_boundary_0_69",     "PASS", "RELIABLE",     "PASS",        87,  0.69, True,  False, "RETRY_SEMANTIC"),  # 0.69 < 0.70 -> confidence condition FAILS -> not accepted
    ("conf_boundary_0_70",     "PASS", "RELIABLE",     "PASS",        87,  0.70, True,  False, "ACCEPT_PASS"),     # 0.70 >= 0.70 -> satisfies the threshold -> ACCEPT
    ("conf_boundary_0_80",     "PASS", "RELIABLE",     "PASS",        87,  0.80, True,  False, "ACCEPT_PASS"),     # 0.80 >= 0.70 -> ACCEPT
    # --- invalid numeric confidence must fail closed (missing confidence but evidence present) ---
    ("conf_invalid_fail_closed","PASS","RELIABLE",     "PASS",        87,  None, True,  False, "RETRY_SEMANTIC"),  # confidence missing -> pessimistic 0 < 0.70 -> not accepted
]


def run_case(tmp: Path, c) -> tuple[bool, str]:
    (name, averdict, vstatus, sstatus, score, conf, ev, exhausted, expected) = c
    d = tmp / name
    a_path = d / "results/test-analyzer-output.json"
    v_path = d / "results/test-verifier-output.json"
    s_path = d / "results/semantic-evaluation.json"
    _write(a_path, _analyzer(averdict))
    _write(v_path, _verifier(vstatus, averdict))
    _write(s_path, _semantic(sstatus, score, averdict, vstatus))

    # Use ABSOLUTE paths so the Gate's MISSION_DIR-relative resolution is bypassed (absolute wins).
    gate_input = {
        "iteration": 1,
        "attempts_exhausted": exhausted,
        "analyzer_output": {"path": str(a_path)},
        "verifier_output": {"path": str(v_path)},
        "semantic_evaluation": {"path": str(s_path)},
    }
    include_metrics = not (conf is None and ev is None)
    if include_metrics:
        m_path = d / "results/metrics.json"
        _write(m_path, _metrics(conf, ev))
        gate_input["metrics"] = {"path": str(m_path)}

    in_path = d / "gate-input.json"
    _write(in_path, gate_input)
    out_path = d / "results/gate-decision.json"

    cmd = [sys.executable, str(GATE), "--input", str(in_path), "--out", str(out_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 2:
        return False, f"{name}: gate returned usage/IO error: {proc.stdout}{proc.stderr}"
    if not out_path.exists():
        return False, f"{name}: no decision written: {proc.stdout}{proc.stderr}"
    decision = json.loads(out_path.read_text())

    route = decision["route"]
    if route != expected:
        return False, f"{name}: expected {expected}, got {route}. reasons={decision['reasons']}"

    # invariant (1): feature_verdict copied through
    if decision["feature_verdict"] != decision["analyzer_verdict"]:
        return False, f"{name}: feature_verdict {decision['feature_verdict']} != analyzer_verdict {decision['analyzer_verdict']}"
    # invariant (2): ACCEPT_PASS only under full preconditions
    if route == "ACCEPT_PASS":
        ok = (decision["analyzer_verdict"] == "PASS" and decision["verification_status"] == "RELIABLE"
              and decision["semantic_status"] == "PASS"
              and isinstance(decision["consistency_score"], int)
              and decision["consistency_score"] >= decision["thresholds"]["semantic_pass_threshold"]
              and decision["evidence_complete"] is True
              and isinstance(decision["confidence_score"], (int, float))
              and decision["confidence_score"] >= decision["thresholds"]["confidence_threshold"])
        if not ok:
            return False, f"{name}: ACCEPT_PASS emitted without full preconditions: {decision}"
    # invariant (3): a FAIL is never accepted
    if decision["analyzer_verdict"] == "FAIL" and route == "ACCEPT_PASS":
        return False, f"{name}: FAIL routed to ACCEPT_PASS"
    return True, f"{name}: {route} OK"


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for c in CASES:
            ok, msg = run_case(tmp, c)
            print(("PASS " if ok else "FAIL ") + msg)
            if not ok:
                failures.append(msg)
    print()
    if failures:
        print(f"=== {len(failures)}/{len(CASES)} cases FAILED ===")
        return 1
    print(f"=== all {len(CASES)} routing cases passed ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
