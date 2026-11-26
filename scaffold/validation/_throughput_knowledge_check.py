#!/usr/bin/env python3
"""
Offline regression for the throughput-knowledge refactor (Stage 2).

Exercises the REAL code with no live network:
  * throughput_knowledge.py  — catalog integrity, fail-closed errors, and
    INTENT-based auto-selection + explicit-override incompatibility.
  * validate_feature_author._measurement_knowledge_gate — the conditional gate
    (inert for non-throughput, hard-REJECT for a detected-but-unrendered or
    missing/corrupt knowledge, PASS when rendered).

Cases (map to the approved Stage-2 offline verification):
  A  IPCA-like throughput mission, section rendered        -> gate: no violations
  B  IPCA-like throughput mission, section MISSING         -> gate: REJECT
  C  Generic throughput mission (different counter/role),
     section rendered, NO IPCA tokens in the knowledge     -> gate: no violations
  D  PMM-like non-throughput mission                       -> gate: INERT (none)
  E  Corrupt knowledge body (sha mismatch) on a throughput
     mission                                               -> gate: REJECT (fail-closed)
  F  Explicit override on a non-throughput mission         -> detector: incompatibility
  G  Explicit override naming an UNKNOWN id                -> loader: fail-closed error
  H  Feature-independence: catalog + skill body contain NO
     IPCA/counter/cell/node tokens                         -> assert clean

Run:  python3 _throughput_knowledge_check.py   (exit 0 all pass, 1 a failure)
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import throughput_knowledge as TK           # noqa: E402
import validate_feature_author as FA         # noqa: E402

FAILS = 0


def _expect(name: str, cond: bool, detail: str = "") -> None:
    global FAILS
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" :: {detail}" if not cond else ""))
    if not cond:
        FAILS += 1


# Phrases every rendered '## Measurement Knowledge' section must contain (the
# catalog's required topics). We render them for the positive cases.
def _rendered_knowledge_body() -> str:
    phrases = TK.required_phrases("throughput-measurement")
    return "## Measurement Knowledge\n\n" + "\n".join(f"- {p}: described generically." for p in phrases) + "\n"


def _mission(tmp: Path, name: str, *, in_scope_reqs, env_extra=None, render_knowledge=False) -> Path:
    m = tmp / name
    (m / "validation").mkdir(parents=True, exist_ok=True)
    inv = {
        "schema": "feature-requirements/v1", "inventory_mode": "OBLIGATIONS",
        "feature_id": "F", "test_goal": {"value": "x" * 12, "source": "PREFILLED_GOAL"},
        "requirements": in_scope_reqs,
    }
    (m / "validation" / "feature-requirements.json").write_text(json.dumps(inv), encoding="utf-8")
    env = {"LOG_PROFILE": "RCA_CALL_FLOW"}
    if env_extra:
        env.update(env_extra)
    (m / "mission.env").write_text(
        "\n".join(f'{k}="{v}"' for k, v in env.items()) + "\n", encoding="utf-8")
    # feature.md (only the section the gate reads matters here)
    body = _rendered_knowledge_body() if render_knowledge else "## Feature\nx\n"
    (m / "feature.md").write_text(body, encoding="utf-8")
    return m


def _gate(m: Path) -> list[str]:
    secs = FA._sections((m / "feature.md").read_text(encoding="utf-8"))
    env = FA._parse_env(m / "mission.env")
    return FA._measurement_knowledge_gate(m, secs, env)


def _throughput_req():
    return [{"id": "REQ-001", "statement": "Derive each carrier DL throughput from read-only pget deltas of the PM byte-volume counter over its window.",
             "importance": "CRITICAL", "in_scope": True, "source_refs": ["deck quote about throughput"],
             "covered_by_sections": ["goal"],
             "obligations": [{"obligation_id": "REQ-001-a", "statement": "record pget counter values and epochs for the throughput window"}]}]


def _generic_throughput_req():
    # Different wording, UL, a different (unnamed) counter/role — still throughput intent.
    return [{"id": "REQ-010", "statement": "Measure uplink bitrate by reading the MAC PDU volume counter via pget and computing a data rate over the traffic window.",
             "importance": "CRITICAL", "in_scope": True, "source_refs": ["deck quote about bitrate"],
             "covered_by_sections": ["goal"],
             "obligations": [{"obligation_id": "REQ-010-a", "statement": "compute the uplink data rate from the counter delta"}]}]


def _pmm_req():
    return [{"id": "REQ-020", "statement": "Verify the UE performs a preemptive PSCell change to the target cell when the trigger condition is met.",
             "importance": "CRITICAL", "in_scope": True, "source_refs": ["deck quote about pscell change"],
             "covered_by_sections": ["goal"],
             "obligations": [{"obligation_id": "REQ-020-a", "statement": "observe the preemptive pscell change in the trace"}]}]


def main() -> int:
    # H. Feature-independence of the catalog + skill body.
    entry = TK.verify_integrity("throughput-measurement")
    body_text = entry["body_file"].read_text(encoding="utf-8").lower()
    catalog_text = (HERE / "throughput-knowledge.json").read_text(encoding="utf-8").lower()
    forbidden = ["pmmacpduvoldluepcell", "pmmacvoldl", "ipca", "midband", "lowband",
                 "crgnb", "msrbs", "scellcandidate", "1687110", "bs1170"]
    body_hits = [t for t in forbidden if t in body_text]
    cat_hits = [t for t in forbidden if t in catalog_text]
    _expect("H1 skill body has no IPCA/counter/cell tokens", not body_hits, f"found {body_hits}")
    _expect("H2 catalog has no IPCA/counter/cell tokens", not cat_hits, f"found {cat_hits}")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # A. Throughput mission, rendered.
        mA = _mission(tmp, "ipca_like", in_scope_reqs=_throughput_req(),
                      env_extra={"LOG_PROFILE": "THROUGHPUT_SHORT"}, render_knowledge=True)
        vA = _gate(mA)
        _expect("A throughput mission with rendered section -> no violations", not vA, str(vA))

        # B. Throughput mission, section missing.
        mB = _mission(tmp, "ipca_missing", in_scope_reqs=_throughput_req(),
                      env_extra={"LOG_PROFILE": "THROUGHPUT_SHORT"}, render_knowledge=False)
        vB = _gate(mB)
        _expect("B throughput mission, section MISSING -> REJECT", len(vB) == 1 and "missing" in vB[0].lower(), str(vB))

        # C. Generic throughput mission (no IPCA assumptions), rendered.
        mC = _mission(tmp, "generic_tput", in_scope_reqs=_generic_throughput_req(), render_knowledge=True)
        detC = TK.detect_requirement(mC / "validation" / "feature-requirements.json",
                                     explicit_override=None, log_profile="RCA_CALL_FLOW")
        vC = _gate(mC)
        _expect("C generic throughput detected (intent-based, no LOG_PROFILE)", detC["required"] and detC["source"] == "REQUIREMENTS", json.dumps(detC))
        _expect("C generic throughput mission with rendered section -> no violations", not vC, str(vC))

        # D. PMM-like non-throughput mission -> inert.
        mD = _mission(tmp, "pmm_like", in_scope_reqs=_pmm_req(), render_knowledge=False)
        detD = TK.detect_requirement(mD / "validation" / "feature-requirements.json",
                                     explicit_override=None, log_profile="RCA_CALL_FLOW")
        vD = _gate(mD)
        _expect("D PMM not detected as throughput", not detD["required"], json.dumps(detD))
        _expect("D PMM mission -> gate inert (no violations, no section required)", not vD, str(vD))

        # E. Corrupt knowledge body -> fail-closed REJECT on a throughput mission.
        # Recreate the catalog's relative layout under the sandbox: the catalog's
        # body_file is '../../.kiro/skills/...' relative to the validation dir, so
        # the .kiro tree must sit two levels above the validation copy.
        sandbox = tmp / "sandbox"
        val_dir = sandbox / "scaffold" / "validation"
        shutil.copytree(HERE, val_dir)
        skill_src = (HERE / ".." / ".." / ".kiro" / "skills" / "throughput-measurement" / "SKILL.md").resolve()
        skill_dst = sandbox / ".kiro" / "skills" / "throughput-measurement" / "SKILL.md"
        skill_dst.parent.mkdir(parents=True, exist_ok=True)
        corrupt = skill_src.read_text(encoding="utf-8") + "\nCORRUPTION\n"
        skill_dst.write_text(corrupt, encoding="utf-8")
        import importlib.util
        spec = importlib.util.spec_from_file_location("tk_sandbox", val_dir / "throughput_knowledge.py")
        tk_sb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tk_sb)
        corrupt_err = None
        try:
            tk_sb.verify_integrity("throughput-measurement")
        except tk_sb.ThroughputKnowledgeError as exc:
            corrupt_err = str(exc)
        _expect("E corrupt knowledge body -> fail-closed integrity error", corrupt_err is not None and "integrity" in corrupt_err.lower(), str(corrupt_err))

        # F. Explicit override on a non-throughput mission -> incompatibility (not silent).
        detF = TK.detect_requirement(mD / "validation" / "feature-requirements.json",
                                     explicit_override="throughput-measurement", log_profile="RCA_CALL_FLOW")
        _expect("F override on non-throughput mission -> incompatibility surfaced",
                bool(detF.get("incompatibility")), json.dumps(detF))
        # and the gate turns that incompatibility into a hard block
        mF = _mission(tmp, "override_conflict", in_scope_reqs=_pmm_req(),
                      env_extra={"THROUGHPUT_KNOWLEDGE": "throughput-measurement"}, render_knowledge=False)
        vF = _gate(mF)
        _expect("F override-conflict gate -> REJECT", len(vF) == 1 and "refusing to silently impose" in vF[0].lower(), str(vF))

        # G. Override naming an unknown id -> fail-closed error.
        g_err = None
        try:
            TK.detect_requirement(mA / "validation" / "feature-requirements.json",
                                  explicit_override="does-not-exist", log_profile="THROUGHPUT_SHORT")
        except TK.ThroughputKnowledgeError as exc:
            g_err = str(exc)
        _expect("G override unknown id -> fail-closed error", g_err is not None and "not a known" in g_err.lower(), str(g_err))

    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED")
        return 1
    print("all throughput-knowledge cases PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
