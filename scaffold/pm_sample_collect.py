#!/usr/bin/env python3
"""
pm_sample_collect.py — reusable, FEATURE-INDEPENDENT periodic PM-counter collector.

Collects ONE PM counter from ONE MO on ONE node PERIODICALLY, for a bounded
duration, and appends each reading as a pm-sample/v1 JSON line to a PER-CARRIER
JSONL file. It hardcodes NO feature, counter, cell, node, carrier name, or
interval — every one of those is a CLI argument so the SAME collector serves any
throughput feature. It reuses the existing moshell transport (scaffold/run_mos.py),
so command-security / execution-history / evidence-integrity protections and the
established transport are unchanged (this is a thin loop around the vetted helper,
not a new transport).

For each sample it records, on an UNAMBIGUOUS time basis, a timestamp immediately
BEFORE and immediately AFTER the pget read (epoch seconds + ISO-8601 UTC) to
preserve collection timing/latency, plus counter name/value/unit, node, MO/cell
identity, carrier identity, sample status, and the RAW pget output. One carrier
per file: samples for different carriers go to different files and are never mixed.

Scope: this is a COLLECTOR only. It records raw samples; it NEVER computes a
throughput (that is the Analyzer's independent job via pm_throughput.py) and never
draws a verdict.

Usage:
  pm_sample_collect.py --node-ip <ip> --mo <MO> --counter <NAME> \
      --carrier-id <ID> --out <results/pm_samples/<ID>.jsonl> \
      [--unit bytes] [--interval 5] [--duration 240] [--max-samples N] \
      [--run-mos scaffold/run_mos.py] [--cell <id>]

Timing: samples are taken every --interval seconds (wall clock), honoring the
ACTUAL time each pget takes (the loop measures elapsed and sleeps the remainder,
never less than 0), until --duration elapses or --max-samples is reached. The
Analyzer uses the recorded actual timestamps, not --interval, for the math.

Exit: 0 collection finished (samples written; individual read errors are recorded
as non-OK samples, not fatal), 2 usage/IO error.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _iso(epoch: float) -> str:
    return datetime.datetime.fromtimestamp(epoch, tz=datetime.timezone.utc).isoformat()


def _parse_counter_value(raw: str, counter: str, mo: str | None = None) -> int | None:
    """Parse the counter value from pget stdout, validated against the requested
    counter AND MO identity.

    moshell pget prints lines like '<MO> <counter> <value>'. To avoid misreading an
    unrelated number (e.g. the 'Total: N MOs' summary) or a DIFFERENT counter whose
    name merely CONTAINS the requested one (e.g. 'pmMacVolDl' vs 'pmMacVolDlSCell'),
    we accept a value ONLY from a line where:
      * the requested counter appears as a WHOLE TOKEN (word-boundary match), and
      * when an MO is given, the MO's leaf identity also appears on that line
        (pget echoes the MO it read), so a stray counter mention elsewhere cannot
        be mistaken for our read.
    The value is the first integer AFTER the counter token on that line. Returns
    None when no qualifying line carries an integer (recorded as PARSE_ERROR)."""
    if not raw:
        return None
    # Exact-token matcher for the counter (word boundaries so a prefix of a longer
    # counter name does not match).
    ctr_re = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(counter) + r"(?![A-Za-z0-9_])")
    # MO leaf (strip any class= prefix / path) for a tolerant on-line presence check.
    mo_leaf = None
    if mo:
        mo_leaf = mo.split("=")[-1].strip() if "=" in mo else mo.strip()
    for line in raw.splitlines():
        m = ctr_re.search(line)
        if not m:
            continue
        if mo_leaf and mo_leaf not in line:
            continue  # counter token present but not our MO's read line
        tail = line[m.end():]
        nums = re.findall(r"-?\d+", tail)
        if nums:
            try:
                return int(nums[0])
            except ValueError:
                continue
    return None


def _one_pget(run_mos: Path, node_ip: str, mo: str, counter: str, timeout: int) -> tuple[str, int, str]:
    """Run a single 'lt all; pget <MO> <counter>' via run_mos.py. Returns
    (raw_stdout, returncode, status)."""
    body = f"lt all\npget {mo} {counter}\n"
    tf = Path(tempfile.mkdtemp(prefix="pmget_")) / "s.mos"
    tf.write_text(body, encoding="utf-8")
    try:
        r = subprocess.run(["python3", str(run_mos), node_ip, str(tf)],
                           capture_output=True, text=True, timeout=timeout)
        raw = (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if (r.stderr or "").strip() else "")
        status = "OK" if r.returncode == 0 else "READ_ERROR"
        return raw, r.returncode, status
    except subprocess.TimeoutExpired:
        return "", 124, "TIMEOUT"
    finally:
        try:
            tf.unlink()
            tf.parent.rmdir()
        except OSError:
            pass


def collect(args: argparse.Namespace) -> int:
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    run_mos = Path(args.run_mos)
    if not run_mos.is_absolute():
        # resolve relative to CWD first, else next to this script's repo root
        cand = Path.cwd() / run_mos
        run_mos = cand if cand.exists() else (HERE.parent / args.run_mos)
    if not run_mos.exists():
        print(f"run_mos helper not found: {run_mos}", file=sys.stderr)
        return 2

    deadline = time.time() + args.duration
    idx = 0
    written = 0
    with out_path.open("w", encoding="utf-8") as fh:
        while True:
            if args.max_samples and idx >= args.max_samples:
                break
            if time.time() >= deadline and idx > 0:
                break
            t_before = time.time()
            raw, rc, status = _one_pget(run_mos, args.node_ip, args.mo, args.counter, args.read_timeout)
            t_after = time.time()
            value = None
            if status == "OK":
                value = _parse_counter_value(raw, args.counter, args.mo)
                if value is None:
                    status = "PARSE_ERROR"
            sample = {
                "schema": "pm-sample/v1",
                "carrier_id": args.carrier_id,
                "counter_name": args.counter,
                "unit": args.unit,
                "mo": args.mo,
                "node": args.node_ip,
                "value": value,
                "ts_before_epoch": round(t_before, 6),
                "ts_after_epoch": round(t_after, 6),
                "ts_before_iso": _iso(t_before),
                "ts_after_iso": _iso(t_after),
                "status": status,
                "pget_command": f"pget {args.mo} {args.counter}",
                "raw_output": raw,
                "sample_index": idx,
            }
            if args.cell:
                sample["cell"] = args.cell
            fh.write(json.dumps(sample) + "\n")
            fh.flush()
            written += 1
            idx += 1
            if time.time() >= deadline:
                break
            # Sleep the remainder of the interval, honoring actual pget duration.
            elapsed = time.time() - t_before
            remaining = args.interval - elapsed
            if remaining > 0:
                time.sleep(min(remaining, max(0.0, deadline - time.time())))
    print(f"wrote {written} sample(s) for carrier '{args.carrier_id}' to {out_path}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Periodic per-carrier PM-counter collector (feature-independent).")
    ap.add_argument("--node-ip", required=True)
    ap.add_argument("--mo", required=True, help="MO/cell DN to read the counter from.")
    ap.add_argument("--counter", required=True, help="PM counter name (runtime-selected).")
    ap.add_argument("--carrier-id", required=True, help="Runtime carrier identity (one file per carrier).")
    ap.add_argument("--out", required=True, help="Per-carrier JSONL output path.")
    ap.add_argument("--unit", default="bytes", help="Counter unit per its MOM definition (default bytes).")
    ap.add_argument("--cell", default=None, help="Optional cell identity to record alongside the MO.")
    ap.add_argument("--interval", type=float, default=float(os.environ.get("PM_SAMPLE_INTERVAL", "5")),
                    help="Sampling interval seconds (configurable; default from PM_SAMPLE_INTERVAL or 5).")
    ap.add_argument("--duration", type=float, default=float(os.environ.get("PM_SAMPLE_DURATION", "240")),
                    help="Total collection duration seconds (default from PM_SAMPLE_DURATION or 240).")
    ap.add_argument("--max-samples", type=int, default=0, help="Optional hard cap on number of samples (0 = no cap).")
    ap.add_argument("--read-timeout", type=int, default=120, help="Per-pget subprocess timeout seconds.")
    ap.add_argument("--run-mos", default="scaffold/run_mos.py", help="Path to the moshell run helper.")
    args = ap.parse_args()
    if args.interval <= 0:
        print("--interval must be > 0", file=sys.stderr)
        return 2
    try:
        return collect(args)
    except OSError as exc:
        print(f"collector IO error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
