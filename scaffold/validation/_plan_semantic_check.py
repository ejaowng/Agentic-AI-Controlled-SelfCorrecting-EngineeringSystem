#!/usr/bin/env python3
"""
Focused self-test for Step-4 independent Test Plan semantic evaluation + binding.

Covers (Step-4 constraint #8):
  - Valid plan + CONSISTENT review -> no violation (advisory).
  - Confirmed critical CONTRADICTED/UNSAFE (confident) -> blocking [plan-semantic].
  - UNSUPPORTED / low-confidence finding -> advisory, non-blocking.
  - UNAVAILABLE -> non-blocking.
  - Matching fingerprints -> reuse, NO second model call.
  - Modified plan or feature inputs -> fresh evaluation (no stale reuse).
  - Semantic model call count assertions.
  - Feature-independent (no feature/MO/role hardcoded in the helper).

Uses a STUB SEMANTIC_EVAL_CLI that counts invocations (COUNT_FILE) and returns a
verdict chosen by STUB_VERDICT/STUB_CONF. No real model/network.
Run: python3 _plan_semantic_check.py  (exit 0 all pass, 1 fail).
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
    open(cf, "a").write("1")
v = os.environ.get("STUB_VERDICT", "CONSISTENT")
conf = float(os.environ.get("STUB_CONF", "0.9"))
sys.stdin.read()
dims = [{"dimension":"REQUIREMENT_COVERAGE","status":("CONTRADICTED" if v in ("CONTRADICTED","UNSAFE") else ("UNSUPPORTED" if v=="UNSUPPORTED" else "OK")),"rationale":"stub"}]
print(json.dumps({"semantic_verdict": v, "confidence": conf, "dimension_findings": dims,
                  "contradictions": (["c"] if v in ("CONTRADICTED","UNSAFE") else []),
                  "unsupported_items": (["u"] if v=="UNSUPPORTED" else []),
                  "reasoning_summary":"stub"}))
'''


def _load_vtp():
    # validate_test_planner imports memory_attention + mo_ownership from HERE
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    spec = importlib.util.spec_from_file_location("vtp", HERE / "validate_test_planner.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _count(cf):
    try:
        return len(Path(cf).read_text())
    except OSError:
        return 0


def _mk_mission(td):
    """Minimal mission layout: feature.md, TestGoal.md, validation/feature-requirements.json,
    results/test-plan.json. Returns (mission_dir, plan_path)."""
    m = Path(td)
    (m / "validation").mkdir(parents=True, exist_ok=True)
    (m / "results").mkdir(parents=True, exist_ok=True)
    (m / "feature.md").write_text("# feature\n## Goal / Objective\nverify behaviour X on the node.\n")
    (m / "TestGoal.md").write_text("Verify behaviour X.\n")
    (m / "validation" / "feature-requirements.json").write_text(json.dumps({
        "schema": "feature-requirements/v1", "feature_id": "F1",
        "test_goal": {"value": "verify behaviour X", "source": "PREFILLED_GOAL"},
        "requirements": [{"id": "REQ-001", "statement": "exercise X", "importance": "CRITICAL",
                          "in_scope": True, "source_refs": ["slide 1"], "covered_by_sections": ["goal"]}]
    }))
    plan = {"status": "CONTINUE", "test_steps": [
        {"step_id": "1.1", "action": "get MO=a attr", "expected_result": "r", "evidence": "e"}]}
    p = m / "results" / "test-plan.json"
    p.write_text(json.dumps(plan))
    return m, p


def main():
    print("=== plan independent-semantic self-test ===")
    td = Path(tempfile.mkdtemp())
    stub = td / "stub.py"; stub.write_text(STUB)
    cf = td / "count.txt"
    os.environ["SEMANTIC_EVAL_CLI"] = f"{sys.executable} {stub}"
    os.environ["SEMANTIC_EVAL_MODEL"] = "stub-model"
    os.environ["COUNT_FILE"] = str(cf)
    os.environ["SEMANTIC_CONTRADICTION_THRESHOLD"] = "0.6"

    vtp = _load_vtp()
    mission, plan_path = _mk_mission(td / "mission")
    vtp.MISSION_DIR = mission  # point the helper at our temp mission
    art_out = mission / "results" / "plan-semantic-evaluation.json"

    # 1. CONSISTENT -> no violation, 1 call, stamps 4 fingerprints.
    os.environ["STUB_VERDICT"] = "CONSISTENT"; cf.write_text("")
    v = vtp._plan_semantic_second_opinion(plan_path, json.loads(plan_path.read_text()))
    a = json.loads(art_out.read_text())
    _expect(v == [] and _count(cf) == 1, "valid plan + CONSISTENT -> no violation, 1 model call")
    _expect(all(a.get(k) for k in ("feature_md_sha256", "requirements_sha256",
                                   "test_goal_sha256", "plan_sha256")),
            "artifact stamped with all four input fingerprints")

    # 2. Matching inputs -> reuse, NO new call.
    v2 = vtp._plan_semantic_second_opinion(plan_path, json.loads(plan_path.read_text()))
    _expect(v2 == [] and _count(cf) == 1, "matching fingerprints -> reuse, still 1 call")

    # 3. Confident CONTRADICTED -> blocking.
    os.environ["STUB_VERDICT"] = "CONTRADICTED"; os.environ["STUB_CONF"] = "0.95"
    art_out.unlink(missing_ok=True); cf.write_text("")
    vb = vtp._plan_semantic_second_opinion(plan_path, json.loads(plan_path.read_text()))
    _expect(any("[plan-semantic]" in x for x in vb), "confident CONTRADICTED -> blocking violation")

    # 3b. Confident UNSAFE -> blocking.
    os.environ["STUB_VERDICT"] = "UNSAFE"; os.environ["STUB_CONF"] = "0.9"
    art_out.unlink(missing_ok=True)
    vu = vtp._plan_semantic_second_opinion(plan_path, json.loads(plan_path.read_text()))
    _expect(any("[plan-semantic]" in x and "UNSAFE" in x for x in vu), "confident UNSAFE -> blocking")

    # 4. UNSUPPORTED -> advisory, non-blocking.
    os.environ["STUB_VERDICT"] = "UNSUPPORTED"; os.environ["STUB_CONF"] = "0.9"
    art_out.unlink(missing_ok=True)
    vus = vtp._plan_semantic_second_opinion(plan_path, json.loads(plan_path.read_text()))
    _expect(vus == [], "UNSUPPORTED -> advisory, non-blocking")

    # 4b. Low-confidence CONTRADICTED -> advisory (missing-info is not a proven block).
    os.environ["STUB_VERDICT"] = "CONTRADICTED"; os.environ["STUB_CONF"] = "0.3"
    art_out.unlink(missing_ok=True)
    vlc = vtp._plan_semantic_second_opinion(plan_path, json.loads(plan_path.read_text()))
    _expect(vlc == [], "low-confidence CONTRADICTED -> advisory, non-blocking")

    # 5. Modified plan -> fresh evaluation (fingerprint change).
    os.environ["STUB_VERDICT"] = "CONSISTENT"; os.environ["STUB_CONF"] = "0.9"
    art_out.unlink(missing_ok=True); cf.write_text("")
    vtp._plan_semantic_second_opinion(plan_path, json.loads(plan_path.read_text()))  # stamp
    base = _count(cf)
    newplan = json.loads(plan_path.read_text()); newplan["test_steps"][0]["action"] = "get MO=b attr"
    plan_path.write_text(json.dumps(newplan))
    vtp._plan_semantic_second_opinion(plan_path, newplan)
    _expect(_count(cf) == base + 1, "modified plan -> fresh evaluation (no stale reuse)")

    # 5b. Modified feature input -> fresh evaluation.
    cf.write_text("")
    vtp._plan_semantic_second_opinion(plan_path, newplan)  # stamp current
    base = _count(cf)
    (mission / "feature.md").write_text("# feature\n## Goal / Objective\nverify behaviour X CHANGED.\n")
    vtp._plan_semantic_second_opinion(plan_path, newplan)
    _expect(_count(cf) == base + 1, "modified feature input -> fresh evaluation")

    # 6. UNAVAILABLE -> non-blocking.
    saved = os.environ.pop("SEMANTIC_EVAL_CLI")
    art_out.unlink(missing_ok=True)
    vun = vtp._plan_semantic_second_opinion(plan_path, newplan)
    au = json.loads(art_out.read_text())
    _expect(vun == [] and au.get("status") == "UNAVAILABLE", "UNAVAILABLE -> non-blocking")
    os.environ["SEMANTIC_EVAL_CLI"] = saved

    print(f"\n=== plan semantic self-test: {PASS} passed, {FAIL} failed ===")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
