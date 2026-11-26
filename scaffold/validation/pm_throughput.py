#!/usr/bin/env python3
"""
pm_throughput.py — reusable, FEATURE-INDEPENDENT PM-sample validator + throughput
calculator. The Analyzer uses this to re-derive throughput from the raw per-carrier
PM sample JSONL files INDEPENDENTLY of any value the collector/Coder reported.

What it does (per carrier file):
  * Load a per-carrier JSONL of pm-sample/v1 lines (schema: pm-sample-schema.json).
  * VALIDATE identity (single carrier per file; consistent counter/unit), timestamps
    (monotonic, positive elapsed), sample ordering, and status.
  * Optionally CLIP to the actual traffic window [traffic_start_epoch, traffic_end_epoch]
    so the overall figure is traffic-aligned, NOT the whole collection session.
  * Compute PER-INTERVAL throughput between consecutive VALID samples using ACTUAL
    elapsed time, and the OVERALL figure as cumulative total valid delta / total valid
    elapsed (NOT an unweighted mean of interval rates).
  * Detect and EXCLUDE invalid data (missing/non-OK samples, non-monotonic or equal
    timestamps, counter reset/decrease) — never silently bridge a gap.
  * Distinguish a VALID result from INSUFFICIENT/INVALID evidence (verdict hint only;
    the Analyzer still owns the final triad verdict + acceptance comparison).

It NEVER invents a throughput and NEVER applies an acceptance threshold — that is the
Analyzer's job with owner-approved criteria. unit_scale: byte-volume counters -> 8
(bits). An unknown unit yields scale=None and the result is reported as a raw
counter-delta rate with scale_known=false (the Analyzer must not assert a bit-rate).

CLI:
  pm_throughput.py <carrier.jsonl> [--traffic-start EPOCH --traffic-end EPOCH] [--json]
Exit: 0 computed (valid or valid-low), 3 insufficient/invalid evidence, 2 usage/IO.
"""
from __future__ import annotations

import json
from pathlib import Path

# Unit -> bit scale. Feature-independent: only the universal byte->bit rule. An
# unknown unit is reported, never guessed.
_BYTE_UNITS = {"byte", "bytes", "b", "octet", "octets"}


class PmThroughputError(Exception):
    """Fail-closed error for an unreadable/contradictory sample file."""


def unit_scale(unit: str | None) -> int | None:
    if unit is None:
        return None
    u = str(unit).strip().lower()
    if u in _BYTE_UNITS:
        return 8
    if u in ("bit", "bits"):
        return 1
    return None  # unknown unit -> scale unknown (surfaced, not guessed)


def load_samples(path: Path | str) -> list[dict]:
    """Read a per-carrier JSONL file into a list of sample dicts (in file order).
    Fail-closed on an unreadable file or a non-object line."""
    p = Path(path)
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise PmThroughputError(f"cannot read sample file {p}: {exc}") from exc
    out: list[dict] = []
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError as exc:
            raise PmThroughputError(f"{p} line {i+1} is not valid JSON: {exc}") from exc
        if not isinstance(obj, dict):
            raise PmThroughputError(f"{p} line {i+1} is not a JSON object")
        out.append(obj)
    return out


def _sample_ts(s: dict) -> float | None:
    """Representative timestamp for a sample: the MIDPOINT of before/after when both
    present (best estimate of the read instant), else whichever is present."""
    b = s.get("ts_before_epoch")
    a = s.get("ts_after_epoch")
    if isinstance(b, (int, float)) and isinstance(a, (int, float)):
        return (float(b) + float(a)) / 2.0
    if isinstance(a, (int, float)):
        return float(a)
    if isinstance(b, (int, float)):
        return float(b)
    return None


