#!/usr/bin/env python3
"""
trace_stop_watchdog.py — profile-driven HARD-MAXIMUM trace-stop watchdog.

Purpose
-------
Enforce, independently of any later LLM/Coder decision, a profile-defined HARD
MAXIMUM on moshell trace collection measured from ACTUAL DL traffic start (T0):
the moshell trace is stopped no later than T0 + max_trace_seconds_after_traffic,
to the extent the existing stop tool supports. PM-counter sampling and the DL
traffic are NEVER touched — only the trace screen session is stopped (via the
existing skills/stop_log.py).

This exists because trace-stop timing was previously prose-only and Coder-driven,
so the trace could run far past the intended window and produce multi-GB files.
The watchdog is armed automatically by the traffic-launch step (run_on_rdt.py),
so once traffic starts the deadline is owned by this background process, not the
LLM.

Feature-independent
-------------------
No feature/MO/cell/counter names. The maximum comes ONLY from the selected
logging profile (via evidence_profiles.get_profile) — never hardcoded here. A
profile WITHOUT max_trace_seconds_after_traffic is never passed a deadline, so
this tool is a no-op for those profiles (callers simply don't arm it).

T0 anchoring (most reliable available actual-traffic-start signal)
------------------------------------------------------------------
1. PREFERRED — iperf process elapsed time on the UE: `ps -A -o pid,etimes,comm`
   for the iperf3 process. etimes = whole seconds since the process started, so
   T0_epoch ~= now - etimes at the moment of the read. An OBSERVED process-start
   anchor, not an estimate.
2. FALLBACK — PM-counter first advance: poll a per-carrier PM sample JSONL (the
   same files pm_sample_collect.py already writes) for the first sample whose
   counter value increases. Detection lag is handled CONSERVATIVELY: the real
   traffic start is EARLIER than the first observed increase, so T0 is taken as
   (first-advance ts_before_epoch) MINUS one sampling interval. The first observed
   increase is NEVER treated as the exact traffic-start time.
3. If neither signal is available within --detect-timeout, the watchdog records
   outcome=NO_TRAFFIC_START_SIGNAL and does NOT stop the trace (it cannot anchor
   a deadline it cannot measure); it reports this explicitly rather than guessing.

Stopping margin (conservative, justified, NOT a guaranteed bound)
-----------------------------------------------------------------
stop_log.py is NOT instantaneous: it sends `mon-` into the screen session, then
sleeps a FIXED 5s, then quits the screen. We do NOT assume that 5s sleep equals 5s
of continued trace writing (the trace usually stops writing as soon as `mon-` is
processed, before the sleep elapses), and we do NOT treat any measured latency as
a guaranteed upper bound. To bias toward stopping NO LATER than the deadline, the
watchdog issues the stop REQUEST EARLY by a conservative lead = --stop-lead-seconds
(default 8s, >= stop_log.py's own 5s internal sleep plus a buffer):
      stop_request_at = T0 + max - stop_lead_seconds   (never before now)
It then records the stop-request time, the OBSERVED trace-stop time (server trace
file mtime stops advancing), and the CONFIRMED session-termination time (screen
session gone). If any exceeds T0 + max, it records deadline_violation=true. The
lead biases toward meeting the maximum but does NOT by itself PROVE the trace
stopped within it — the recorded observed/confirmed timestamps are the evidence,
and a violation is reported, never hidden. This enforces the maximum "to the
extent the existing tools support"; it does not claim a strict guarantee.

Scope / non-goals
-----------------
* Stops ONLY the trace, by calling the EXISTING skills/stop_log.py once. It never
  signals/kills pm_sample_collect.py or iperf3.
* Does not change start_log.py, the FSM, logging masks, or mission artifacts.
* Writes a structured result to results/trace-stop-watchdog.json.

Exit: 0 = stop confirmed/observed (OK or WARN_DEADLINE_EXCEEDED, both recorded);
nonzero = STOP_FAILED / STOP_UNCONFIRMED / NO_TRAFFIC_START_SIGNAL / usage
(explicit failure, never silent).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _now() -> float:
    return time.time()


def _read_json_lines(path: Path):
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue
    except OSError:
        return


# ---------------------------------------------------------------------------
# T0 detection
# ---------------------------------------------------------------------------
def _detect_t0_from_iperf(adb_read: Path, rdt, device_id: str) -> tuple[float | None, str]:
    """(t0_epoch, detail) from the iperf3 process elapsed time, or (None, detail)."""
    host, user, pw = rdt
    if not (host and user and pw and device_id):
        return None, "iperf: RDT/device credentials not provided"
    cmd = "ps -A -o pid,etimes,comm"
    try:
        r = subprocess.run(
            ["python3", str(adb_read), host, user, pw, device_id, cmd],
            capture_output=True, text=True, timeout=60,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return None, f"iperf: adb_read failed ({exc})"
    if r.returncode != 0:
        return None, f"iperf: adb_read nonzero exit ({r.returncode})"
    now = _now()
    for line in (r.stdout or "").splitlines():
        if "iperf" not in line.lower():
            continue
        nums = re.findall(r"\b\d+\b", line)
        etimes = None
        if len(nums) >= 2:
            try:
                etimes = int(nums[1])
            except ValueError:
                etimes = None
        if etimes is None and nums:
            try:
                etimes = int(nums[0])
            except ValueError:
                etimes = None
        if etimes is not None and etimes >= 0:
            t0 = now - float(etimes)
            return t0, f"iperf: process etimes={etimes}s -> T0={t0:.0f} (observed process-start anchor)"
    return None, "iperf: no iperf process line with an elapsed-time column found"


def _detect_t0_from_pm(carrier_files, pm_interval: float,
                       launch_epoch: float | None = None) -> tuple[float | None, str]:
    """(t0_epoch, detail) from the first PM-counter ADVANCE. Conservative: T0 =
    (ts_before of first increasing sample) - pm_interval. First increase is NOT
    treated as exact traffic start.

    FRESHNESS FLOOR (current-run only): the PM sample files are reused across
    attempts/iterations and the collector appends, so a file may still carry a
    PRIOR run's advancing samples. Selecting the first advance unconditionally can
    anchor T0 to stale pre-launch activity (observed: a T0 ~33 min before launch,
    collapsing the deadline into the past and truncating the trace). When a
    current-run `launch_epoch` is known, an advance whose ts_before precedes
    (launch_epoch - pm_interval) is STALE and skipped; detection continues to the
    next in-window advance. One pm_interval of slack admits the sample that
    straddles launch. launch_epoch=None preserves the prior (unfiltered) behaviour
    for callers that cannot provide it."""
    best = None
    detail_bits = []
    # Earliest ts_before that can belong to the current run (one interval of slack
    # for a sample window that straddles launch). None => no floor (legacy).
    fresh_floor = (float(launch_epoch) - float(pm_interval)) if launch_epoch is not None else None
    stale_skipped = 0
    for cf in carrier_files:
        p = Path(cf)
        prev_val = None
        for s in _read_json_lines(p):
            val = s.get("value")
            ts_before = s.get("ts_before_epoch")
            if s.get("status") != "OK" or not isinstance(val, (int, float)) \
                    or not isinstance(ts_before, (int, float)):
                if isinstance(val, (int, float)):
                    prev_val = val
                continue
            if prev_val is not None and val > prev_val:
                # Reject an advance observed BEFORE the current traffic launch: it
                # belongs to a prior run's leftover samples, not this run.
                if fresh_floor is not None and float(ts_before) < fresh_floor:
                    stale_skipped += 1
                    prev_val = val
                    continue
                conservative_t0 = float(ts_before) - float(pm_interval)
                detail_bits.append(
                    f"{p.name}: first advance ts_before={ts_before:.0f} -> "
                    f"conservative T0={conservative_t0:.0f} (minus one {pm_interval:.0f}s interval)")
                if best is None or conservative_t0 < best:
                    best = conservative_t0
                break
            prev_val = val
    if best is not None:
        suffix = f" [skipped {stale_skipped} stale pre-launch advance(s)]" if stale_skipped else ""
        return best, "; ".join(detail_bits) + suffix
    if stale_skipped:
        return None, (f"pm: {stale_skipped} counter advance(s) found but all preceded the "
                      f"current launch (floor={fresh_floor:.0f}); none belong to this run")
    return None, "pm: no counter advance observed in the provided sample file(s)"


# ---------------------------------------------------------------------------
# Trace state observation on the moshell server (read-only)
# ---------------------------------------------------------------------------
MOS_HOST = os.environ.get("MOSHELL_HOST", "10.107.11.3")
MOS_USER = os.environ.get("MOSHELL_USER", "ejaowng")
MOS_PASS = os.environ.get("MOSHELL_PASSWORD", "Ericsson123@")


def _ssh(cmd: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["sshpass", "-p", MOS_PASS, "ssh", "-o", "StrictHostKeyChecking=no",
         "-o", "ConnectTimeout=20", f"{MOS_USER}@{MOS_HOST}", cmd],
        capture_output=True, text=True, timeout=timeout,
    )


def _screen_present(node_ip: str, ssh_fn) -> bool | None:
    """Return True (session present / RUNNING), False (confirmed gone / STOPPED),
    or None (UNKNOWN: the check could not run or SSH failed). An SSH failure or a
    nonzero return code is NEVER interpreted as 'gone' — empty stdout from a FAILED
    command must not look like a terminated session."""
    name = f"moslog_{node_ip.replace(':', '_')}"
    try:
        # NOTE: `grep` exits 1 when there is no match, so we cannot use grep's exit
        # code as the transport health signal. Echo an explicit sentinel so an SSH
        # transport failure (no sentinel) is distinguishable from 'session absent'
        # (sentinel present, no match line).
        r = ssh_fn(f"screen -ls 2>/dev/null; echo __WD_SSH_OK__", 30)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if getattr(r, "returncode", 1) != 0:
        return None  # SSH transport failure -> UNKNOWN, never 'gone'
    out = r.stdout or ""
    if "__WD_SSH_OK__" not in out:
        return None  # command did not complete cleanly -> UNKNOWN
    # Sentinel present => the remote command ran; now the presence of the screen
    # name is an authoritative RUNNING/STOPPED signal.
    return name in out


def _trace_mtime(node_ip: str, ssh_fn, trace_glob: str) -> tuple[float | None, str]:
    """Return (mtime_epoch_or_None, status) for the newest trace file matching
    trace_glob. status is 'OK' (mtime read), 'NO_FILE' (command ran, no match),
    or 'UNKNOWN' (SSH/command failure). An SSH failure never yields a mtime."""
    # Quote the glob for the remote shell; keep it a glob (no quotes around the *).
    try:
        r = ssh_fn(f"ls -1t ~/{trace_glob} 2>/dev/null; echo __WD_SSH_OK__", 30)
    except (subprocess.TimeoutExpired, OSError):
        return None, "UNKNOWN"
    if getattr(r, "returncode", 1) != 0 or "__WD_SSH_OK__" not in (r.stdout or ""):
        return None, "UNKNOWN"
    lines = [l for l in (r.stdout or "").splitlines() if l and "__WD_SSH_OK__" not in l]
    if not lines:
        return None, "NO_FILE"
    try:
        r2 = ssh_fn(f"stat -c %Y '{lines[0]}' 2>/dev/null; echo __WD_SSH_OK__", 30)
    except (subprocess.TimeoutExpired, OSError):
        return None, "UNKNOWN"
    if getattr(r2, "returncode", 1) != 0 or "__WD_SSH_OK__" not in (r2.stdout or ""):
        return None, "UNKNOWN"
    vals = [l for l in (r2.stdout or "").splitlines() if l and "__WD_SSH_OK__" not in l]
    try:
        return (float(vals[0]), "OK") if vals else (None, "NO_FILE")
    except ValueError:
        return None, "UNKNOWN"


def run(args: argparse.Namespace, ssh_fn=None) -> int:
    ssh_fn = ssh_fn or _ssh
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    result = {
        "schema": "trace-stop-watchdog/v1",
        "node_ip": args.node_ip,
        "trace_glob": args.trace_glob,
        "profile_max_seconds": args.profile_max,
        "stop_lead_seconds": args.stop_lead_seconds,
        "launch_epoch": args.launch_epoch,
        "t0_source": None,
        "t0_epoch": None,
        "t0_verified": None,
        "t0_detail": None,
        "deadline_epoch": None,
        "stop_request_epoch": None,
        "observed_trace_stop_epoch": None,
        "confirmed_termination_epoch": None,
        "trace_state_at_finish": None,
        "trace_span_after_t0_s": None,
        "deadline_violation": False,
        "outcome": None,
        "notes": "",
    }

    def _finish(code: int):
        out_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(f"trace-stop-watchdog: outcome={result['outcome']} (see {out_path})")
        return code

    # --- 1) Anchor T0 ------------------------------------------------------
    t0 = None
    verified = False
    if args.t0_epoch is not None:
        t0 = float(args.t0_epoch)
        verified = True
        result["t0_source"] = "explicit"
        result["t0_detail"] = "T0 provided explicitly (test/override)."
    else:
        adb_read = Path(args.adb_read)
        deadline_detect = _now() + args.detect_timeout
        while _now() < deadline_detect and t0 is None:
            t0, detail = _detect_t0_from_iperf(
                adb_read, (args.rdt_host, args.rdt_user, args.rdt_password), args.device_id)
            if t0 is not None:
                verified = True
                result["t0_source"] = "iperf_etimes"
                result["t0_detail"] = detail
                break
            if args.carrier_file:
                t0, detail = _detect_t0_from_pm(args.carrier_file, args.pm_interval,
                                                launch_epoch=args.launch_epoch)
                if t0 is not None:
                    verified = True
                    result["t0_source"] = "pm_counter_advance_conservative"
                    result["t0_detail"] = detail
                    break
            time.sleep(min(args.pm_interval, max(0.0, deadline_detect - _now())))

    # --- 1b) BOUNDED FALLBACK when actual T0 could not be verified ---------
    # The watchdog's PURPOSE is to bound trace collection; leaving the trace
    # running on a missing T0 signal would defeat it. So if no actual-traffic
    # signal was found but a traffic-LAUNCH timestamp is available, fall back to
    # it. The launch timestamp is EARLIER than real traffic start (Script B spends
    # ~tens of seconds opening Termux + typing before iperf runs), so anchoring
    # the deadline at launch stops the trace CONSERVATIVELY EARLY (never later
    # than T0+max measured from the true start). This is the documented safe
    # bound: fallback_T0 = launch_epoch, which guarantees stop_at <= true_T0+max.
    # t0_verified=false flags that the true T0 was NOT confirmed.
    if t0 is None and args.launch_epoch is not None:
        t0 = float(args.launch_epoch)
        verified = False
        result["t0_source"] = "launch_timestamp_fallback"
        result["t0_detail"] = (
            "Actual traffic-start signal NOT found within detect-timeout; "
            "falling back to the traffic-LAUNCH timestamp as a conservative lower "
            "bound (launch precedes true traffic start, so the deadline fires no "
            "later than true_T0 + max). t0_verified=false: real T0 unverified.")

    if t0 is None:
        # No actual signal AND no launch timestamp to fall back to. We cannot
        # anchor any deadline; report explicitly (do NOT silently run forever).
        result["t0_verified"] = False
        result["outcome"] = "NO_TRAFFIC_START_SIGNAL"
        result["notes"] = ("Could not anchor an actual traffic-start signal within "
                           f"detect-timeout={args.detect_timeout}s (no iperf process "
                           "elapsed time, no PM-counter advance) AND no --launch-epoch "
                           "fallback was provided. Trace NOT stopped by the watchdog; "
                           "reporting explicitly rather than guessing T0. (Supply "
                           "--launch-epoch so a bounded fallback can still stop the trace.)")
        return _finish(3)

    result["t0_verified"] = bool(verified)

    result["t0_epoch"] = round(t0, 3)
    deadline = t0 + float(args.profile_max)
    result["deadline_epoch"] = round(deadline, 3)

    # --- 2) Wait until stop-request time (deadline minus conservative lead) --
    stop_request_at = deadline - float(args.stop_lead_seconds)
    now = _now()
    if stop_request_at > now:
        time.sleep(stop_request_at - now)

    # --- 3) Issue the stop via the EXISTING stop_log.py (trace only) --------
    result["stop_request_epoch"] = round(_now(), 3)
    stop_log = Path(args.stop_log)
    stop_rc = None
    try:
        r = subprocess.run(["python3", str(stop_log), args.node_ip],
                           capture_output=True, text=True, timeout=180, env=dict(os.environ))
        stop_rc = r.returncode
        result["notes"] += f"stop_log.py exit={stop_rc}; "
    except (subprocess.TimeoutExpired, OSError) as exc:
        result["outcome"] = "STOP_FAILED"
        result["notes"] += f"stop_log.py invocation failed: {exc}; "
        return _finish(4)

    # --- 4) Confirm termination + observe actual trace-stop -----------------
    # SSH-return-code-aware: _screen_present returns True (RUNNING), False
    # (STOPPED), or None (UNKNOWN — SSH/command failure). An SSH failure or empty
    # output from a FAILED command is NEVER read as 'terminated'.
    confirm_deadline = _now() + float(args.confirm_timeout)
    last_mtime, _mt_status = _trace_mtime(args.node_ip, ssh_fn, args.trace_glob)
    trace_state = "UNKNOWN"
    while _now() < confirm_deadline:
        time.sleep(2)
        present = _screen_present(args.node_ip, ssh_fn)   # True/False/None
        mt, mt_status = _trace_mtime(args.node_ip, ssh_fn, args.trace_glob)
        # Observed trace-stop = file mtime quiescent (requires a reliable mtime).
        if mt_status == "OK" and last_mtime is not None and mt == last_mtime:
            if result["observed_trace_stop_epoch"] is None:
                result["observed_trace_stop_epoch"] = round(float(mt), 3)
        elif mt_status == "OK":
            result["observed_trace_stop_epoch"] = None  # still advancing
        # (mt_status NO_FILE/UNKNOWN: do not update observed-stop from it.)
        if mt_status == "OK":
            last_mtime = mt
        if present is False:        # authoritatively STOPPED
            trace_state = "STOPPED"
            result["confirmed_termination_epoch"] = round(_now(), 3)
            break
        elif present is True:       # authoritatively RUNNING (keep waiting)
            trace_state = "RUNNING"
        else:                       # None -> UNKNOWN (SSH/command failure)
            trace_state = "UNKNOWN"
    result["trace_state_at_finish"] = trace_state

    # --- 5) Verdict / deadline-violation accounting -------------------------
    effective_stop = (result["observed_trace_stop_epoch"]
                      or result["confirmed_termination_epoch"])
    if effective_stop is not None:
        result["trace_span_after_t0_s"] = round(effective_stop - t0, 3)
        result["deadline_violation"] = bool(effective_stop > deadline)

    if stop_rc not in (0, None) and result["confirmed_termination_epoch"] is None:
        result["outcome"] = "STOP_FAILED"
        result["notes"] += ("stop_log.py returned nonzero and session termination was "
                            f"not confirmed (trace_state={trace_state}); uncontrolled "
                            "collection may continue.")
        return _finish(4)

    # SSH/observation UNKNOWN with no positive STOPPED confirmation must NOT be
    # reported as success.
    if trace_state == "UNKNOWN" and result["confirmed_termination_epoch"] is None \
            and result["observed_trace_stop_epoch"] is None:
        result["outcome"] = "STOP_UNCONFIRMED"
        result["notes"] += ("stop_log.py was invoked but trace state could not be "
                            "observed (SSH/command failure => UNKNOWN); not reported as "
                            "terminated. Investigate the session manually.")
        return _finish(4)

    if result["confirmed_termination_epoch"] is None and result["observed_trace_stop_epoch"] is None:
        result["outcome"] = "STOP_UNCONFIRMED"
        result["notes"] += ("stop_log.py was invoked but neither session termination nor "
                            "trace-file quiescence could be confirmed within "
                            f"confirm-timeout={args.confirm_timeout}s; reporting explicitly.")
        return _finish(4)

    if result["deadline_violation"]:
        result["outcome"] = "WARN_DEADLINE_EXCEEDED"
        result["notes"] += ("trace stop confirmed but LATER than T0+max; the maximum was "
                            "not met by the stop mechanism (reported, not hidden).")
        return _finish(0)

    result["outcome"] = "OK"
    result["notes"] += "trace stopped within the profile maximum (observed/confirmed)."
    return _finish(0)


def main() -> int:
    ap = argparse.ArgumentParser(description="Profile-driven hard-maximum trace-stop watchdog.")
    ap.add_argument("--node-ip", required=True)
    ap.add_argument("--profile-max", type=float, required=True,
                    help="Hard maximum seconds after traffic start (from the selected profile).")
    ap.add_argument("--trace-glob", required=True,
                    help="Shell glob for the trace file on the moshell server (derived from "
                         "the mission log mask's redirect target; e.g. 'LOG_TRACE_01_*.log'). "
                         "NOT a hardcoded feature-specific name.")
    ap.add_argument("--launch-epoch", type=float, default=None,
                    help="Traffic-LAUNCH epoch (conservative bounded fallback T0 when the "
                         "actual traffic-start signal cannot be detected). Launch precedes "
                         "true traffic start, so the deadline fires no later than true_T0+max.")
    ap.add_argument("--carrier-file", action="append", default=[],
                    help="Per-carrier PM sample JSONL (fallback T0 source); repeatable.")
    ap.add_argument("--pm-interval", type=float,
                    default=float(os.environ.get("PM_SAMPLE_INTERVAL", "5")),
                    help="PM sampling interval (for conservative T0 lag subtraction).")
    ap.add_argument("--stop-lead-seconds", type=float, default=8.0,
                    help="Conservative lead: issue the stop request this many seconds "
                         "before T0+max (>= stop_log.py internal 5s sleep + buffer).")
    ap.add_argument("--detect-timeout", type=float, default=120.0,
                    help="Max seconds to wait for a traffic-start signal before giving up.")
    ap.add_argument("--confirm-timeout", type=float, default=60.0,
                    help="Max seconds to confirm session termination / file quiescence.")
    ap.add_argument("--rdt-host", default=os.environ.get("RDT_HOST"))
    ap.add_argument("--rdt-user", default=os.environ.get("RDT_USER"))
    ap.add_argument("--rdt-password", default=os.environ.get("RDT_PASSWORD"))
    ap.add_argument("--device-id", default=os.environ.get("DEVICE_ID"))
    ap.add_argument("--t0-epoch", type=float, default=None,
                    help="Explicit T0 epoch override (testing / known anchor).")
    ap.add_argument("--out", default="results/trace-stop-watchdog.json")
    ap.add_argument("--mission-dir", default=os.environ.get("MISSION_DIR"))
    ap.add_argument("--stop-log", default=str(HERE / "stop_log.py"))
    ap.add_argument("--adb-read", default=str(HERE / "adb_read.py"))
    args = ap.parse_args()
    if args.profile_max <= 0:
        print("--profile-max must be > 0", file=sys.stderr)
        return 2
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
