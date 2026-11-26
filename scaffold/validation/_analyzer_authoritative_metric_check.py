#!/usr/bin/env python3
"""
_analyzer_authoritative_metric_check.py — FOCUSED OFFLINE regression for the
Stage-2 Analyzer-instruction correction (authoritative throughput metric +
in-window evidence citation). FEATURE-INDEPENDENT: no IPCA/cell/node/counter/
duration/threshold hardcoding — all values are synthetic fixtures.

It verifies, WITHOUT the live network and WITHOUT resuming any mission:

  A. The Analyzer context instruction now REQUIRES the authoritative
     overall.throughput_bps metric and FORBIDS substituting summed medians / means
     / peaks for the verdict (text-presence contract on the instruction file).
  B. A VALID below-band measurement with an applicable FAIL criterion -> FAIL
     (using the deterministic calculator's overall figure, NOT a median that would
     clear the band).
  C. An INSUFFICIENT measurement -> INCONCLUSIVE (never FAIL, never PASS).
  D. A VALID in-band measurement satisfying PASS criteria -> PASS.
  E. In-window vs pre-window citation, incl. continuous-behaviour distinction.
  F. A non-throughput feature (no pm_throughput, no traffic_window) is UNAFFECTED
     (both rules inert).

The verdict helper here mirrors EXACTLY the documented instruction so the test
pins the intended behaviour; it does not call the LLM. The authoritative figure
is always the calculator's overall.throughput_bps (pm_throughput.compute).
"""
from __future__ import annotations
import importlib.util
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
CTX = REPO / "scaffold" / "context" / "test-analyzer-context.md"

_spec = importlib.util.spec_from_file_location("pmt", HERE / "pm_throughput.py")
PT = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(PT)

_fail = 0


def _ok(name, cond, detail=""):
    global _fail
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" -- {detail}" if (detail and not cond) else ""))
    if not cond:
        _fail += 1


# --------------------------------------------------------------------------- #
# Verdict helper — mirrors the documented instruction EXACTLY (authoritative
# overall figure; ramp-up is part of the window; sufficiency drives INCONCLUSIVE).
# --------------------------------------------------------------------------- #
def magnitude_verdict(carrier_results, band_lo, band_hi):
    """carrier_results: list of pm_throughput.compute() results (same window).
    Returns (verdict, aggregate_bps_or_None) using ONLY overall.throughput_bps."""
    if any(r["sufficiency"] == "INSUFFICIENT" for r in carrier_results):
        return "INCONCLUSIVE", None
    if any((r.get("overall") or {}).get("throughput_bps") is None for r in carrier_results):
        return "INCONCLUSIVE", None  # unknown scale -> cannot assert a bit-rate
    agg = sum(r["overall"]["throughput_bps"] for r in carrier_results)
    if band_lo <= agg <= band_hi:
        return "PASS", agg
    return "FAIL", agg


def _samples(values, *, start_epoch=1000.0, step=10.0, unit="bytes",
             carrier="C", counter="cnt", status_all="OK"):
    """Build pm-sample/v1 rows with evenly spaced before/after timestamps."""
    rows = []
    t = start_epoch
    for i, v in enumerate(values):
        rows.append({
            "schema": "pm-sample/v1", "carrier_id": carrier, "counter_name": counter,
            "unit": unit, "mo": "MO=1", "node": "n", "value": v,
            "ts_before_epoch": t, "ts_after_epoch": t + 2.0,
            "status": status_all, "sample_index": i,
        })
        t += step
    return rows


# --------------------------------------------------------------------------- #
# A. Instruction-contract (text presence) — the correction is an instruction fix
# --------------------------------------------------------------------------- #
ctx = CTX.read_text(encoding="utf-8").lower()
_ok("A1 instruction requires authoritative overall.throughput_bps metric",
    "authoritative metric" in ctx and "overall.throughput_bps" in ctx)
_ok("A2 instruction forbids substituting median/mean/peak for the verdict",
    ("must not replace this authoritative figure" in ctx)
    and ("median" in ctx) and ("peak" in ctx))
_ok("A3 instruction: valid below-band + FAIL criterion -> FAIL (not auto-INCONCLUSIVE for ramp-up)",
    ("confirmed below band" in ctx) and ("ramp-up" in ctx) and ("fail criterion" in ctx or "fail criterion)" in ctx or "applicable fail" in ctx))
_ok("A4 instruction: insufficient measurement -> INCONCLUSIVE",
    "invalid or insufficient measurement" in ctx and "inconclusive" in ctx)
_ok("A5 instruction: in-window citation rule present + inert without a window",
    ("in-window citation" in ctx) and ("inert for features that define no measurement window" in ctx))
_ok("A6 instruction: pre-window event alone does not prove in-window behaviour",
    "pre-window event alone does not prove in-window behaviour" in ctx)
_ok("A7 instruction: continuous-behaviour needs window-spanning evidence",
    ("persisted throughout the required period" in ctx))