def compute(samples: list[dict], *, traffic_start: float | None = None,
            traffic_end: float | None = None) -> dict:
    """Validate + compute throughput for ONE carrier's samples.

    Returns a structured result:
      {
        carrier_id, counter_name, unit, scale_known,
        samples_total, samples_ok, samples_used,
        intervals: [ {from_index,to_index,delta,elapsed_s,throughput_bps|None,valid,reason} ],
        overall: { total_delta, total_elapsed_s, throughput_bps|None } | None,
        window: { start, end, source },
        anomalies: [ "..." ],
        sufficiency: "VALID" | "VALID_LOW_OR_ZERO" | "INSUFFICIENT",
        notes: [ ... ],
      }
    sufficiency is a HINT for the Analyzer, never a final verdict and never an
    acceptance comparison. INSUFFICIENT => the Analyzer must treat it as
    INCONCLUSIVE (no valid traffic-aligned interval), NOT as a low throughput.
    """
    res: dict = {
        "carrier_id": None, "node": None, "mo": None, "counter_name": None,
        "unit": None, "scale_known": False,
        "samples_total": len(samples), "samples_ok": 0, "samples_used": 0,
        "intervals": [], "overall": None,
        "window": {"start": traffic_start, "end": traffic_end,
                   "source": "traffic_window" if (traffic_start is not None and traffic_end is not None) else "all_samples"},
        "anomalies": [], "sufficiency": "INSUFFICIENT", "notes": [],
    }
    if not samples:
        res["anomalies"].append("no samples in file")
        return res

    # Identity consistency: a single calculation MUST be one carrier, one node,
    # one MO, and one counter (mixing any of these means the series is not a single
    # coherent measurement). These are fail-closed. Unit must be scale-compatible;
    # a mixed/unknown unit is surfaced and makes the bit-rate scale unknown rather
    # than guessed.
    def _distinct(field):
        return {str(s.get(field)) for s in samples if s.get(field) is not None}

    for field in ("carrier_id", "node", "mo", "counter_name"):
        vals = _distinct(field)
        if len(vals) > 1:
            raise PmThroughputError(
                f"sample file mixes multiple {field} values ({sorted(vals)}); a single "
                "throughput calculation must use one carrier/node/MO/counter")
    res["carrier_id"] = next(iter(_distinct("carrier_id")), None)
    res["node"] = next(iter(_distinct("node")), None)
    res["mo"] = next(iter(_distinct("mo")), None)
    res["counter_name"] = next(iter(_distinct("counter_name")), None)
    units = {str(s.get("unit")) for s in samples if s.get("unit") not in (None, "")}
    if len(units) > 1:
        res["anomalies"].append(f"file mixes multiple unit values: {sorted(units)}")
    res["unit"] = next(iter(units), None) if len(units) == 1 else (sorted(units) if units else None)
    scale = unit_scale(res["unit"] if isinstance(res["unit"], str) else None)
    res["scale_known"] = scale is not None

    # Classify every sample by original file position. We keep the ORIGINAL
    # adjacency so a dropped (non-OK / unparsable) sample between two OK samples is
    # NOT silently bridged: an interval is only counted when its two endpoints are
    # ORIGINALLY ADJACENT usable samples (no skipped sample in between).
    # usable entry: (sample_index, value, ts, raw_sample, orig_pos)
    usable = []
    for pos, s in enumerate(samples):
        if str(s.get("status")) != "OK":
            continue
        v = s.get("value")
        ts = _sample_ts(s)
        if not isinstance(v, (int, float)) or ts is None:
            res["anomalies"].append(f"sample {pos}: OK but missing numeric value or timestamp")
            continue
        usable.append((s.get("sample_index", pos), float(v), ts, s, pos))
    res["samples_ok"] = len(usable)

    # Window handling: when a traffic window is given, we keep the last-before-start
    # and first-after-end samples as REPORTED anchors so a reviewer sees the window
    # context, but intervals that STRADDLE a window boundary are NOT counted in the
    # authoritative total (they would include counter volume accumulated OUTSIDE the
    # traffic window, and we do not estimate a partial delta without evidence). Only
    # intervals with BOTH endpoints inside [start,end] contribute to the total.
    in_window = None  # set of orig positions inside the window, or None (no window)
    if traffic_start is not None and traffic_end is not None:
        if traffic_end <= traffic_start:
            res["anomalies"].append("traffic window end <= start (invalid window)")
            return res
        inside = [u for u in usable if traffic_start <= u[2] <= traffic_end]
        before = [u for u in usable if u[2] < traffic_start]
        after = [u for u in usable if u[2] > traffic_end]
        in_window = {u[4] for u in inside}
        anchors = []
        if before:
            anchors.append(max(before, key=lambda u: u[2]))  # last before start
        if after:
            anchors.append(min(after, key=lambda u: u[2]))   # first after end
        usable = sorted(inside + anchors, key=lambda u: u[2])
        if not inside:
            res["notes"].append("no samples fell strictly inside the traffic window")

    res["samples_used"] = len(usable)
    if len(usable) < 2:
        res["anomalies"].append("fewer than 2 usable samples -> cannot form an interval")
        return res

    # Per-interval throughput between consecutive usable samples.
    total_delta = 0.0
    total_elapsed = 0.0
    any_valid = False
    for (i0, v0, t0, _, p0), (i1, v1, t1, _, p1) in zip(usable, usable[1:]):
        elapsed = t1 - t0
        delta = v1 - v0
        valid = True
        reason = ""
        counts_to_total = True
        if elapsed <= 0:
            valid, reason = False, "non-positive elapsed time between samples"
        elif delta < 0:
            valid, reason = False, "counter decreased (reset or wrap) between samples"
        elif p1 != p0 + 1:
            # Original file positions are not adjacent -> at least one sample was
            # DROPPED (non-OK / unparsable) between these two. Do NOT bridge it.
            valid, reason = False, (
                f"non-adjacent samples (a dropped/invalid sample lies between file "
                f"positions {p0} and {p1}) -> gap not bridged")
        elif in_window is not None and not (p0 in in_window and p1 in in_window):
            # A window is defined and this interval has an endpoint OUTSIDE it
            # (a boundary anchor). Report it, but do NOT count its full delta in the
            # authoritative traffic-active total (no partial-delta estimation).
            counts_to_total = False
            reason = "boundary-straddling interval (endpoint outside traffic window) -> excluded from total"
        tput = None
        if valid:
            if scale is not None and elapsed > 0:
                tput = scale * delta / elapsed
            if counts_to_total:
                total_delta += delta
                total_elapsed += elapsed
                any_valid = True
        else:
            res["anomalies"].append(f"interval {i0}->{i1}: {reason}")
        res["intervals"].append({
            "from_index": i0, "to_index": i1,
            "delta": delta, "elapsed_s": elapsed,
            "throughput_bps": tput, "valid": valid,
            "counted_in_total": bool(valid and counts_to_total),
            "reason": reason,
        })

    if any_valid and total_elapsed > 0:
        overall_tput = (scale * total_delta / total_elapsed) if scale is not None else None
        res["overall"] = {
            "total_delta": total_delta, "total_elapsed_s": total_elapsed,
            "throughput_bps": overall_tput,
        }
        # Sufficiency hint: VALID if any positive movement; VALID_LOW_OR_ZERO if the
        # counter did not advance across the valid window (a real zero/low result,
        # distinct from INSUFFICIENT which means we could not measure at all).
        res["sufficiency"] = "VALID" if total_delta > 0 else "VALID_LOW_OR_ZERO"
    else:
        res["anomalies"].append("no valid interval with positive elapsed time -> insufficient evidence")
        res["sufficiency"] = "INSUFFICIENT"
    return res


