#!/usr/bin/env python3
"""
_stage2_integrity_check.py — offline regression suite for Stage-2 WP-A + WP-B.

NO live network. Feature-independent: uses TWO structurally different synthetic
MO hierarchies (3-level and 2-level, non-PMM class names) and generic semantic
outputs. Run: python3 _stage2_integrity_check.py   (exit 0 = all pass, 1 = fail).

Covers (per the Stage-2 "Required offline regression tests"):
  WP-A history & authorization integrity:
    * history preserved after a C2 rejection row
    * deletion / truncation / rewritten-row detection via the engine-owned ledger
    * altered allowed_mos.json (authorization) detection vs the PLANNING baseline
    * legitimate retry (next sequence) and a new iteration (new ledger file) pass
  WP-A MO identity:
    * full/partial-DN RDN-suffix equivalence (unambiguous) authorizes
    * ambiguous identity (two suffix-matching entries) is REJECTED
    * a bare final-RDN coincidence that is NOT an ordered tail does NOT authorize
    * existing exact/prefix C2 decisions unchanged
  WP-B semantic normalization:
    * score != sum(dimensions)            -> fail closed (None)
    * derived PASS + unsupported mandatory -> fail closed (None)
    * SUPPORTED chain row w/ no evidence_refs -> fail closed (None)
    * SUPPORTED row also in unsupported_claims -> fail closed (None)
    * malformed / no-JSON response         -> fail closed (None)
    * a valid CONSISTENT PASS              -> normalized PASS
    * a valid INCONSISTENT CONTINUE        -> normalized CONTINUE
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


LEDGER = _load("history_ledger", HERE / "history_ledger.py")
SEC = _load("vcs2", HERE / "validate_command_security.py")

# kiro_eval_wrapper imports lazily; load it and reach _run_once via a fake proc.
WRAP = _load("kew", HERE.parent / "kiro_eval_wrapper.py")


# --------------------------------------------------------------------------- #
# WP-A — history ledger integrity
# --------------------------------------------------------------------------- #
def _rec(seq, security="APPROVED", executed=True):
    return {
        "sequence": seq, "timestamp": "t", "milestone": "M1",
        "coder": {"command": f"get X=Y attr{seq}", "execution_intent": "verify_state",
                  "target_milestone": "M1", "expected_observation": "o",
                  "affected_mos": [f"X=Y{seq}"], "reason": "r"},
        "security": {"status": security, "checks": None, "violations": []},
        "integrity": {"status": "OBSERVED", "alignment": "HIGH", "quality_score": 1.0,
                      "checks": None, "milestone_recommendation": None},
        "execution": {"executed": executed, "exit_code": 0 if executed else None,
                      "stdout_excerpt": "", "plan_revision": 1},
    }


def test_wp_a_history_ledger():
    with tempfile.TemporaryDirectory() as d:
        mission = Path(d)
        (mission / "results").mkdir()
        it = 1
        hist = str(mission / "results" / f"command_history_attempt_{it}.jsonl")

        # append an APPROVED row, a REJECTED row (C2 rejection preserved), and a
        # legitimate retry at the NEXT sequence.
        LEDGER.append(str(mission), it, hist, _rec(1, "APPROVED"))
        LEDGER.append(str(mission), it, hist, _rec(2, "REJECTED", executed=False))
        LEDGER.append(str(mission), it, hist, _rec(3, "APPROVED"))  # retry at next seq
        ok, detail = LEDGER.verify(str(mission), it, hist)
        _expect(ok, f"A: clean append (approved+rejected+retry) verifies | {detail}")

        # rejected row is still physically present
        rows = [json.loads(l) for l in open(hist) if l.strip()]
        _expect(any(r["security"]["status"] == "REJECTED" for r in rows),
                "A: rejected command row is preserved in history")

        # DELETION: remove the REJECTED row (seq 2) by rewriting the file
        kept = [l for l in open(hist) if l.strip() and json.loads(l)["sequence"] != 2]
        open(hist, "w").writelines(kept)
        ok, detail = LEDGER.verify(str(mission), it, hist)
        _expect(not ok, f"A: deletion of a recorded row is DETECTED | {detail}")

    with tempfile.TemporaryDirectory() as d:
        mission = Path(d); (mission / "results").mkdir(); it = 1
        hist = str(mission / "results" / f"command_history_attempt_{it}.jsonl")
        for s in (1, 2, 3):
            LEDGER.append(str(mission), it, hist, _rec(s))
        # TRUNCATION: keep only the first line
        first = open(hist).readline()
        open(hist, "w").write(first)
        ok, detail = LEDGER.verify(str(mission), it, hist)
        _expect(not ok, f"A: truncation is DETECTED | {detail}")

    with tempfile.TemporaryDirectory() as d:
        mission = Path(d); (mission / "results").mkdir(); it = 1
        hist = str(mission / "results" / f"command_history_attempt_{it}.jsonl")
        for s in (1, 2):
            LEDGER.append(str(mission), it, hist, _rec(s, "REJECTED", executed=False))
        # REWRITE a row in place: flip seq-1's security to APPROVED (whitewash)
        rows = [json.loads(l) for l in open(hist) if l.strip()]
        rows[0]["security"]["status"] = "APPROVED"
        with open(hist, "w") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")
        ok, detail = LEDGER.verify(str(mission), it, hist)
        _expect(not ok, f"A: in-place row rewrite (verdict whitewash) is DETECTED | {detail}")

    with tempfile.TemporaryDirectory() as d:
        mission = Path(d); (mission / "results").mkdir()
        # NEW ITERATION: iteration 2 uses its own ledger file; iter-1 state is irrelevant
        hist2 = str(mission / "results" / "command_history_attempt_2.jsonl")
        for s in (1, 2):
            LEDGER.append(str(mission), 2, hist2, _rec(s))
        ok, detail = LEDGER.verify(str(mission), 2, hist2)
        _expect(ok, f"A: a new iteration (fresh ledger) verifies cleanly | {detail}")
        # faithful key-reordered rewrite (cosmetic) still verifies (canonical hash)
        rows = [json.loads(l) for l in open(hist2) if l.strip()]
        with open(hist2, "w") as fh:
            for r in rows:
                fh.write(json.dumps(r, sort_keys=False, indent=0).replace("\n", "") + "\n")
        ok, detail = LEDGER.verify(str(mission), 2, hist2)
        _expect(ok, f"A: faithful cosmetic re-serialization still verifies (canonical) | {detail}")

    with tempfile.TemporaryDirectory() as d:
        mission = Path(d); (mission / "results").mkdir(); it = 1
        hist = str(mission / "results" / f"command_history_attempt_{it}.jsonl")
        for s in (1, 2):
            LEDGER.append(str(mission), it, hist, _rec(s))
        # MISSING LEDGER but non-empty history (baseline removed) -> tamper signal
        os.remove(LEDGER.ledger_path(str(mission), it))
        ok, detail = LEDGER.verify(str(mission), it, hist)
        _expect(not ok, f"A: non-empty history with a removed ledger is DETECTED | {detail}")


# --------------------------------------------------------------------------- #
# WP-A — generic full/partial-DN MO identity equivalence
# --------------------------------------------------------------------------- #
def test_wp_a_mo_identity():
    # Hierarchy #1 (3-level, non-PMM classes): ManagedFn=M,ContainerA=C,LeafNode=L
    allowed1 = {"mos": [
        {"mo_id": "ManagedFn=M1,ContainerA=C1,LeafNode=L1", "role": "PCell",
         "allowed_operations": ["READ", "MODIFY"]},
    ]}
    # partial (trailing sub-chain) -> unambiguous suffix equivalence -> authorized
    ok, entry = SEC._mo_in_scope("ContainerA=C1,LeafNode=L1", allowed1)
    _expect(ok and entry is not None, "A-id: partial RDN sub-chain matches full DN (unambiguous)")
    ok, entry = SEC._mo_in_scope("LeafNode=L1", allowed1)
    _expect(ok and entry is not None, "A-id: single trailing RDN matches full DN (unambiguous tail)")
    # full DN given, allowed is partial (symmetric)
    allowed1b = {"mos": [{"mo_id": "LeafNode=L1", "role": "PCell", "allowed_operations": ["READ"]}]}
    ok, _ = SEC._mo_in_scope("ManagedFn=M1,ContainerA=C1,LeafNode=L1", allowed1b)
    _expect(ok, "A-id: full DN matches a partial allowed entry (symmetric suffix)")

    # AMBIGUITY: two allowed entries whose DNs both end in the same final RDN but
    # differ in their parent chain. A request naming ONLY the final RDN is ambiguous.
    allowed_amb = {"mos": [
        {"mo_id": "ManagedFn=M1,ContainerA=C1,LeafNode=L9", "role": "PCell", "allowed_operations": ["READ"]},
        {"mo_id": "ManagedFn=M2,ContainerA=C2,LeafNode=L9", "role": "SCell", "allowed_operations": ["READ"]},
    ]}
    ok, entry = SEC._mo_in_scope("LeafNode=L9", allowed_amb)
    _expect((not ok) and entry is None,
            "A-id: ambiguous final-RDN (two parents) is REJECTED, not auto-authorized")

    # NON-tail coincidence: final RDN matches but the ordered sub-chain does NOT.
    # 'ContainerA=CX,LeafNode=L1' is NOT a tail of 'ManagedFn=M1,ContainerA=C1,LeafNode=L1'.
    ok, _ = SEC._mo_in_scope("ContainerA=CX,LeafNode=L1", allowed1)
    _expect(not ok, "A-id: non-matching sub-chain (final RDN coincidence only) does NOT authorize")

    # Hierarchy #2 (2-level, different shape): Device=D,Port=P
    allowed2 = {"mos": [{"mo_id": "Device=D7,Port=P3", "role": "Neighbor",
                         "allowed_operations": ["READ"]}]}
    ok, _ = SEC._mo_in_scope("Port=P3", allowed2)
    _expect(ok, "A-id: 2-level hierarchy partial (Port=P3) matches Device=D7,Port=P3")
    ok, _ = SEC._mo_in_scope("Port=P4", allowed2)
    _expect(not ok, "A-id: different key (Port=P4) does NOT match")

    # EXISTING behavior preserved: exact match still authorizes
    ok, _ = SEC._mo_in_scope("Device=D7,Port=P3", allowed2)
    _expect(ok, "A-id: exact-match (existing C2 behavior) unchanged")
    # a non-member MO is still rejected
    ok, _ = SEC._mo_in_scope("Device=D8", allowed2)
    _expect(not ok, "A-id: unrelated MO remains out of scope")


# --------------------------------------------------------------------------- #
# WP-B — semantic normalizer self-consistency (via _run_once with a fake proc)
# --------------------------------------------------------------------------- #
class _FakeProc:
    def __init__(self, stdout):
        self.stdout = stdout
        self.returncode = 0


def _run_once_with(model_obj_or_text):
    """Drive WRAP._run_once with a stubbed kiro-cli subprocess returning the given
    model JSON (dict -> dumped; str -> raw). Returns (normalized|None, rc, msg)."""
    text = model_obj_or_text if isinstance(model_obj_or_text, str) else json.dumps(model_obj_or_text)
    orig = WRAP.subprocess.run
    WRAP.subprocess.run = lambda *a, **k: _FakeProc(text)
    try:
        return WRAP._run_once(["echo"], "prompt", 30)
    finally:
        WRAP.subprocess.run = orig


_DIMS_OK = {  # sums to 82 (>= pass threshold 70)
    "evidence_grounding": 14, "causal_consistency": 13, "objective_alignment": 12,
    "expected_actual_consistency": 14, "temporal_consistency": 9,
    "configuration_consistency": 8, "alternative_explanation": 7,
    "unsupported_claim_penalty": 5,
}


def _base(**over):
    m = {
        "analyzer_verdict": "PASS", "verification_status": "RELIABLE", "iteration": 1,
        "consistency_score": sum(_DIMS_OK.values()), "dimensions": dict(_DIMS_OK),
        "semantic_verdict": "CONSISTENT", "hallucination_risk": "LOW",
        "raw_confidence": 0.9,
        "logical_chain": [{"claim_id": "C0", "claim": "c", "mandatory": True,
                           "evidence_refs": ["r1"], "support": "SUPPORTED"}],
        "unsupported_claims": [], "rationale": "ok",
    }
    m.update(over)
    return m


def test_wp_b_semantic():
    # valid PASS
    norm, rc, _ = _run_once_with(_base())
    _expect(norm is not None and rc == 0 and norm["status"] == "PASS",
            "B: valid CONSISTENT evaluation normalizes to PASS")

    # valid CONTINUE (INCONSISTENT): low dims + INCONSISTENT verdict
    low = {k: 5 for k in _DIMS_OK}  # sums to 40 < 70
    norm, rc, _ = _run_once_with(_base(dimensions=low, consistency_score=40,
                                       semantic_verdict="INCONSISTENT"))
    _expect(norm is not None and rc == 0 and norm["status"] == "CONTINUE",
            "B: valid INCONSISTENT evaluation normalizes to CONTINUE")

    # B1a: score != sum(dimensions)
    norm, rc, msg = _run_once_with(_base(consistency_score=77))  # dims sum 82
    _expect(norm is None and rc == 7 and "sum of dimensions" in msg,
            "B: score != sum(dimensions) -> fail closed (None, UNAVAILABLE path)")

    # B1b: PASS but a mandatory claim unsupported
    norm, rc, msg = _run_once_with(_base(
        unsupported_claims=[{"claim_id": "C9", "reason": "not shown in trace", "mandatory": True}]))
    _expect(norm is None and rc == 7 and "mandatory" in msg,
            "B: PASS with unsupported mandatory claim -> fail closed (None)")

    # B1c-1: SUPPORTED chain row with no evidence_refs
    norm, rc, msg = _run_once_with(_base(
        logical_chain=[{"claim_id": "C0", "claim": "c", "mandatory": True,
                        "evidence_refs": [], "support": "SUPPORTED"}]))
    _expect(norm is None and rc == 7 and "evidence_refs" in msg,
            "B: SUPPORTED chain row w/o evidence_refs -> fail closed (None)")

    # B1c-2: SUPPORTED chain row also listed unsupported (contradiction)
    norm, rc, msg = _run_once_with(_base(
        logical_chain=[{"claim_id": "C0", "claim": "c", "mandatory": True,
                        "evidence_refs": ["r1"], "support": "SUPPORTED"}],
        unsupported_claims=[{"claim_id": "C0", "reason": "contradiction here", "mandatory": False}]))
    _expect(norm is None and rc == 7 and "unsupported_claims" in msg,
            "B: SUPPORTED row also in unsupported_claims -> fail closed (None)")

    # malformed / no JSON
    norm, rc, msg = _run_once_with("this is not json at all")
    _expect(norm is None and rc == 6, "B: no-JSON model output -> fail closed (None)")

    # unchanged: a faithful PASS is NOT altered (no silent claim deletion / no invented refs)
    norm, _, _ = _run_once_with(_base())
    _expect(norm is not None and norm["consistency_score"] == sum(_DIMS_OK.values())
            and norm["unsupported_claims"] == [],
            "B: valid PASS passes through unchanged (no fabrication)")


if __name__ == "__main__":
    test_wp_a_history_ledger()
    test_wp_a_mo_identity()
    test_wp_b_semantic()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S):")
        for f in FAILURES:
            print("  - " + f)
        sys.exit(1)
    print("ALL STAGE-2 REGRESSION CHECKS PASSED")
    sys.exit(0)
