#!/usr/bin/env python3
"""
W1.4 regression: feature-independent coder `traffic_window` contract + Analyzer
traffic-alignment activation. No live network.

Exercises the REAL coder OUTPUT validator (validate_test_coder.validate_output),
the REAL requirement-metadata throughput detector (throughput_knowledge.
detect_requirement, via validate_test_coder._throughput_mission), and the REAL
Analyzer PM-alignment branch (generate_test_analyzer_input._traffic_window_epochs
+ _collect_pm_samples) — all offline with synthetic missions.

Cases (the five approved + a couple of guards):
  1  throughput mission WITH a valid numeric traffic_window        -> OUTPUT PASS
  2  throughput mission MISSING traffic_window                     -> OUTPUT REJECT
  3  throughput mission with reversed/invalid epochs               -> OUTPUT REJECT
  3b throughput mission with non-finite / boolean epoch            -> OUTPUT REJECT
  4  NON-throughput mission, no pm_samples, no traffic_window       -> OUTPUT PASS
  4b throughput mission MISSING pm_samples dir still REQUIRES window -> OUTPUT REJECT
      (a missing/empty pm_samples dir must NOT let the obligation disappear)
  5  Analyzer consumes the window -> traffic_window_applied=true, and prose-only
      epochs still yield (None,None) (documents that prose is not parsed)

Run: python3 _coder_traffic_window_check.py   (exit 0 all pass, 1 a failure)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
import tempfile

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import validate_test_coder as VC             # noqa: E402
import generate_test_analyzer_input as GEN   # noqa: E402

FAILS = 0


def _ok(name, cond, detail=""):
    global FAILS
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + ("" if cond else f" :: {detail}"))
    if not cond:
        FAILS += 1


# --------------------------------------------------------------------------- #
# Synthetic mission + coder-output builders
# --------------------------------------------------------------------------- #
_THROUGHPUT_REQS = {
    "schema": "feature-requirements/v1", "inventory_mode": "OBLIGATIONS",
    "feature_id": "F",
    "test_goal": {"value": "measure throughput " * 2, "source": "PREFILLED_GOAL"},
    "requirements": [{
        "id": "REQ-001",
        "statement": "Measure the aggregated DL throughput from the NRCellDU PM volume counters over a traffic window.",
        "importance": "CRITICAL", "in_scope": True,
        "source_refs": ["derive NR DL throughput from pmMacVolDl counter deltas"],
        "covered_by_sections": ["measurement_knowledge"],
        "obligations": [{"obligation_id": "REQ-001-a",
                         "statement": "Derive per-carrier DL throughput (bit rate) from PM counter pget deltas."}],
    }],
}

# A non-throughput (e.g. PMM-style) inventory: an in-scope requirement with NO
# throughput/data-rate + counter intent.
_NON_THROUGHPUT_REQS = {
    "schema": "feature-requirements/v1", "inventory_mode": "OBLIGATIONS",
    "feature_id": "F",
    "test_goal": {"value": "verify barred scell exclusion xxxx", "source": "PREFILLED_GOAL"},
    "requirements": [{
        "id": "REQ-001",
        "statement": "Verify the barred SCell is excluded from the UE's serving configuration.",
        "importance": "CRITICAL", "in_scope": True,
        "source_refs": ["the barred cell must not be added as SCell"],
        "covered_by_sections": ["method"],
        "obligations": [{"obligation_id": "REQ-001-a",
                         "statement": "The barred SCell is not configured for the UE."}],
    }],
}


def _mission(tmp: Path, name: str, reqs: dict, *, make_pm_dir: bool) -> Path:
    m = tmp / name
    (m / "results").mkdir(parents=True, exist_ok=True)
    (m / "validation").mkdir(parents=True, exist_ok=True)
    (m / "mission.env").write_text('LOG_PROFILE="THROUGHPUT_SHORT"\nTHROUGHPUT_KNOWLEDGE="AUTO"\n', encoding="utf-8")
    (m / "validation" / "feature-requirements.json").write_text(json.dumps(reqs), encoding="utf-8")
    # a real on-disk log + artifact so the structural output checks pass and we
    # isolate the traffic_window logic under test.
    (m / "results" / "trace.log").write_text("trace\n", encoding="utf-8")
    (m / "results" / "a.ps1").write_text("echo\n", encoding="utf-8")
    if make_pm_dir:
        (m / "results" / "pm_samples").mkdir(parents=True, exist_ok=True)
        (m / "results" / "pm_samples" / "C.jsonl").write_text(
            "\n".join(json.dumps({
                "schema": "pm-sample/v1", "carrier_id": "C", "counter_name": "cnt",
                "unit": "bytes", "mo": "MO_C", "node": "n", "value": v,
                "ts_before_epoch": t, "ts_after_epoch": t + 0.01,
                "ts_before_iso": "x", "ts_after_iso": "x", "status": "OK",
                "pget_command": "pget MO_C cnt", "raw_output": f"cnt {v}", "sample_index": i})
                for i, (v, t) in enumerate([(0, 100.0), (1_000_000_000, 105.0), (2_000_000_000, 110.0)])) + "\n",
            encoding="utf-8")
    return m


def _coder_output(iteration=1, traffic_window=None, extra=None) -> dict:
    out = {
        "status": "CONTINUE",
        "iteration": iteration,
        "execution": {
            "started": "2026-01-01T00:00:00-00:00",
            "completed": "2026-01-01T00:05:00-00:00",
            "steps_executed": 1,
            "steps": [{"step_id": "3.1", "planned": True, "executed": True,
                       "execution_status": "SUCCESS", "evidence_ref": "ev-3.1",
                       "command": "iperf3", "notes": "ran"}],
        },
        "environment_changes": [],
        "logs": [{"path": "results/trace.log", "generated": True, "size_bytes": 6}],
        "artifacts": [{"path": "results/a.ps1", "type": "ps1_script"}],
        "execution_evidence": [{"id": "ev-3.1", "step_id": "3.1",
                                "command": "iperf3 -R", "output_excerpt": "1.4 Gbit/s"}],
        "notes": "ok",
    }
    if traffic_window is not None:
        out["traffic_window"] = traffic_window
    if extra:
        out.update(extra)
    return out


def _validate(m: Path, out_obj: dict):
    """Run the REAL coder OUTPUT validator against a synthetic mission."""
    VC.MISSION_DIR = m.resolve()
    p = m / "results" / "test-execution-plan.json"
    p.write_text(json.dumps(out_obj), encoding="utf-8")
    return VC.validate_output(p, 1)


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # sanity: the detector classifies the two inventories correctly.
        m_tp = _mission(tmp, "tp", _THROUGHPUT_REQS, make_pm_dir=True)
        m_non = _mission(tmp, "non", _NON_THROUGHPUT_REQS, make_pm_dir=False)
        _ok("detector: throughput inventory -> required", VC._throughput_mission(m_tp))
        _ok("detector: non-throughput inventory -> not required", not VC._throughput_mission(m_non))

        # 1. throughput + valid window -> PASS
        st, errs = _validate(m_tp, _coder_output(
            traffic_window={"start_epoch": 1794598800.0, "end_epoch": 1794599040.0}))
        _ok("1 throughput + valid traffic_window -> OUTPUT PASS", st == "PASS", str(errs))

        # 2. throughput + missing window -> REJECT
        st, errs = _validate(m_tp, _coder_output(traffic_window=None))
        _ok("2 throughput + MISSING traffic_window -> OUTPUT REJECT",
            st == "REJECT" and any("traffic_window is required" in e for e in errs), str(errs))

        # 3. reversed epochs -> REJECT
        st, errs = _validate(m_tp, _coder_output(
            traffic_window={"start_epoch": 1794599040.0, "end_epoch": 1794598800.0}))
        _ok("3 reversed epochs -> OUTPUT REJECT",
            st == "REJECT" and any("start_epoch < end_epoch" in e for e in errs), str(errs))

        # 3b. non-finite / boolean epoch -> REJECT (schema may also catch; validator must).
        st, errs = _validate(m_tp, _coder_output(
            traffic_window={"start_epoch": True, "end_epoch": 1794599040.0}))
        _ok("3b boolean/non-numeric start_epoch -> OUTPUT REJECT", st == "REJECT", str(errs))

        # 4. non-throughput mission, no pm_samples, no window -> PASS
        st, errs = _validate(m_non, _coder_output(traffic_window=None))
        _ok("4 non-throughput, no pm_samples, no traffic_window -> OUTPUT PASS", st == "PASS", str(errs))

        # 4b. throughput mission with NO pm_samples dir still REQUIRES the window
        # (obligation is requirement-metadata driven, not pm_samples/ presence).
        m_tp_nopm = _mission(tmp, "tp_nopm", _THROUGHPUT_REQS, make_pm_dir=False)
        st, errs = _validate(m_tp_nopm, _coder_output(traffic_window=None))
        _ok("4b throughput w/o pm_samples dir still REQUIRES traffic_window -> OUTPUT REJECT",
            st == "REJECT" and any("traffic_window is required" in e for e in errs), str(errs))

        # 5. Analyzer consumes the window -> traffic_window_applied=true.
        coder_obj = _coder_output(
            traffic_window={"start_epoch": 100.0, "end_epoch": 112.0})
        s, e = GEN._traffic_window_epochs(coder_obj)
        _ok("5 Analyzer _traffic_window_epochs reads the object", s == 100.0 and e == 112.0, f"{s},{e}")
        pm = GEN._collect_pm_samples(m_tp, s, e)
        _ok("5b _collect_pm_samples traffic_window_applied=true",
            pm is not None and pm.get("available") and pm.get("traffic_window_applied") is True,
            json.dumps(pm) if pm else "None")

        # 5c. prose-only epochs are NOT parsed (documents the gap W1.4 closes):
        prose_only = _coder_output(traffic_window=None)
        prose_only["execution_evidence"][0]["output_excerpt"] = "traffic 100..112 epoch"
        s2, e2 = GEN._traffic_window_epochs(prose_only)
        _ok("5c prose-only epochs -> (None,None) (not parsed)", s2 is None and e2 is None, f"{s2},{e2}")

        # 5d. no window at all -> Analyzer falls back to whole-session (applied=false),
        # proving non-throughput / window-less missions keep prior behavior.
        pm2 = GEN._collect_pm_samples(m_tp, None, None)
        _ok("5d no window -> traffic_window_applied=false (prior behavior preserved)",
            pm2 is not None and pm2.get("traffic_window_applied") is False, json.dumps(pm2) if pm2 else "None")

    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED")
        return 1
    print("all coder traffic_window cases PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
