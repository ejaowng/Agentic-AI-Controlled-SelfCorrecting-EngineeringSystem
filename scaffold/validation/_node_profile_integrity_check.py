#!/usr/bin/env python3
"""
_node_profile_integrity_check.py — offline regression suite for the Stage-2
multi-node resolver + typed code-owned evidence-profile scanner patterns.

NO live network. Feature-independent. Uses the EXACT repeated-field CRGNB/MSRBS
mission.env layout from the approved scope, plus synthetic profiles/plans.

Run: python3 _node_profile_integrity_check.py   (exit 0 = all pass, 1 = fail).

Covers:
  Node inventory (shared resolver, fail-closed):
    * repeated-field two-block mission.env: each node selected in turn by TARGET_NODE_GNB_ID
    * missing TARGET_NODE_GNB_ID on multi-node -> fail closed
    * unknown TARGET_NODE_GNB_ID -> fail closed
    * duplicate NODE_GNB_ID across blocks -> fail closed (ambiguous)
    * malformed/incomplete node block -> fail closed
    * legacy single-node (no selector) -> resolves unchanged
    * write_resolved_env emits only the four resolved NODE_* values
  Evidence profiles (code-owned registry; typed, not free-text):
    * known profile ids resolve; RCA_CALL_FLOW requires attach, SCHEDULER_SHORT/THROUGHPUT_SHORT do not
    * SCHEDULER_SHORT establishes scheduler modality but NOT CA/2CC
    * unknown profile id -> fail closed
  Generator scanner-pattern sourcing (no feature.md / no free-text):
    * _feature_event_patterns is REMOVED
    * patterns come from the registry keyed by the plan's evidence_profile
    * free-text evidence_requirements[].evidence (e.g. "RCA_CALL_FLOW") yields NO pattern
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def _load(mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, HERE / f"{mod_name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(HERE))
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


# Exact repeated-field layout from the approved scope.
TWO_NODE_ENV = '''# Mission multi-node
MOSHELL_HOST="10.0.0.1"

# Node 1 - CRGNB
NODE_IP="2001:1B70:4294:FD0A::2D"
NODE_TYPE="CRGNB"
NODE_GNB_ID="1687110"
NODE_DU_FUNCTION="GNBDUFunction=16871103001_5GDU_PLDL10"

# Node 2 - MSRBS
NODE_IP="2001:1b70:4294:fd11::22"
NODE_TYPE="MSRBS"
NODE_GNB_ID="1170"
NODE_DU_FUNCTION="GNBDUFunction=11700001_5GDU_BS1170"
'''

SINGLE_NODE_ENV = '''MOSHELL_HOST="10.0.0.1"
NODE_IP="2001:1b70:4294:fd0a::34"
NODE_TYPE="CRGNB"
NODE_GNB_ID="1517115"
NODE_DU_FUNCTION="GNBDUFunction=15171153001_5GDU_PLDL15"
'''


def _write_env(text: str) -> Path:
    d = Path(tempfile.mkdtemp(prefix="np_"))
    p = d / "mission.env"
    p.write_text(text, encoding="utf-8")
    return p


def test_node_inventory(ni) -> None:
    # Two-node: select CRGNB
    env = _write_env(TWO_NODE_ENV + '\nTARGET_NODE_GNB_ID="1687110"\n')
    r = ni.resolve_target_node(env)
    _expect(r["gnb_id"] == "1687110" and r["type"] == "CRGNB"
            and r["ip"] == "2001:1B70:4294:FD0A::2D", "two-node selects CRGNB by selector")

    # Two-node: select MSRBS (proves selection is by selector, not position)
    env = _write_env(TWO_NODE_ENV + '\nTARGET_NODE_GNB_ID="1170"\n')
    r = ni.resolve_target_node(env)
    _expect(r["gnb_id"] == "1170" and r["type"] == "MSRBS", "two-node selects MSRBS by selector")

    # Parser preserves BOTH records (not collapsed to first/last)
    blocks = ni.parse_node_blocks(_write_env(TWO_NODE_ENV))
    _expect(len(blocks) == 2
            and {b["NODE_GNB_ID"] for b in blocks} == {"1687110", "1170"},
            "parser preserves both repeated node records")

    # Multi-node, no selector -> fail closed
    try:
        ni.resolve_target_node(_write_env(TWO_NODE_ENV))
        _expect(False, "multi-node without selector should fail closed")
    except ni.NodeInventoryError:
        _expect(True, "multi-node without selector fails closed")

    # Unknown selector -> fail closed
    try:
        ni.resolve_target_node(_write_env(TWO_NODE_ENV + '\nTARGET_NODE_GNB_ID="9999"\n'))
        _expect(False, "unknown selector should fail closed")
    except ni.NodeInventoryError:
        _expect(True, "unknown selector fails closed")

    # Duplicate GNB id across blocks -> fail closed
    dup = TWO_NODE_ENV.replace('NODE_GNB_ID="1170"', 'NODE_GNB_ID="1687110"')
    try:
        ni.resolve_target_node(_write_env(dup + '\nTARGET_NODE_GNB_ID="1687110"\n'))
        _expect(False, "duplicate GNB id should fail closed")
    except ni.NodeInventoryError:
        _expect(True, "duplicate GNB id fails closed (ambiguous)")

    # Malformed/incomplete block (drop NODE_DU_FUNCTION from node 2) -> fail closed
    bad = TWO_NODE_ENV.replace('NODE_DU_FUNCTION="GNBDUFunction=11700001_5GDU_BS1170"\n', '')
    try:
        ni.resolve_target_node(_write_env(bad + '\nTARGET_NODE_GNB_ID="1170"\n'))
        _expect(False, "malformed block should fail closed")
    except ni.NodeInventoryError:
        _expect(True, "malformed/incomplete node block fails closed")

    # Legacy single-node, no selector -> resolves unchanged
    r = ni.resolve_target_node(_write_env(SINGLE_NODE_ENV))
    _expect(r["gnb_id"] == "1517115" and r["type"] == "CRGNB",
            "single-node resolves unchanged with no selector")

    # write_resolved_env emits only the four resolved values
    out = Path(tempfile.mkdtemp(prefix="np_")) / "resolved_node.env"
    ni.write_resolved_env(r, out)
    txt = out.read_text()
    _expect('NODE_IP="2001:1b70:4294:fd0a::34"' in txt
            and 'NODE_GNB_ID="1517115"' in txt
            and txt.count("NODE_GNB_ID=") == 1,
            "resolved_node.env is single-valued (one NODE_GNB_ID)")


def test_evidence_profiles(ep) -> None:
    rca = ep.get_profile("RCA_CALL_FLOW")
    _expect(rca["requires_attach_capture"] is True and rca["scanner_patterns"],
            "RCA_CALL_FLOW requires attach + has scanner patterns")
    thr = ep.get_profile("THROUGHPUT_SHORT")
    _expect(thr["requires_attach_capture"] is False,
            "THROUGHPUT_SHORT does not require attach")
    sch = ep.get_profile("SCHEDULER_SHORT")
    _expect(sch["requires_attach_capture"] is False
            and "scheduler_activity" in sch["establishes"],
            "SCHEDULER_SHORT: no attach, establishes scheduler modality")
    # Scheduler establishes modality only — never CA/2CC/feature behaviour.
    est = " ".join(sch["establishes"]).lower()
    _expect("ca" not in est.split() and "2cc" not in est
            and "cc" not in est.replace("alignment", ""),
            "SCHEDULER_SHORT never establishes CA/2CC")
    try:
        ep.get_profile("NO_SUCH_PROFILE")
        _expect(False, "unknown profile id should fail closed")
    except ep.EvidenceProfileError:
        _expect(True, "unknown profile id fails closed")


def test_generator_patterns(ep) -> None:
    gen = _load("generate_test_analyzer_input")
    _expect(not hasattr(gen, "_feature_event_patterns"),
            "_feature_event_patterns is removed from the generator")

    # The generator sources patterns from the registry via the profile id; a plan
    # with free-text evidence that happens to read like a profile id contributes
    # NO scanner pattern (patterns come only from the registry).
    mdir = Path(tempfile.mkdtemp(prefix="np_gen_"))
    (mdir / "mission.env").write_text(SINGLE_NODE_ENV, encoding="utf-8")
    (mdir / "feature.md").write_text(
        "## Verification Criteria\nPASS if `RCA_CALL_FLOW` and `LOG_PROFILE` appear.\n",
        encoding="utf-8")
    (mdir / "results").mkdir()
    # Plan with a scheduler profile + descriptive free-text evidence.
    plan = {
        "status": "PASS", "test_plan_id": "PROBE1", "objective": "x" * 12,
        "evidence_profile": "SCHEDULER_SHORT",
        "evidence_requirements": [
            {"evidence": "RCA_CALL_FLOW LOG_PROFILE arbitrary descriptive text", "type": "log"}
        ],
    }
    (mdir / "results" / "test-plan.json").write_text(json.dumps(plan), encoding="utf-8")

    pid, legacy = gen._plan_profile_id(mdir, "results/test-plan.json")
    _expect(pid == "SCHEDULER_SHORT" and legacy is False,
            "generator reads evidence_profile from the plan (no legacy default)")
    profile = ep.get_profile(pid)
    patterns = (gen.BASELINE_EVENT_PATTERNS if profile["requires_attach_capture"] else []) \
        + profile["scanner_patterns"]
    joined = " ".join(patterns)
    _expect("RCA_CALL_FLOW" not in joined and "LOG_PROFILE" not in joined,
            "free-text evidence/feature.md tokens never become scanner patterns")
    _expect(all("rrc" not in p for p in patterns),
            "scheduler profile does not require RRC/attach patterns")

    # Unknown profile in the plan -> generator profile resolution fails closed.
    plan["evidence_profile"] = "BOGUS_PROFILE"
    (mdir / "results" / "test-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    try:
        _pid, _ = gen._plan_profile_id(mdir, "results/test-plan.json")
        ep.get_profile(_pid)
        _expect(False, "unknown plan evidence_profile should fail closed")
    except ep.EvidenceProfileError:
        _expect(True, "unknown plan evidence_profile fails closed")

    # Legacy stored plan WITHOUT the field -> documented RCA fallback + recorded flag.
    plan.pop("evidence_profile", None)
    (mdir / "results" / "test-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    _pid, _legacy = gen._plan_profile_id(mdir, "results/test-plan.json")
    _expect(_pid == "RCA_CALL_FLOW" and _legacy is True,
            "legacy plan without evidence_profile uses RCA fallback and records it")


def main() -> int:
    ni = _load("node_inventory")
    ep = _load("evidence_profiles")
    test_node_inventory(ni)
    test_evidence_profiles(ep)
    test_generator_patterns(ep)
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S):")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("ALL NODE/PROFILE REGRESSION CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