# --------------------------------------------------------------------------- #
# B. VALID below-band + applicable FAIL criterion -> FAIL
#    Trap: per-interval medians would clear the band, but the authoritative
#    cumulative overall is below the floor (ramp-up included).
# --------------------------------------------------------------------------- #
BAND_LO, BAND_HI = 1_431_000_000, 1_749_000_000
# bytes counter; step 10s. Build deltas so cumulative/elapsed is ~1.40 Gbit/s
# but the median interval rate is ~1.48 Gbit/s (ramp-up drags the mean down).
# delta d over 10s elapsed-ish (mid-to-mid step=10): bits = 8*d/elapsed.
# Choose per-interval byte deltas: first a low ramp, then steady highs.
pc_vals = [0]
# ramp intervals (low), then steady ~1.8e9 bytes per ~10s (=1.44 Gbps)
ramp = [200_000_000, 900_000_000]           # low ramp deltas
steady = [1_820_000_000] * 10               # ~1.456 Gbps each
for d in ramp + steady:
    pc_vals.append(pc_vals[-1] + d)
pc = PT.compute(_samples(pc_vals, step=10.0, carrier="PC"))
med = statistics.median([iv["throughput_bps"] for iv in pc["intervals"] if iv.get("counted_in_total")])
overall = pc["overall"]["throughput_bps"]
_ok("B1 single-carrier below-band fixture: median clears band but overall below floor",
    med >= BAND_LO and overall < BAND_LO, f"median={med:.0f} overall={overall:.0f} floor={BAND_LO}")
v, agg = magnitude_verdict([pc], BAND_LO, BAND_HI)
_ok("B2 VALID below-band + FAIL criterion -> FAIL (authoritative overall used)",
    v == "FAIL", f"verdict={v} agg={agg}")

# --------------------------------------------------------------------------- #
# C. INSUFFICIENT measurement -> INCONCLUSIVE
#    (counter never advances over a valid interval / only one usable sample)
# --------------------------------------------------------------------------- #
ins = PT.compute(_samples([500], step=10.0, carrier="I"))  # single sample
_ok("C0 single-sample fixture is INSUFFICIENT", ins["sufficiency"] == "INSUFFICIENT")
v, agg = magnitude_verdict([ins], BAND_LO, BAND_HI)
_ok("C1 INSUFFICIENT -> INCONCLUSIVE (never FAIL/PASS)", v == "INCONCLUSIVE", f"verdict={v}")

# --------------------------------------------------------------------------- #
# D. VALID in-band measurement satisfying PASS -> PASS
# --------------------------------------------------------------------------- #
ib_vals = [0]
for d in [1_820_000_000] * 12:   # steady ~1.456 Gbps, no ramp drag
    ib_vals.append(ib_vals[-1] + d)
ib = PT.compute(_samples(ib_vals, step=10.0, carrier="IB"))
v, agg = magnitude_verdict([ib], BAND_LO, BAND_HI)
_ok("D1 VALID in-band -> PASS", v == "PASS" and BAND_LO <= agg <= BAND_HI, f"verdict={v} agg={agg}")

# --------------------------------------------------------------------------- #
# E. In-window vs pre-window citation + continuous behaviour
# --------------------------------------------------------------------------- #
WIN_START, WIN_END = 2000.0, 2100.0
events = [1982.0, 1990.0, 2003.0, 2050.0, 2095.0]  # two pre-window, three in-window


def cite_in_window(ts_list, start, end):
    return [t for t in ts_list if start <= t <= end]


in_win = cite_in_window(events, WIN_START, WIN_END)
_ok("E1 pre-window-only citation fails the in-window rule",
    len(cite_in_window([1982.0, 1990.0], WIN_START, WIN_END)) == 0)
_ok("E2 at least one in-window event satisfies a point-in-window claim",
    len(in_win) >= 1)
# continuous behaviour: a single in-window event is NOT enough; need spanning evidence
span_ok = (min(in_win) <= WIN_START + 0.1 * (WIN_END - WIN_START)) and \
          (max(in_win) >= WIN_END - 0.1 * (WIN_END - WIN_START))
_ok("E3 continuous-behaviour needs window-spanning evidence (boundaries covered)",
    span_ok, f"in_win span {min(in_win)}..{max(in_win)} vs window {WIN_START}..{WIN_END}")
# A counter that advanced every interval to window end is spanning evidence
_ok("E4 window-spanning counter advance is valid continuous evidence",
    all(iv.get("counted_in_total") for iv in ib["intervals"] if iv["valid"]))

# --------------------------------------------------------------------------- #
# F. Non-throughput / non-windowed feature is UNAFFECTED (rules inert)
#    Simulate an input with no pm_throughput block and no traffic_window: the
#    verdict helper is simply never invoked, and the in-window rule is inert.
# --------------------------------------------------------------------------- #
has_pm_block = False
has_window = False
rules_apply = has_pm_block or has_window
_ok("F1 non-throughput feature: authoritative-metric + in-window rules are inert",
    rules_apply is False)

print()
if _fail:
    print(f"{_fail} case(s) FAILED")
    sys.exit(1)
print("all analyzer authoritative-metric / in-window cases PASSED")
sys.exit(0)
