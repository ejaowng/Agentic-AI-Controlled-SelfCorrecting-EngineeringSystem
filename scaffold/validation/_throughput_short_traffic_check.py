#!/usr/bin/env python3
"""
_throughput_short_traffic_check.py — Stage-2 regression for the THROUGHPUT_SHORT
node-side DL traffic recognizer.

Context
-------
THROUGHPUT_SHORT previously declared NO traffic_patterns, so the analyzer-input
scanner fell back to the UE-side iperf recognizers (iperf|[GMK]bits/sec|bitrate)
while scanning a gNB NODE trace. A node trace never carries UE console text, so
covers_traffic was always false and the Analyzer INPUT gate forced INCONCLUSIVE.

Fix (data-only, existing contract)
-----------------------------------
Give THROUGHPUT_SHORT a GENERIC, feature-independent node-side DL data-plane
recognizer via the already-supported per-profile `traffic_patterns` key. The
recognizer requires the PDSCH cell-scheduling-summary event AND a NON-ZERO DL
allocation field on the SAME timestamped line, so it matches GENUINE DL transfer
only — NOT idle PDSCH summaries, NOT CA activation/config, NOT scheduler-idle
heartbeats, NOT untimestamped records.

NO live network. Feature-independent (no IPCA / MO / cell / filename literals).
Uses synthetic in-memory traces + the REAL _scan_log and REAL evidence-profile
registry. Run: python3 _throughput_short_traffic_check.py (exit 0 pass, 1 fail).
"""
from __future__ import annotations

import importlib.util
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAILURES: list[str] = []


def _expect(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(HERE))
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _trace(lines: list[str]) -> Path:
    d = Path(tempfile.mkdtemp(prefix="tput_"))
    p = d / "trace.log"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


# --- synthetic, feature-independent trace fragments ---------------------------
TS1 = "2026-11-14 05:23:20.083455744"
TS2 = "2026-11-14 05:23:25.101002003"
TS3 = "2026-11-14 05:23:30.202003004"

# Genuine DL transfer: PDSCH cell-sched-summary with NON-ZERO allocation fields.
PDSCH_TX = (f"[{TS1}] eric-ran-app com_ericsson_nrbb_fr1_sched:SCH_70_pdschCellSchedSumm: "
            "{ cpu_id = 57 }, { cellIndex = 0, pci = 160, nRbInitAvail = 273, "
            "nSlotNewTxDlPrb = 48, slotNewTxTbs = 90112, nRbSch = 48, nRbUsed = 48 }")
PDSCH_TX2 = (f"[{TS2}] eric-ran-app com_ericsson_nrbb_fr1_sched:SCH_70_pdschCellSchedSumm: "
             "{ cpu_id = 57 }, { cellIndex = 0, pci = 160, nRbInitAvail = 273, "
             "nSlotNewTxDlPrb = 36, slotNewTxTbs = 65536, nRbSch = 36, nRbUsed = 36 }")

# Idle PDSCH summary: SAME event, but all DL-allocation fields ZERO (fires every
# slot even when nothing is transmitted). Static non-zero fields (pci, nRbInitAvail,
# nDlBwInRb) must NOT be mistaken for transfer.
PDSCH_IDLE = (f"[{TS1}] eric-ran-app com_ericsson_nrbb_fr1_sched:SCH_70_pdschCellSchedSumm: "
              "{ cpu_id = 57 }, { cellIndex = 0, pci = 160, nDlBwInRb = 51, "
              "nRbInitAvail = 273, nSlotNewTxDlPrb = 0, slotNewTxTbs = 0, nRbSch = 0, nRbUsed = 0 }")

# CA activation / state change (configuration, NOT data transfer).
CA_ACT = (f"[{TS2}] eric-ran-app com_ericsson_nrbb_fr1_sched_ca:CA_32_ccCaStateChange: "
          "{ cpu_id = 57 }, { ueId = 578, dlCcIndex = 1, event = 5, curState = 2, newState = 0 }")

# Generic scheduler-idle heartbeat (scheduler event, no PDSCH transfer).
SCHED_IDLE = f"[{TS1}] eric-ran-app com_ericsson_nrbb_fr1_sched:SCH_11_dlUeCcHpFeedback cpu=52"

# Untimestamped transfer line (no leading timestamp -> cannot establish a window).
PDSCH_TX_NOTS = ("eric-ran-app com_ericsson_nrbb_fr1_sched:SCH_70_pdschCellSchedSumm: "
                 "{ nRbUsed = 48, slotNewTxTbs = 90112 } (no timestamp)")

# UE-side iperf (default fallback modality) — used for the unchanged-behaviour cases.
IPERF_LINE = f"[{TS1}] iperf3 session 1.45 Gbits/sec receiver"
RRC_LINE = f"[{TS1}] rrc.setup complete ueId=1"
UECTX_LINE = f"[{TS1}] ue.context setup request"


