#!/usr/bin/env python3
"""
Fix-A regression: empty required-event pattern set is satisfied (vacuous truth)
after a SUCCESSFUL scan, while genuine scan errors stay fail-closed and all
non-empty-pattern behavior is unchanged. No live network, no mission mutation.

Exercises the REAL code under test:
  * generate_test_analyzer_input._scan_log  (the one-line Fix A)
  * validate_test_analyzer.validate_input   (INPUT gate, UNCHANGED — proves the
                                             gate still rejects a no-traffic trace)

Cases (exactly the Stage-2 request T1..T6):
  T1 empty required-pattern set + readable trace w/ matching traffic evidence
       -> required_events_present=True, covers_traffic=True
  T2 unreadable trace (OSError path) -> required_events_present=False (fail-closed)
  T3 non-empty required patterns, one event MISSING -> False
  T4 non-empty required patterns, all events present -> True
  T5 SCHEDULER_SHORT real patterns on a synthetic scheduler/PDSCH trace
       -> required_events_present=True AND covers_traffic=True
  T6 readable trace with NO recognized traffic -> covers_traffic=False and the
       INPUT gate still returns INPUT_INVALID (traffic insufficiency preserved)

Run: python3 _analyzer_scan_vacuous_check.py   (exit 0 all pass, 1 a failure)
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import generate_test_analyzer_input as GEN  # noqa: E402
import validate_test_analyzer as VAL        # noqa: E402
import evidence_profiles as EP              # noqa: E402

FAILS = 0


def _ok(name, cond, detail=""):
    global FAILS
    print(("[PASS] " if cond else "[FAIL] ") + name + ("" if cond else f" :: {detail}"))
    if not cond:
        FAILS += 1


def _write(tmp: Path, name: str, lines: list[str]) -> Path:
    p = tmp / name
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


# Timestamped sample lines (generic; no feature/MO/cell/counter identifiers).
_TS = "2026-01-01 00:00:0"


def _iperf_trace(tmp):
    # UE-side iperf modality (default TRAFFIC_PATTERNS: iperf|[GMK]bits/sec|bitrate)
    return _write(tmp, "iperf.log", [
        f"{_TS}0 some line",
        f"{_TS}1 [  5]  0.00-1.00 sec  180 MBytes  1.45 Gbits/sec",
        f"{_TS}2 iperf Done.",
    ])


def _sched_trace(tmp):
    # Node-side scheduler/data-plane modality: matches SCHEDULER_SHORT
    # scanner_patterns (scheduler|sched|mac.?sched) AND traffic_patterns
    # (pdsch.?sched.?summ etc.). Generic synthetic text, no feature identifiers.
    return _write(tmp, "sched.log", [
        f"{_TS}0 com_ericsson_nrbb_fr1_sched SCH event",
        f"{_TS}1 pdsch cell sched summ alloc ok",
        f"{_TS}2 pdsch sched summ next",
    ])


def _no_traffic_trace(tmp):
    # Readable, timestamped, but NO traffic recognizer (no iperf, no pdsch-summ).
    return _write(tmp, "quiet.log", [
        f"{_TS}0 scheduler idle heartbeat",
        f"{_TS}1 scheduler idle heartbeat",
    ])


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # ---- T1: empty required-pattern set + matching traffic -> True/True ----
        log = _iperf_trace(tmp)
        rep, cov, tw = GEN._scan_log(log, required_patterns=[], attach_patterns=None,
                                     traffic_patterns=None)  # default iperf patterns
        _ok("T1 empty required set + traffic -> required_events_present=True", rep is True, f"rep={rep}")
        _ok("T1 empty required set + traffic -> covers_traffic=True", cov is True, f"cov={cov} tw={tw}")

        # ---- T2: unreadable trace (OSError) -> False (fail-closed) ----
        missing = tmp / "does_not_exist.log"
        rep2, cov2, tw2 = GEN._scan_log(missing, required_patterns=[], attach_patterns=None)
        _ok("T2 unreadable trace -> required_events_present=False (fail-closed)", rep2 is False, f"rep={rep2}")
        _ok("T2 unreadable trace -> covers_traffic=False", cov2 is False, f"cov={cov2}")

        # ---- T3: non-empty required patterns, one MISSING -> False ----
        log3 = _write(tmp, "partial.log", [f"{_TS}0 rrc setup complete", f"{_TS}1 data"])
        rep3, _, _ = GEN._scan_log(log3, required_patterns=["rrc.?setup", "ue.?context"],
                                   attach_patterns=None)
        _ok("T3 non-empty patterns, missing event -> False", rep3 is False, f"rep={rep3}")

        # ---- T4: non-empty required patterns, all present -> True ----
        log4 = _write(tmp, "full.log", [f"{_TS}0 rrc setup", f"{_TS}1 ue context setup"])
        rep4, _, _ = GEN._scan_log(log4, required_patterns=["rrc.?setup", "ue.?context"],
                                   attach_patterns=None)
        _ok("T4 non-empty patterns, all present -> True", rep4 is True, f"rep={rep4}")

        # ---- T5: SCHEDULER_SHORT real registry patterns on a sched/PDSCH trace ----
        sched = EP.get_profile("SCHEDULER_SHORT")
        logs = _sched_trace(tmp)
        rep5, cov5, tw5 = GEN._scan_log(
            logs, required_patterns=list(sched["scanner_patterns"]),
            attach_patterns=None, traffic_patterns=list(sched["traffic_patterns"]))
        _ok("T5 SCHEDULER_SHORT required events present -> True", rep5 is True, f"rep={rep5}")
        _ok("T5 SCHEDULER_SHORT traffic recognized -> covers_traffic=True", cov5 is True, f"cov={cov5} tw={tw5}")

        # ---- T6: no recognized traffic -> covers_traffic=False, INPUT gate rejects ----
        logq = _no_traffic_trace(tmp)
        rep6, cov6, tw6 = GEN._scan_log(logq, required_patterns=[], attach_patterns=None,
                                        traffic_patterns=None)
        _ok("T6 no traffic -> covers_traffic=False", cov6 is False, f"cov={cov6}")
        _ok("T6 no traffic + empty required set -> required_events_present=True (vacuous, unrelated to traffic)",
            rep6 is True, f"rep={rep6}")

        # INPUT gate still rejects on covers_traffic=false even though the empty
        # required-set is now vacuously satisfied (proves the gate is unchanged and
        # traffic insufficiency is still caught — NOT weakened by Fix A).
        md = tmp / "mission_t6"
        (md / "results").mkdir(parents=True, exist_ok=True)
        (md / "validation").mkdir(parents=True, exist_ok=True)
        (md / "results" / "x.json").write_text("{}", encoding="utf-8")  # resolvable coder output
        manifest = {
            "iteration": 1, "max_iterations": 3, "log_profile": "THROUGHPUT_SHORT",
            "legacy_profile_default_applied": False,
            "test_execution": {"completed": True, "coder_output_path": "results/x.json",
                               "coder_status": "CONTINUE"},
            "log": {"path": "results/quiet.log", "exists": True, "readable": True,
                    "non_empty": True, "node_gnb_id": "1", "iteration": 1,
                    "time_window": {"start": f"{_TS}0", "end": f"{_TS}1", "covers_traffic": False}},
            "test_conditions": [],
            "traffic": {"ran": True, "type": "DL", "evidence": "e"},
            "log_validation": {"exists": True, "readable": True, "correct_node": True,
                               "correct_iteration": True, "required_events_present": True},
        }
        # A readable quiet.log must exist on disk for the gate's log-existence checks.
        (md / "results" / "quiet.log").write_text(f"{_TS}0 scheduler idle heartbeat\n", encoding="utf-8")
        inp = md / "validation" / "test-analyzer-input.json"
        inp.write_text(json.dumps(manifest), encoding="utf-8")
        VAL.MISSION_DIR = md.resolve()
        status, errs = VAL.validate_input(inp, 1, "1")
        _ok("T6 INPUT gate still INPUT_INVALID on covers_traffic=false",
            status == "INPUT_INVALID" and any("covers_traffic" in e for e in errs), f"{status} {errs}")

    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED")
        return 1
    print("all Fix-A (_scan_log vacuous + INPUT-gate preservation) cases PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
