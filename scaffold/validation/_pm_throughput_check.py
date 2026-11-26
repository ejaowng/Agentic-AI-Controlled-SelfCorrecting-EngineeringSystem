#!/usr/bin/env python3
"""
Offline regression for periodic PM-sample collection + timestamp-based throughput
(Stage: periodic PM). No live network.

Exercises the REAL calculator (pm_throughput.py), the REAL analyzer-input PM
branch (generate_test_analyzer_input._collect_pm_samples), and the REAL collector's
parse/sample shape (pm_sample_collect._parse_counter_value) — all offline with
synthetic per-carrier JSONL.

Cases (map to the approved point-7 checklist):
  1  normal periodic collection + timestamped parse                 -> VALID, overall ~ expected
  2  per-interval + overall (cumulative-delta) correctness           -> matches hand calc; != unweighted mean
  3  unequal sampling intervals                                      -> uses ACTUAL elapsed, cumulative-delta
  4  traffic-window alignment (collection longer than traffic)       -> windowed overall >> whole-session overall
  5  counter reset / decrease                                        -> that interval invalid, excluded, not bridged
  6  invalid timestamps (non-positive elapsed)                       -> interval invalid, excluded
  7  missing / non-OK samples                                        -> treated as gap, not silently valid
  8  separate carrier attribution                                    -> mixed carrier_id in one file -> fail-closed
  9  two-snapshot (start/end only) compatibility                     -> single-interval VALID
  10 valid-low vs insufficient distinction                          -> zero-advance=VALID_LOW; no-interval=INSUFFICIENT
  11 analyzer-input PM branch integration                           -> pm_throughput block present + per-carrier results
  12 PMM non-regression                                             -> no pm_samples dir -> no pm_throughput key
  13 byte unit scale (x8)                                           -> bits math correct; unknown unit -> scale_known=false
  14 trace timestamp correlation handle                             -> interval timestamps exposed for correlation

Run: python3 _pm_throughput_check.py   (exit 0 all pass, 1 a failure)
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import pm_throughput as PT                       # noqa: E402
import generate_test_analyzer_input as GEN       # noqa: E402
sys.path.insert(0, str(HERE.parent))
import pm_sample_collect as COL                  # noqa: E402

FAILS = 0


def _ok(name, cond, detail=""):
    global FAILS
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + ("" if cond else f" :: {detail}"))
    if not cond:
        FAILS += 1


def _sample(idx, carrier, counter, value, tb, ta, unit="bytes", status="OK"):
    return {"schema": "pm-sample/v1", "carrier_id": carrier, "counter_name": counter,
            "unit": unit, "mo": f"MO_{carrier}", "node": "nodeX", "value": value,
            "ts_before_epoch": tb, "ts_after_epoch": ta,
            "ts_before_iso": "x", "ts_after_iso": "x", "status": status,
            "pget_command": f"pget MO_{carrier} {counter}", "raw_output": f"{counter} {value}",
            "sample_index": idx}


def _write(tmp, name, samples):
    p = tmp / name
    p.write_text("\n".join(json.dumps(s) for s in samples) + "\n", encoding="utf-8")
    return p


def main():
    tmp = Path(tempfile.mkdtemp(prefix="pmchk_"))

    # 1. normal: counter rises 0..1e9 bytes over 10s in 5 equal 2s steps.
    s1 = [_sample(i, "C", "cnt", v, t, t + 0.05) for i, (v, t) in enumerate(
        [(0, 100.0), (250_000_000, 102.0), (500_000_000, 104.0), (750_000_000, 106.0), (1_000_000_000, 108.0)])]
    r1 = PT.compute(s1)
    # overall = 8 * 1e9 / (108-100 mid-based) ; mids: 100.025..108.025 -> 8.0s
    _ok("1 normal periodic -> VALID", r1["sufficiency"] == "VALID" and r1["overall"]["throughput_bps"] is not None, json.dumps(r1["overall"]))
    _ok("1b overall ~1.0 Gbit/s", abs(r1["overall"]["throughput_bps"] - 1_000_000_000) < 5_000_000, str(r1["overall"]))

    # 2. per-interval vs cumulative: unequal deltas but equal time -> cumulative != mean only when times differ (here same);
    # construct unequal TIME to separate the two in case 3. Here verify per-interval count + overall present.
    _ok("2 four intervals retained", len([i for i in r1["intervals"] if i["valid"]]) == 4, str(len(r1["intervals"])))

    # 3. unequal intervals: big delta over long time, small delta over short time.
    s3 = [_sample(0, "C", "cnt", 0, 0.0, 0.01),
          _sample(1, "C", "cnt", 1_000_000_000, 10.0, 10.01),   # +1e9 over 10s
          _sample(2, "C", "cnt", 1_010_000_000, 11.0, 11.01)]   # +1e7 over 1s
    r3 = PT.compute(s3)
    # cumulative overall = 8*(1.01e9)/(11-0 mid ~11s) ; unweighted mean of interval rates would be
    # mean(8e9/10, 8e7/1)=mean(8e8,8e7)=4.4e8 -> cumulative ~7.35e8 differs.
    cum = r3["overall"]["throughput_bps"]
    mean_rates = sum(i["throughput_bps"] for i in r3["intervals"] if i["valid"]) / 2
    _ok("3 unequal intervals use cumulative-delta (not mean)", abs(cum - mean_rates) > 1e8, f"cum={cum:.0f} mean={mean_rates:.0f}")

    # 4. traffic-window alignment: 100s collection, traffic only during [40,60].
    # counter flat before/after, rises only in-window -> whole-session dilutes.
    pts = []
    val = 0
    for k in range(0, 101, 10):   # samples at t=0,10,...,100
        if 40 <= k <= 60:
            val += 500_000_000      # rises in-window
        pts.append((val, float(k)))
    s4 = [_sample(i, "C", "cnt", v, t, t + 0.01) for i, (v, t) in enumerate(pts)]
    whole = PT.compute(s4)["overall"]["throughput_bps"]
    windowed = PT.compute(s4, traffic_start=40.0, traffic_end=60.0)["overall"]["throughput_bps"]
    _ok("4 window alignment: windowed >> whole-session", windowed > whole * 2, f"whole={whole:.0f} windowed={windowed:.0f}")

    # 5. counter reset/decrease mid-series.
    s5 = [_sample(0, "C", "cnt", 1_000_000_000, 0.0, 0.01),
          _sample(1, "C", "cnt", 2_000_000_000, 5.0, 5.01),
          _sample(2, "C", "cnt", 100, 10.0, 10.01),             # RESET
          _sample(3, "C", "cnt", 500_000_000, 15.0, 15.01)]
    r5 = PT.compute(s5)
    inv5 = [i for i in r5["intervals"] if not i["valid"]]
    _ok("5 counter reset -> interval invalid + excluded", any("decreas" in i["reason"] for i in inv5), str(inv5))
    _ok("5b reset not bridged (overall from valid only)", r5["overall"]["total_delta"] == 1_000_000_000 + 499_999_900, str(r5["overall"]))

    # 6. invalid timestamp (equal -> non-positive elapsed).
    s6 = [_sample(0, "C", "cnt", 0, 5.0, 5.01), _sample(1, "C", "cnt", 1_000_000, 5.0, 5.0)]
    r6 = PT.compute(s6)
    _ok("6 non-positive elapsed -> interval invalid", any(not i["valid"] and "elapsed" in i["reason"] for i in r6["intervals"]), str(r6["intervals"]))

    # 7. missing / non-OK sample in the middle.
    s7 = [_sample(0, "C", "cnt", 0, 0.0, 0.01),
          _sample(1, "C", "cnt", None, 5.0, 5.01, status="READ_ERROR"),
          _sample(2, "C", "cnt", 1_000_000_000, 10.0, 10.01)]
    r7 = PT.compute(s7)
    _ok("7 non-OK sample NOT bridged (gap => INSUFFICIENT, no counted interval)",
        r7["sufficiency"] == "INSUFFICIENT" and not any(i.get("counted_in_total") for i in r7["intervals"]),
        str((r7["sufficiency"], [i.get("counted_in_total") for i in r7["intervals"]])))
    _ok("7b non-OK recorded, not silently valid", r7["samples_ok"] == 2 and r7["samples_total"] == 3, str((r7["samples_ok"], r7["samples_total"])))

    # 8. carrier attribution: mixed carrier_id in one file -> fail-closed.
    s8 = [_sample(0, "C", "cnt", 0, 0.0, 0.01), _sample(1, "D", "cnt", 1, 5.0, 5.01)]
    raised = False
    try:
        PT.compute(s8)
    except PT.PmThroughputError:
        raised = True
    _ok("8 mixed carrier_id -> fail-closed", raised)

    # 9. two-snapshot start/end only -> single valid interval.
    s9 = [_sample(0, "C", "cnt", 434770, 0.0, 0.1), _sample(1, "C", "cnt", 28_823_640_976, 270.0, 270.1)]
    r9 = PT.compute(s9)
    _ok("9 two-snapshot compat -> 1 interval VALID", len(r9["intervals"]) == 1 and r9["sufficiency"] == "VALID", str(r9["sufficiency"]))

    # 10. valid-low/zero vs insufficient.
    s10z = [_sample(0, "C", "cnt", 5, 0.0, 0.01), _sample(1, "C", "cnt", 5, 5.0, 5.01)]  # no advance
    s10i = [_sample(0, "C", "cnt", 5, 0.0, 0.01)]  # one sample -> cannot form interval
    _ok("10 zero-advance -> VALID_LOW_OR_ZERO", PT.compute(s10z)["sufficiency"] == "VALID_LOW_OR_ZERO")
    _ok("10b single sample -> INSUFFICIENT", PT.compute(s10i)["sufficiency"] == "INSUFFICIENT")

    # 11. analyzer-input PM branch integration (two carriers, separate files).
    md = tmp / "mission"
    (md / "results" / "pm_samples").mkdir(parents=True)
    _write(md / "results" / "pm_samples", "MB.jsonl", [_sample(i, "MB", "cnt", v, t, t + 0.01) for i, (v, t) in enumerate([(0, 0.0), (1_500_000_000, 1.0)])])
    _write(md / "results" / "pm_samples", "LB.jsonl", [_sample(i, "LB", "cnt", v, t, t + 0.01) for i, (v, t) in enumerate([(0, 0.0), (90_000_000, 8.0)])])
    pm = GEN._collect_pm_samples(md, None, None)
    _ok("11 PM branch available + 2 carriers", pm and pm["available"] and len(pm["carriers"]) == 2, json.dumps(pm) if pm else "None")
    cids = {c["result"]["carrier_id"] for c in pm["carriers"]}
    _ok("11b carriers kept separate (MB,LB)", cids == {"MB", "LB"}, str(cids))

    # 12. PMM non-regression: no pm_samples dir -> None.
    md2 = tmp / "pmm"
    (md2 / "results").mkdir(parents=True)
    _ok("12 no pm_samples dir -> PM branch omitted", GEN._collect_pm_samples(md2, None, None) is None)

    # 13. byte scale x8 and unknown unit.
    s13u = [_sample(0, "C", "cnt", 0, 0.0, 0.01, unit="widgets"), _sample(1, "C", "cnt", 1000, 1.0, 1.01, unit="widgets")]
    r13 = PT.compute(s13u)
    _ok("13 unknown unit -> scale_known false, bps None", (not r13["scale_known"]) and r13["overall"]["throughput_bps"] is None, str(r13["overall"]))
    _ok("13b byte unit -> scale_known true", PT.compute(s9)["scale_known"] is True)

    # 14. trace correlation handle: per-interval timestamps/indices exposed.
    _ok("14 intervals expose indices+elapsed for correlation",
        all(("from_index" in i and "to_index" in i and "elapsed_s" in i) for i in r1["intervals"]))

    # collector parse sanity (offline, no network).
    _ok("COL parse: extracts value after counter name",
        COL._parse_counter_value("NRCellDU=X cnt 123456\nTotal: 1 MOs", "cnt", "NRCellDU=X") == 123456)
    _ok("COL parse: missing value -> None",
        COL._parse_counter_value("Total: 0 MOs", "cnt", "NRCellDU=X") is None)

    # ----- focused regressions for the five code-level concerns ----- #

    # C1. Boundary anchors must NOT contribute their full delta to the total.
    # Samples: t=35(before),45(in),55(in),65(after). Counter rises 1e9 each step.
    # In-window interval 45->55 is the ONLY one that should count; the 35->45 and
    # 55->65 straddling anchors must be excluded from total_delta.
    c1 = [_sample(0, "C", "cnt", 0, 35.0, 35.01),
          _sample(1, "C", "cnt", 1_000_000_000, 45.0, 45.01),
          _sample(2, "C", "cnt", 2_000_000_000, 55.0, 55.01),
          _sample(3, "C", "cnt", 3_000_000_000, 65.0, 65.01)]
    rc1 = PT.compute(c1, traffic_start=40.0, traffic_end=60.0)
    _ok("C1 boundary anchors excluded from total (only in-window delta counted)",
        rc1["overall"]["total_delta"] == 1_000_000_000, str(rc1["overall"]))
    straddle = [i for i in rc1["intervals"] if not i.get("counted_in_total") and i["valid"]]
    _ok("C1b straddling intervals reported but not counted",
        len(straddle) == 2 and all("boundary" in i["reason"] for i in straddle), str([i["reason"] for i in straddle]))

    # C2. A dropped (non-OK) sample between two OK samples must NOT be bridged.
    # OK@0, BAD@5, OK@10 -> the 0->10 interval spans the dropped sample => invalid.
    c2 = [_sample(0, "C", "cnt", 0, 0.0, 0.01),
          _sample(1, "C", "cnt", None, 5.0, 5.01, status="READ_ERROR"),
          _sample(2, "C", "cnt", 1_000_000_000, 10.0, 10.01)]
    rc2 = PT.compute(c2)
    counted = [i for i in rc2["intervals"] if i.get("counted_in_total")]
    _ok("C2 dropped sample not bridged (no counted interval across the gap)",
        len(counted) == 0 and rc2["sufficiency"] == "INSUFFICIENT", str((len(counted), rc2["sufficiency"])))
    _ok("C2b gap interval flagged non-adjacent", any("non-adjacent" in i["reason"] for i in rc2["intervals"]), str([i["reason"] for i in rc2["intervals"]]))

    # C2c. Contrast: three consecutive OK samples DO bridge normally (adjacency ok).
    c2c = [_sample(0, "C", "cnt", 0, 0.0, 0.01),
           _sample(1, "C", "cnt", 500_000_000, 5.0, 5.01),
           _sample(2, "C", "cnt", 1_000_000_000, 10.0, 10.01)]
    _ok("C2c consecutive OK samples -> 2 counted intervals",
        len([i for i in PT.compute(c2c)["intervals"] if i.get("counted_in_total")]) == 2)

    # C3. Node / MO consistency fail-closed.
    for field, bad in (("node", "nodeY"), ("mo", "MO_OTHER"), ("counter_name", "other")):
        base = _sample(0, "C", "cnt", 0, 0.0, 0.01)
        other = _sample(1, "C", "cnt", 1, 5.0, 5.01)
        other[field] = bad
        raised = False
        try:
            PT.compute([base, other])
        except PT.PmThroughputError:
            raised = True
        _ok(f"C3 mixed {field} -> fail-closed", raised)

    # C3b. Schema accepts the optional cell field (collector writes it).
    try:
        import jsonschema
        sch = json.loads((HERE / "pm-sample-schema.json").read_text())
        smp = {"schema": "pm-sample/v1", "carrier_id": "C", "counter_name": "cnt",
               "unit": "bytes", "mo": "MO", "node": "n", "value": 1,
               "ts_before_epoch": 1.0, "ts_after_epoch": 1.1, "status": "OK",
               "cell": "cellX", "sample_index": 0}
        jsonschema.Draft202012Validator(sch).validate(smp)
        _ok("C3b schema accepts optional 'cell' field", True)
    except Exception as e:  # noqa: BLE001
        _ok("C3b schema accepts optional 'cell' field", False, str(e).splitlines()[0])

    # C4. Parser validates against MO + exact counter token.
    # (a) prefix counter must not match a longer counter's line.
    _ok("C4 exact-token: 'cnt' does not match 'cntExtra' line",
        COL._parse_counter_value("NRCellDU=X cntExtra 999\n", "cnt", "NRCellDU=X") is None)
    # (b) wrong-MO line is rejected even if the counter appears.
    _ok("C4b wrong-MO line rejected",
        COL._parse_counter_value("NRCellDU=OTHER cnt 42\n", "cnt", "NRCellDU=X") is None)
    # (c) correct MO + exact counter -> parsed.
    _ok("C4c correct MO + exact counter -> value",
        COL._parse_counter_value("NRCellDU=X cnt 42\nTotal: 1 MOs", "cnt", "NRCellDU=X") == 42)

    # C5. Collector is a recognized recorded skill script (ledgered via recorder).
    import record_rdt_step as RR
    _ok("C5 pm_sample_collect.py recognized by record_rdt_step",
        "pm_sample_collect.py" in RR.KNOWN_SKILL_SCRIPTS and
        RR._leading_script("python3 scaffold/pm_sample_collect.py --mo X") == "pm_sample_collect.py")

    print()
    if FAILS:
        print(f"{FAILS} case(s) FAILED")
        return 1
    print("all PM-throughput cases PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