def compute_file(path: Path | str, *, traffic_start: float | None = None,
                 traffic_end: float | None = None) -> dict:
    return compute(load_samples(path), traffic_start=traffic_start, traffic_end=traffic_end)


def _main(argv: list[str]) -> int:
    import argparse
    import sys
    ap = argparse.ArgumentParser(description="Validate + compute throughput from a per-carrier PM sample JSONL.")
    ap.add_argument("sample_file", type=Path)
    ap.add_argument("--traffic-start", type=float, default=None, help="Traffic window start epoch (align the overall figure).")
    ap.add_argument("--traffic-end", type=float, default=None, help="Traffic window end epoch.")
    ap.add_argument("--json", action="store_true", help="Emit the full result as JSON.")
    args = ap.parse_args(argv)
    try:
        res = compute_file(args.sample_file, traffic_start=args.traffic_start, traffic_end=args.traffic_end)
    except PmThroughputError as exc:
        print(f"PM-THROUGHPUT ERROR (fail-closed): {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        ov = res.get("overall")
        print(f"carrier={res['carrier_id']} counter={res['counter_name']} unit={res['unit']} "
              f"used={res['samples_used']}/{res['samples_total']} sufficiency={res['sufficiency']}")
        if ov and ov.get("throughput_bps") is not None:
            print(f"overall = {ov['throughput_bps']:.1f} bit/s "
                  f"(delta={ov['total_delta']} over {ov['total_elapsed_s']:.3f}s)")
        if res["anomalies"]:
            print("anomalies: " + "; ".join(res["anomalies"]))
    return 0 if res["sufficiency"] != "INSUFFICIENT" else 3


if __name__ == "__main__":
    import sys
    sys.exit(_main(sys.argv[1:]))
