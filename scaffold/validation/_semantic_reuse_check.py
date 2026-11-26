#!/usr/bin/env python3
"""
Focused self-test for the Step-3 semantic-result input binding + reuse shortcut.

Verifies (Step-3 constraint #8):
  - Matching hashes + CONSISTENT  -> PASS, NO second model call (reuse).
  - Matching hashes + confident CONTRADICTED -> blocking [semantic] violation.
  - Modified feature.md           -> hash mismatch -> re-evaluate (no stale reuse).
  - Changed source text           -> hash mismatch -> re-evaluate (no stale reuse).
  - Missing/legacy(no hashes)/malformed artifact -> safe fallback (re-evaluate).
  - UNAVAILABLE                   -> existing non-blocking policy preserved.
  - Semantic model call count goes 2 -> 1 across a self-validate + FSM re-run.

Uses a STUB evaluator CLI bound via SEMANTIC_EVAL_CLI that counts invocations in
a file (COUNT_FILE) and returns a verdict chosen by STUB_VERDICT. No real model,
no network. Run: python3 _semantic_reuse_check.py  (exit 0 all pass, 1 fail).
"""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PASS = 0
FAIL = 0


def _expect(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}")


STUB = '''\
import os, sys, json
cf = os.environ.get("COUNT_FILE")
if cf:
    with open(cf, "a") as f:
        f.write("1")
verdict = os.environ.get("STUB_VERDICT", "CONSISTENT")
conf = float(os.environ.get("STUB_CONF", "0.9"))
sys.stdin.read()
print(json.dumps({"semantic_verdict": verdict, "confidence": conf,
                  "section_findings": [], "contradictions": (["x"] if verdict=="CONTRADICTED" else []),
                  "reasoning_summary": "stub"}))
'''


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "vfa", HERE / "validate_feature_author.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _count(cf):
    try:
        return len(Path(cf).read_text())
    except OSError:
        return 0


def main():
    print("=== semantic reuse-binding self-test ===")
    td = Path(tempfile.mkdtemp())
    stub = td / "stub.py"
    stub.write_text(STUB)
    art = td / "feature-semantic-evaluation.json"
    cf = td / "count.txt"
    os.environ["SEMANTIC_EVAL_CLI"] = f"{sys.executable} {stub}"
    os.environ["SEMANTIC_EVAL_MODEL"] = "stub-model"
    os.environ["COUNT_FILE"] = str(cf)
    os.environ["SEMANTIC_CONTRADICTION_THRESHOLD"] = "0.6"

    vfa = _load_module()
    deck = "SOURCE DECK TEXT about a feature."
    fmd = "# feature.md\nsome grounded claim."

    # 1. First call (agent self-validation): CONSISTENT, 1 model call, stamps hashes.
    os.environ["STUB_VERDICT"] = "CONSISTENT"
    cf.write_text("")
    v1 = vfa._semantic_second_opinion(deck, fmd, artifact_out=art)
    c1 = _count(cf)
    stamped = json.loads(art.read_text())
    _expect(v1 == [] and c1 == 1, "first pass CONSISTENT -> no violation, 1 model call")
    _expect(bool(stamped.get("feature_md_sha256")) and bool(stamped.get("source_text_sha256")),
            "artifact stamped with feature_md_sha256 + source_text_sha256")

    # 2. Second call (FSM re-run) identical inputs -> REUSE, NO new model call.
    v2 = vfa._semantic_second_opinion(deck, fmd, artifact_out=art)
    c2 = _count(cf)
    _expect(v2 == [] and c2 == 1, "matching hashes + CONSISTENT -> reuse, still 1 model call (2->1)")

    # 3. Matching hashes + confident CONTRADICTED -> blocking violation.
    os.environ["STUB_VERDICT"] = "CONTRADICTED"
    os.environ["STUB_CONF"] = "0.95"
    cf.write_text("")
    art.unlink(missing_ok=True)
    vbad = vfa._semantic_second_opinion(deck, fmd, artifact_out=art)   # fresh eval, stamps CONTRADICTED
    vbad2 = vfa._semantic_second_opinion(deck, fmd, artifact_out=art)  # reuse CONTRADICTED
    _expect(any("[semantic]" in x for x in vbad) and any("[semantic]" in x for x in vbad2)
            and _count(cf) == 1,
            "confident CONTRADICTED blocks on both fresh and reused (reuse applies same rule, 1 call)")

    # 4. Modified feature.md -> hash mismatch -> re-evaluate (no stale reuse).
    os.environ["STUB_VERDICT"] = "CONSISTENT"; os.environ["STUB_CONF"] = "0.9"
    cf.write_text("")
    vfa._semantic_second_opinion(deck, fmd, artifact_out=art)  # stamp for (deck, fmd)
    base = _count(cf)
    vfa._semantic_second_opinion(deck, fmd + "\nEDITED", artifact_out=art)  # changed feature.md
    _expect(_count(cf) == base + 1, "modified feature.md -> hash mismatch -> re-evaluate (no stale reuse)")

    # 5. Changed source text -> hash mismatch -> re-evaluate.
    cf.write_text("")
    vfa._semantic_second_opinion(deck, fmd, artifact_out=art)
    base = _count(cf)
    vfa._semantic_second_opinion(deck + " CHANGED", fmd, artifact_out=art)
    _expect(_count(cf) == base + 1, "changed source text -> hash mismatch -> re-evaluate")

    # 6. Legacy artifact (no hash fields) -> safe fallback (re-evaluate).
    art.write_text(json.dumps({"status": "EVALUATED", "semantic_verdict": "CONSISTENT",
                               "confidence": 0.9, "section_findings": [],
                               "evaluator_version": {"model": "old"}, "evaluated_at": "t"}))
    cf.write_text("")
    vfa._semantic_second_opinion(deck, fmd, artifact_out=art)
    _expect(_count(cf) == 1, "legacy artifact (no hashes) -> fallback re-evaluate")

    # 6b. Malformed artifact -> safe fallback.
    art.write_text("{ not json")
    cf.write_text("")
    vfa._semantic_second_opinion(deck, fmd, artifact_out=art)
    _expect(_count(cf) == 1, "malformed artifact -> fallback re-evaluate")

    # 7. UNAVAILABLE (unbound CLI) -> non-blocking, not reused as a judgment.
    saved = os.environ.pop("SEMANTIC_EVAL_CLI")
    art.unlink(missing_ok=True)
    vun = vfa._semantic_second_opinion(deck, fmd, artifact_out=art)
    unav = json.loads(art.read_text())
    _expect(vun == [] and unav.get("status") == "UNAVAILABLE",
            "UNAVAILABLE -> non-blocking policy preserved")
    # a persisted UNAVAILABLE is never reused as a verdict
    os.environ["SEMANTIC_EVAL_CLI"] = saved
    os.environ["STUB_VERDICT"] = "CONSISTENT"
    cf.write_text("")
    vfa._semantic_second_opinion(deck, fmd, artifact_out=art)
    _expect(_count(cf) == 1, "prior UNAVAILABLE artifact is NOT reused -> re-evaluate")

    print(f"\n=== semantic reuse self-test: {PASS} passed, {FAIL} failed ===")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
