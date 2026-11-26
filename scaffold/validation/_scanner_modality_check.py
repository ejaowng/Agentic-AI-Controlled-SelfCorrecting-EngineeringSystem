#!/usr/bin/env python3
"""
_scanner_modality_check.py — offline regression for the profile-driven traffic
modality in the ANALYZING input scanner.

NO live network. Feature-independent (no IPCA/MO/cell names). Uses synthetic
in-memory trace files + the REAL _scan_log and REAL evidence-profile registry.

What it locks in:
  * EXISTING behaviour preserved: a profile with NO traffic_patterns uses the
    default UE-side iperf recognizers (RCA_CALL_FLOW, THROUGHPUT_SHORT).
  * NEW behaviour additive: a profile that declares traffic_patterns establishes
    covers_traffic from CONCRETE, timestamped data-plane transfer lines only.
  * Requirement #3: generic scheduler messages AND CA activation/configuration
    lines alone must NOT set covers_traffic=true.
  * Requirement #6/#7: untimestamped activity and missing evidence never
    auto-validate; integrity of the time window is preserved.

Run: python3 _scanner_modality_check.py   (exit 0 all pass, 1 a failure).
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


def _load(mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, HERE / f"{mod_name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(HERE))
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _trace(lines: list[str]) -> Path:
    d = Path(tempfile.mkdtemp(prefix="scan_"))
    p = d / "trace.log"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


# --- synthetic trace fragments (feature-independent) --------------------------
TS1 = "2026-11-13 04:21:37.100000000"
TS2 = "2026-11-13 04:21:42.200000000"
TS3 = "2026-11-13 04:21:47.300000000"

RRC_LINE = f"[{TS1}] rrc.setup complete ueId=1"
UECTX_LINE = f"[{TS1}] ue.context setup request"
IPERF_LINE = f"[{TS2}] iperf3 session 1.45 Gbits/sec receiver"
SCHED_IDLE = f"[{TS1}] com_ericsson_nrbb_fr1_sched:SCH_11_dlUeCcHpFeedback cpu=52"
PDSCH_XFER = f"[{TS2}] com_ericsson_nrbb_fr1_sched:SCH_70_pdschCellSchedSumm cpu=57 allocs=812"
PDSCH_XFER2 = f"[{TS3}] com_ericsson_nrbb_fr1_sched:SCH_70_pdschCellSchedSumm cpu=57 allocs=790"
CA_ACT_LINE = f"[{TS2}] CA_15_caScellActDeactSumm configuredDlCcBm=0x3 activatedDlCcBm=0x3"


def main() -> int:
    gen = _load("generate_test_analyzer_input")
    ep = _load("evidence_profiles")

    rca = ep.get_profile("RCA_CALL_FLOW")
    sch = ep.get_profile("SCHEDULER_SHORT")
    rca_traffic = rca["traffic_patterns"] or None          # None -> default iperf
    sch_traffic = sch["traffic_patterns"] or None           # concrete PDSCH xfer

    # 1  RCA_CALL_FLOW positive: RRC+UEctx+iperf, attach before traffic, trace open
    req = gen.BASELINE_EVENT_PATTERNS + rca["scanner_patterns"]
    rep, cov, tw = gen._scan_log(_trace([RRC_LINE, UECTX_LINE, IPERF_LINE]),
                                 req, gen.BASELINE_EVENT_PATTERNS, rca_traffic)
    _expect(rep and cov and tw.get("covers_attach") is True,
            "1 RCA_CALL_FLOW: RRC+UEctx+iperf -> events+traffic+attach all true (unchanged)")

    # 2  RCA_CALL_FLOW negative: no iperf/Gbits traffic line
    rep, cov, tw = gen._scan_log(_trace([RRC_LINE, UECTX_LINE]),
                                 req, gen.BASELINE_EVENT_PATTERNS, rca_traffic)
    _expect(rep and not cov,
            "2 RCA_CALL_FLOW: no iperf traffic -> covers_traffic=false (unchanged)")

    # 3  RCA_CALL_FLOW negative: trace opens mid-traffic (iperf before attach)
    rep, cov, tw = gen._scan_log(_trace([IPERF_LINE, RRC_LINE, UECTX_LINE]),
                                 req, gen.BASELINE_EVENT_PATTERNS, rca_traffic)
    _expect(cov and tw.get("covers_attach") is False,
            "3 RCA_CALL_FLOW: attach after traffic -> covers_attach=false (unchanged)")

    # 4  SCHEDULER_SHORT positive: concrete PDSCH transfer activity, timestamped
    req_s = sch["scanner_patterns"]
    rep, cov, tw = gen._scan_log(_trace([SCHED_IDLE, PDSCH_XFER, PDSCH_XFER2]),
                                 req_s, None, sch_traffic)
    _expect(rep and cov and "covers_attach" not in tw,
            "4 SCHEDULER_SHORT: PDSCH data-plane activity -> covers_traffic=true, no attach key")

    # 5  SCHEDULER_SHORT negative: CA activation ONLY, no data-plane transfer
    rep, cov, tw = gen._scan_log(_trace([SCHED_IDLE, CA_ACT_LINE]),
                                 req_s, None, sch_traffic)
    _expect(not cov,
            "5 SCHEDULER_SHORT: CA activation alone -> covers_traffic=false (req #3)")

    # 5b generic scheduler messages ONLY (no PDSCH transfer) -> not traffic
    rep, cov, tw = gen._scan_log(_trace([SCHED_IDLE, SCHED_IDLE]),
                                 req_s, None, sch_traffic)
    _expect(rep and not cov,
            "5b SCHEDULER_SHORT: generic sched msgs satisfy events but NOT covers_traffic (req #3)")

    # 6  SCHEDULER_SHORT negative: empty/no scheduling activity
    rep, cov, tw = gen._scan_log(_trace([f"[{TS1}] unrelated line"]),
                                 req_s, None, sch_traffic)
    _expect(not rep and not cov,
            "6 SCHEDULER_SHORT: no scheduler/transfer activity -> both false (req #7)")

    # 7  Data-plane transfer present but UNTIMESTAMPED -> cannot establish window
    rep, cov, tw = gen._scan_log(
        _trace([SCHED_IDLE, "SCH_70_pdschCellSchedSumm allocs=5 (no timestamp)"]),
        req_s, None, sch_traffic)
    _expect(not cov,
            "7 SCHEDULER_SHORT: untimestamped transfer line -> covers_traffic=false (req #6)")

    # 8  Default fallback: a profile with NO traffic_patterns on a scheduler trace
    #    (e.g. THROUGHPUT_SHORT) uses the iperf default and does NOT match PDSCH.
    rep, cov, tw = gen._scan_log(_trace([SCHED_IDLE, PDSCH_XFER]),
                                 [], None, None)
    _expect(not cov,
            "8 default (no traffic_patterns): PDSCH does not count as iperf traffic (behaviour preserved)")

    # 9  Incompatible profile selection is a pre-CODING concern, not a scan concern:
    #    confirm the scheduler traffic modality does NOT leak into RCA's defaults.
    _expect(rca["traffic_patterns"] == [] and "pdsch" not in " ".join(gen.TRAFFIC_PATTERNS).lower(),
            "9 RCA keeps default iperf traffic patterns; PDSCH modality is SCHEDULER_SHORT-only")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S):")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("ALL SCANNER-MODALITY REGRESSION CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