def main() -> int:
    gen = _load("generate_test_analyzer_input")
    ep = _load("evidence_profiles")

    tput = ep.get_profile("THROUGHPUT_SHORT")
    tput_scan = list(tput["scanner_patterns"])            # empty (vacuous OK)
    tput_traffic = tput["traffic_patterns"] or None       # NEW node-side recognizer
    attach = gen.BASELINE_EVENT_PATTERNS if tput["requires_attach_capture"] else None

    _expect(tput["requires_attach_capture"] is False,
            "0 THROUGHPUT_SHORT still omits attach capture (modality unchanged)")
    _expect(bool(tput["traffic_patterns"]),
            "0b THROUGHPUT_SHORT now declares a node-side traffic recognizer")

    # 1  valid timestamped DL transfer -> covers_traffic=true
    rep, cov, tw = gen._scan_log(_trace([PDSCH_IDLE, PDSCH_TX, PDSCH_TX2]),
                                 tput_scan, attach, tput_traffic)
    _expect(cov is True and "covers_attach" not in tw,
            "1 THROUGHPUT_SHORT: timestamped DL allocation -> covers_traffic=true, no attach key")

    # 2  CA activation ONLY -> false
    rep, cov, tw = gen._scan_log(_trace([CA_ACT, CA_ACT]),
                                 tput_scan, attach, tput_traffic)
    _expect(cov is False,
            "2 THROUGHPUT_SHORT: CA activation only -> covers_traffic=false")

    # 3  scheduler-idle (and idle PDSCH summary) ONLY -> false
    rep, cov, tw = gen._scan_log(_trace([SCHED_IDLE, PDSCH_IDLE, SCHED_IDLE]),
                                 tput_scan, attach, tput_traffic)
    _expect(cov is False,
            "3 THROUGHPUT_SHORT: scheduler-idle + idle PDSCH summary -> covers_traffic=false")

    # 4  untimestamped matching line -> false (cannot establish a window)
    rep, cov, tw = gen._scan_log(_trace([SCHED_IDLE, PDSCH_TX_NOTS]),
                                 tput_scan, attach, tput_traffic)
    _expect(cov is False,
            "4 THROUGHPUT_SHORT: untimestamped DL line -> covers_traffic=false")

    # 5  no matching traffic activity at all -> false
    rep, cov, tw = gen._scan_log(_trace([f"[{TS1}] unrelated node line", f"[{TS2}] another"]),
                                 tput_scan, attach, tput_traffic)
    _expect(cov is False,
            "5 THROUGHPUT_SHORT: no DL activity -> covers_traffic=false")

    # 6  RCA_CALL_FLOW unchanged: iperf still establishes traffic; attach gated
    rca = ep.get_profile("RCA_CALL_FLOW")
    rca_traffic = rca["traffic_patterns"] or None   # None -> default iperf fallback
    req = gen.BASELINE_EVENT_PATTERNS + rca["scanner_patterns"]
    rep, cov, tw = gen._scan_log(_trace([RRC_LINE, UECTX_LINE, IPERF_LINE]),
                                 req, gen.BASELINE_EVENT_PATTERNS, rca_traffic)
    _expect(rep and cov and tw.get("covers_attach") is True,
            "6 RCA_CALL_FLOW: RRC+UEctx+iperf unchanged (events+traffic+attach true)")
    # 6b RCA still ignores node-side PDSCH transfer (keeps UE-side modality)
    rep, cov, tw = gen._scan_log(_trace([RRC_LINE, UECTX_LINE, PDSCH_TX]),
                                 req, gen.BASELINE_EVENT_PATTERNS, rca_traffic)
    _expect(cov is False,
            "6b RCA_CALL_FLOW: node PDSCH transfer does NOT count as iperf traffic (unchanged)")

    # 7  SCHEDULER_SHORT unchanged: its own event-name recognizer still fires
    sch = ep.get_profile("SCHEDULER_SHORT")
    sch_traffic = sch["traffic_patterns"] or None
    rep, cov, tw = gen._scan_log(_trace([SCHED_IDLE, PDSCH_TX, PDSCH_TX2]),
                                 list(sch["scanner_patterns"]), None, sch_traffic)
    _expect(rep and cov,
            "7 SCHEDULER_SHORT: scheduler events + PDSCH summary -> unchanged (events+traffic true)")
    # 7b SCHEDULER_SHORT still rejects CA-activation-only (existing req #3)
    rep, cov, tw = gen._scan_log(_trace([SCHED_IDLE, CA_ACT]),
                                 list(sch["scanner_patterns"]), None, sch_traffic)
    _expect(cov is False,
            "7b SCHEDULER_SHORT: CA activation alone -> covers_traffic=false (unchanged)")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S):")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("ALL THROUGHPUT_SHORT TRAFFIC-RECOGNIZER CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
