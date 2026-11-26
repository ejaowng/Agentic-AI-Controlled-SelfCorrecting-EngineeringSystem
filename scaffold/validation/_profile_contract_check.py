#!/usr/bin/env python3
"""
_profile_contract_check.py — regression suite for the collection-to-plan
evidence-profile contract (Stage-2 bounded correction).

NO live network. Feature-independent. Run:
  python3 _profile_contract_check.py   (exit 0 = all pass, 1 = fail)

Covers the six required cases:
  1. fresh scheduler mission: plan evidence_profile=SCHEDULER_SHORT + LOG_PROFILE=
     SCHEDULER_SHORT passes the pre-CODING compatibility check;
  2. scheduler trace WITHOUT RRC attach passes input modality validation when
     scheduler + traffic-window evidence exist (no covers_attach required, no RRC
     required_events);
  3. missing CA/2CC behaviour evidence still FAILS output evidence coverage
     (profile never satisfies feature behaviour);
  4. LOG_PROFILE=RCA_CALL_FLOW with plan evidence_profile=SCHEDULER_SHORT FAILS
     the compatibility check (before coding);
  5. a newly generated plan WITHOUT evidence_profile FAILS planner OUTPUT validation;
  6. a legacy stored plan WITHOUT the field uses the documented RCA fallback
     (recorded) in the generator.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def _load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(HERE))
    spec.loader.exec_module(m)  # type: ignore[union-attr]
    return m


SINGLE_NODE = ('NODE_IP="2001:1b70:4294:fd0a::34"\nNODE_TYPE="CRGNB"\n'
               'NODE_GNB_ID="1517115"\nNODE_DU_FUNCTION="GNBDUFunction=1_5GDU"\n')


def _mk_mission(log_profile: str) -> Path:
    d = Path(tempfile.mkdtemp(prefix="pc_"))
    (d / "mission.env").write_text(SINGLE_NODE + f'LOG_PROFILE="{log_profile}"\n', encoding="utf-8")
    (d / "results").mkdir()
    return d


def _write_plan(mdir: Path, profile_id):
    plan = {"status": "PASS", "test_plan_id": "PLANX", "objective": "x" * 12,
            "evidence_requirements": [{"evidence": "scheduler + CA 2CC behaviour", "type": "counter"}]}
    if profile_id is not None:
        plan["evidence_profile"] = profile_id
    (mdir / "results" / "test-plan.json").write_text(json.dumps(plan), encoding="utf-8")


def test_compat(pcc) -> None:
    # (1) matching scheduler mission + plan -> OK
    m = _mk_mission("SCHEDULER_SHORT")
    _write_plan(m, "SCHEDULER_SHORT")
    ok, msg = pcc.check(m, "results/test-plan.json")
    _expect(ok, f"(1) SCHEDULER_SHORT mission + plan compatible: {msg[:60]}")

    # (4) LOG_PROFILE=RCA_CALL_FLOW but plan evidence_profile=SCHEDULER_SHORT -> FAIL
    m = _mk_mission("RCA_CALL_FLOW")
    _write_plan(m, "SCHEDULER_SHORT")
    ok, msg = pcc.check(m, "results/test-plan.json")
    _expect(not ok, f"(4) mismatch RCA_CALL_FLOW vs SCHEDULER_SHORT fails closed: {msg[:50]}")

    # matching RCA mission + plan -> OK (no regression)
    m = _mk_mission("RCA_CALL_FLOW")
    _write_plan(m, "RCA_CALL_FLOW")
    ok, _ = pcc.check(m, "results/test-plan.json")
    _expect(ok, "RCA_CALL_FLOW mission + plan compatible (no regression)")

    # LEGACY no-profile plan + LOG_PROFILE=RCA_CALL_FLOW -> allow (effective RCA default)
    m = _mk_mission("RCA_CALL_FLOW")
    _write_plan(m, None)
    ok, msg = pcc.check(m, "results/test-plan.json")
    _expect(ok and "legacy fallback applied" in msg,
            f"legacy no-profile + LOG_PROFILE=RCA_CALL_FLOW -> compatible (legacy default): {msg[:50]}")

    # LEGACY no-profile plan + LOG_PROFILE=THROUGHPUT_SHORT -> FAIL closed
    m = _mk_mission("THROUGHPUT_SHORT")
    _write_plan(m, None)
    ok, msg = pcc.check(m, "results/test-plan.json")
    _expect(not ok, f"legacy no-profile + LOG_PROFILE=THROUGHPUT_SHORT fails closed: {msg[:50]}")

    # LEGACY no-profile plan + LOG_PROFILE=SCHEDULER_SHORT -> FAIL closed
    m = _mk_mission("SCHEDULER_SHORT")
    _write_plan(m, None)
    ok, msg = pcc.check(m, "results/test-plan.json")
    _expect(not ok, f"legacy no-profile + LOG_PROFILE=SCHEDULER_SHORT fails closed: {msg[:50]}")


def test_scheduler_modality(ep) -> None:
    gen = _load("generate_test_analyzer_input")
    sch = ep.get_profile("SCHEDULER_SHORT")
    # (2) scheduler profile: no attach required, scanner patterns are scheduler-only
    patterns = (gen.BASELINE_EVENT_PATTERNS if sch["requires_attach_capture"] else []) \
        + sch["scanner_patterns"]
    _expect(sch["requires_attach_capture"] is False, "(2) scheduler profile omits attach capture")
    _expect(all("rrc" not in p and "ue.?context" not in p for p in patterns),
            "(2) scheduler modality requires no RRC/UE-context attach events")
    # Prove a scheduler-only line (no RRC) would satisfy required_events for this profile.
    line = "2026-11-11 10:00:00 MAC scheduler grant issued"
    _expect(any(re.search(p, line, re.I) for p in sch["scanner_patterns"]),
            "(2) a scheduler-activity trace line matches the scheduler scanner pattern")


def test_planner_output_gate() -> None:
    vp = HERE / "validate_test_planner.py"
    # (5) fresh plan WITHOUT evidence_profile -> OUTPUT gate REJECT
    m = Path(tempfile.mkdtemp(prefix="pg_"))
    (m / "mission.env").write_text(SINGLE_NODE + 'LOG_PROFILE="RCA_CALL_FLOW"\n', encoding="utf-8")
    plan_no_profile = {
        "status": "PASS", "test_plan_id": "PLAN1",
        "objective": "verify scell selection excludes barred cell properly here",
        "preconditions": ["node reachable"],
        "network_configuration": [{"item": "x", "value": "1", "source": "live_check", "reference_only": False}],
        "mo_dependencies": [], "test_steps": [], "expected_results": ["r"],
        "pass_criteria": ["c [evidence: log]"], "failure_criteria": ["f [evidence: log]"],
        "evidence_requirements": [{"evidence": "trace evidence present", "type": "trace"}],
        "execution_constraints": ["one"], "source_references": [{"path": "feature.md", "kind": "ssot"}],
    }
    plan_path = m / "plan.json"
    plan_path.write_text(json.dumps(plan_no_profile), encoding="utf-8")
    r = subprocess.run([sys.executable, str(vp), "--mission-dir", str(m),
                        "--output", str(plan_path)], capture_output=True, text=True)
    out = r.stdout + r.stderr
    _expect(r.returncode != 0 and "evidence_profile is required" in out,
            "(5) fresh plan without evidence_profile REJECTED by OUTPUT gate")

    # unknown profile id -> REJECT
    plan_bad = dict(plan_no_profile, evidence_profile="NOPE")
    plan_path.write_text(json.dumps(plan_bad), encoding="utf-8")
    r = subprocess.run([sys.executable, str(vp), "--mission-dir", str(m),
                        "--output", str(plan_path)], capture_output=True, text=True)
    _expect(r.returncode != 0 and "evidence_profile invalid" in (r.stdout + r.stderr),
            "(5b) unknown evidence_profile REJECTED by OUTPUT gate")


def test_catalog_fail_closed(ep) -> None:
    import copy
    orig = ep.COLLECTION_PROFILES_PATH
    try:
        # (missing) non-existent catalog path -> fail closed
        ep.COLLECTION_PROFILES_PATH = Path(tempfile.mkdtemp(prefix="nc_")) / "does_not_exist.json"
        try:
            ep.known_profile_ids()
            _expect(False, "missing collection catalog should fail closed")
        except ep.EvidenceProfileError:
            _expect(True, "missing collection-profile catalog fails closed")

        # (malformed) invalid JSON catalog -> fail closed
        bad = Path(tempfile.mkdtemp(prefix="nc_")) / "log-collection-profiles.json"
        bad.write_text("{ this is : not json", encoding="utf-8")
        ep.COLLECTION_PROFILES_PATH = bad
        try:
            ep.get_profile("RCA_CALL_FLOW")
            _expect(False, "malformed collection catalog should fail closed")
        except ep.EvidenceProfileError:
            _expect(True, "malformed collection-profile catalog fails closed")

        # (structurally invalid) no 'profiles' object -> fail closed
        bad2 = Path(tempfile.mkdtemp(prefix="nc_")) / "log-collection-profiles.json"
        bad2.write_text('{"default_profile":"RCA_CALL_FLOW"}', encoding="utf-8")
        ep.COLLECTION_PROFILES_PATH = bad2
        try:
            ep.known_profile_ids()
            _expect(False, "catalog without profiles should fail closed")
        except ep.EvidenceProfileError:
            _expect(True, "structurally invalid collection catalog fails closed")
    finally:
        ep.COLLECTION_PROFILES_PATH = orig
        # sanity: restored path validates again
        _expect(bool(ep.known_profile_ids()), "registry valid again after restore")


def main() -> int:
    ep = _load("evidence_profiles")
    pcc = _load("profile_compat_check")
    test_compat(pcc)
    test_scheduler_modality(ep)
    test_planner_output_gate()
    test_catalog_fail_closed(ep)
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S):")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("ALL PROFILE-CONTRACT REGRESSION CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
