#!/usr/bin/env python3
"""Offline tests for skills/trace_stop_watchdog.py (no live node / RDT).

Stubs: stop_log (a fake script), adb_read (fake iperf ps output), and the
SSH confirmation function (screen presence + file mtime). Covers:
  1. successful stop within deadline (iperf T0, confirmed termination)
  2. delayed/explicit T0 + PM-fallback T0 (conservative lag subtraction)
  3. stop failure (stop tool nonzero AND never-confirmed) -> STOP_FAILED
  4. missing traffic-start signal -> NO_TRAFFIC_START_SIGNAL
  5. independence: a dummy 'sampler'/'iperf' process is never signaled
  6. deadline violation reported (confirmed stop later than T0+max)
All use tiny profile-max / lead / timeouts so the suite runs in seconds.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WD = HERE.parent.parent / "skills" / "trace_stop_watchdog.py"

import importlib.util
spec = importlib.util.spec_from_file_location("tsw", WD)
tsw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tsw)

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def make_stub_stop_log(tmp, exit_code=0):
    p = Path(tmp) / "stub_stop_log.py"
    p.write_text(
        "import sys\n"
        f"sys.exit({exit_code})\n", encoding="utf-8")
    return str(p)


def make_stub_adb_read(tmp, iperf_etimes=None):
    """Fake adb_read: prints a ps line with iperf + etimes when provided, exit 0;
    else exit 1 (no iperf)."""
    p = Path(tmp) / "stub_adb_read.py"
    if iperf_etimes is None:
        body = "import sys\nsys.exit(1)\n"
    else:
        body = ("import sys\n"
                f"print('  1234 {iperf_etimes} iperf3')\n"
                "sys.exit(0)\n")
    p.write_text(body, encoding="utf-8")
    return str(p)


class Args:
    def __init__(self, **kw):
        # defaults
        self.node_ip = "2001:db8::1"
        self.trace_glob = "LOG_TRACE_01_*.log"
        self.profile_max = 6.0
        self.carrier_file = []
        self.pm_interval = 5.0
        self.stop_lead_seconds = 3.0
        self.detect_timeout = 8.0
        self.confirm_timeout = 8.0
        self.rdt_host = "h"; self.rdt_user = "u"; self.rdt_password = "p"
        self.device_id = "DEV"
        self.t0_epoch = None
        self.launch_epoch = None
        self.out = None
        self.mission_dir = None
        self.stop_log = None
        self.adb_read = None
        for k, v in kw.items():
            setattr(self, k, v)


def _mk_resp(stdout, returncode=0):
    class R:
        pass
    r = R(); r.stdout = stdout; r.stderr = ""; r.returncode = returncode
    return r


def ssh_stub_factory(terminate_after=1, never_terminate=False, frozen_mtime=1000.0,
                     ssh_fail=False):
    """ssh_fn stub. Honors the new sentinel (__WD_SSH_OK__) contract and return
    codes. ssh_fail=True simulates an SSH transport failure (returncode 255, no
    sentinel) so the watchdog must treat it as UNKNOWN, never 'gone'."""
    state = {"calls": 0}
    def ssh_fn(cmd, timeout=30):
        if ssh_fail:
            return _mk_resp("", returncode=255)  # transport failure, no sentinel
        if "screen -ls" in cmd:
            state["calls"] += 1
            present = never_terminate or state["calls"] < terminate_after
            body = ("12345.moslog_2001_db8__1\t(Detached)\n" if present else "")
            return _mk_resp(body + "__WD_SSH_OK__\n", 0)
        if "ls -1t" in cmd:
            return _mk_resp("/home/u/LOG_TRACE_01_x.log\n__WD_SSH_OK__\n", 0)
        if "stat -c %Y" in cmd:
            return _mk_resp(f"{frozen_mtime}\n__WD_SSH_OK__\n", 0)
        return _mk_resp("__WD_SSH_OK__\n", 0)
    return ssh_fn


def test_success(tmp):
    print("TEST 1: successful stop within deadline (iperf T0, confirmed)")
    out = Path(tmp) / "r1.json"
    a = Args(out=str(out),
             stop_log=make_stub_stop_log(tmp, 0),
             adb_read=make_stub_adb_read(tmp, iperf_etimes=2),
             profile_max=6.0, stop_lead_seconds=3.0)
    rc = tsw.run(a, ssh_fn=ssh_stub_factory(terminate_after=1))
    res = json.loads(out.read_text())
    check("outcome OK", res["outcome"] == "OK", res["outcome"])
    check("t0_source iperf", res["t0_source"] == "iperf_etimes", res["t0_source"])
    check("confirmed termination set", res["confirmed_termination_epoch"] is not None)
    check("no deadline violation", res["deadline_violation"] is False)
    check("exit 0", rc == 0, rc)


def test_pm_fallback(tmp):
    print("TEST 2: PM-counter fallback T0 with conservative lag subtraction")
    # build a PM sample file: first OK sample value 0, second value increases.
    cf = Path(tmp) / "pm.jsonl"
    base = time.time() - 2  # advance happened ~2s ago
    rows = [
        {"status": "OK", "value": 0, "ts_before_epoch": base - 5},
        {"status": "OK", "value": 1000, "ts_before_epoch": base},   # first advance
    ]
    cf.write_text("\n".join(json.dumps(r) for r in rows))
    out = Path(tmp) / "r2.json"
    a = Args(out=str(out),
             stop_log=make_stub_stop_log(tmp, 0),
             adb_read=make_stub_adb_read(tmp, iperf_etimes=None),  # force PM fallback
             carrier_file=[str(cf)], pm_interval=5.0,
             profile_max=10.0, stop_lead_seconds=3.0)
    rc = tsw.run(a, ssh_fn=ssh_stub_factory(terminate_after=1))
    res = json.loads(out.read_text())
    check("t0_source pm conservative", res["t0_source"] == "pm_counter_advance_conservative", res["t0_source"])
    # conservative T0 must be <= first-advance ts (subtracted one interval)
    check("conservative T0 <= first advance", res["t0_epoch"] <= base + 0.001, res["t0_epoch"])
    check("outcome OK", res["outcome"] == "OK", res["outcome"])
    check("exit 0", rc == 0, rc)


def test_stop_failed(tmp):
    print("TEST 3: stop failure (stop tool nonzero AND never confirmed) -> STOP_FAILED")
    out = Path(tmp) / "r3.json"
    a = Args(out=str(out),
             stop_log=make_stub_stop_log(tmp, 1),            # nonzero
             adb_read=make_stub_adb_read(tmp, iperf_etimes=1),
             t0_epoch=time.time(), profile_max=4.0, stop_lead_seconds=2.0,
             confirm_timeout=4.0)
    # ssh stub: screen ALWAYS present (never terminates); mtime keeps advancing.
    calls = {"n": 0}
    def ssh_live(cmd, timeout=30):
        if "screen -ls" in cmd:
            return _mk_resp("12345.moslog_2001_db8__1\t(Detached)\n__WD_SSH_OK__\n", 0)
        if "ls -1t" in cmd:
            return _mk_resp("/home/u/LOG_TRACE_01_x.log\n__WD_SSH_OK__\n", 0)
        if "stat -c %Y" in cmd:
            calls["n"] += 1
            return _mk_resp(f"{1000.0 + calls['n']}\n__WD_SSH_OK__\n", 0)  # advancing
        return _mk_resp("__WD_SSH_OK__\n", 0)
    rc = tsw.run(a, ssh_fn=ssh_live)
    res = json.loads(out.read_text())
    check("outcome STOP_FAILED", res["outcome"] == "STOP_FAILED", res["outcome"])
    check("trace_state RUNNING (not misreported gone)", res["trace_state_at_finish"] == "RUNNING", res["trace_state_at_finish"])
    check("nonzero exit", rc != 0, rc)


def test_no_signal(tmp):
    print("TEST 4: missing traffic-start signal -> NO_TRAFFIC_START_SIGNAL")
    out = Path(tmp) / "r4.json"
    a = Args(out=str(out),
             stop_log=make_stub_stop_log(tmp, 0),
             adb_read=make_stub_adb_read(tmp, iperf_etimes=None),  # no iperf
             carrier_file=[],                                      # no PM file
             detect_timeout=2.0, profile_max=6.0)
    rc = tsw.run(a, ssh_fn=ssh_stub_factory())
    res = json.loads(out.read_text())
    check("outcome NO_TRAFFIC_START_SIGNAL", res["outcome"] == "NO_TRAFFIC_START_SIGNAL", res["outcome"])
    check("trace NOT stopped (no stop_request)", res["stop_request_epoch"] is None)
    check("nonzero exit", rc != 0, rc)


def test_independence(tmp):
    print("TEST 5: independence — dummy sampler/iperf process is never signaled")
    # spawn a dummy long-lived child; run the watchdog; assert child still alive.
    child = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"])
    try:
        out = Path(tmp) / "r5.json"
        a = Args(out=str(out),
                 stop_log=make_stub_stop_log(tmp, 0),
                 adb_read=make_stub_adb_read(tmp, iperf_etimes=1),
                 t0_epoch=time.time(), profile_max=4.0, stop_lead_seconds=2.0)
        tsw.run(a, ssh_fn=ssh_stub_factory(terminate_after=1))
        time.sleep(0.3)
        check("dummy sampler/iperf still alive after watchdog stop",
              child.poll() is None)
    finally:
        child.terminate()
        try:
            child.wait(timeout=5)
        except Exception:
            child.kill()


def test_deadline_violation(tmp):
    print("TEST 6: deadline violation reported (confirmed stop later than T0+max)")
    out = Path(tmp) / "r6.json"
    # T0 well in the PAST so T0+max is already behind us; stop confirmed 'now' => later than deadline.
    a = Args(out=str(out),
             stop_log=make_stub_stop_log(tmp, 0),
             adb_read=make_stub_adb_read(tmp, iperf_etimes=1),
             t0_epoch=time.time() - 100.0, profile_max=5.0, stop_lead_seconds=2.0,
             confirm_timeout=4.0)
    # screen terminates immediately; mtime frozen at 'now' (quiescent, > deadline)
    now = time.time()
    def ssh_viol(cmd, timeout=30):
        if "screen -ls" in cmd:
            return _mk_resp("__WD_SSH_OK__\n", 0)   # gone (sentinel present, no name)
        if "ls -1t" in cmd:
            return _mk_resp("/home/u/LOG_TRACE_01_x.log\n__WD_SSH_OK__\n", 0)
        if "stat -c %Y" in cmd:
            return _mk_resp(f"{now}\n__WD_SSH_OK__\n", 0)
        return _mk_resp("__WD_SSH_OK__\n", 0)
    rc = tsw.run(a, ssh_fn=ssh_viol)
    res = json.loads(out.read_text())
    check("deadline_violation true", res["deadline_violation"] is True, res["deadline_violation"])
    check("outcome WARN_DEADLINE_EXCEEDED", res["outcome"] == "WARN_DEADLINE_EXCEEDED", res["outcome"])
    check("exit 0 (reported, not a crash)", rc == 0, rc)


def test_launch_fallback(tmp):
    print("TEST 7: missing T0 signal + bounded launch-epoch fallback stops the trace")
    out = Path(tmp) / "r7.json"
    a = Args(out=str(out),
             stop_log=make_stub_stop_log(tmp, 0),
             adb_read=make_stub_adb_read(tmp, iperf_etimes=None),  # no iperf
             carrier_file=[],                                      # no PM
             detect_timeout=2.0, profile_max=5.0, stop_lead_seconds=2.0,
             launch_epoch=time.time())                             # fallback available
    rc = tsw.run(a, ssh_fn=ssh_stub_factory(terminate_after=1))
    res = json.loads(out.read_text())
    check("t0_source launch fallback", res["t0_source"] == "launch_timestamp_fallback", res["t0_source"])
    check("t0_verified False", res["t0_verified"] is False, res["t0_verified"])
    check("trace WAS stopped (stop_request set)", res["stop_request_epoch"] is not None)
    check("outcome OK (bounded stop)", res["outcome"] == "OK", res["outcome"])
    check("exit 0", rc == 0, rc)


def test_ssh_failure_not_success(tmp):
    print("TEST 8: SSH failure must NOT be read as successful termination")
    out = Path(tmp) / "r8.json"
    a = Args(out=str(out),
             stop_log=make_stub_stop_log(tmp, 0),                 # stop tool 'ok'
             adb_read=make_stub_adb_read(tmp, iperf_etimes=1),
             t0_epoch=time.time(), profile_max=4.0, stop_lead_seconds=2.0,
             confirm_timeout=4.0)
    rc = tsw.run(a, ssh_fn=ssh_stub_factory(ssh_fail=True))        # all SSH fails
    res = json.loads(out.read_text())
    check("not reported terminated", res["confirmed_termination_epoch"] is None)
    check("trace_state UNKNOWN", res["trace_state_at_finish"] == "UNKNOWN", res["trace_state_at_finish"])
    check("outcome STOP_UNCONFIRMED (not OK)", res["outcome"] == "STOP_UNCONFIRMED", res["outcome"])
    check("nonzero exit", rc != 0, rc)


def test_dynamic_glob(tmp):
    print("TEST 9: dynamic trace-glob resolution from a log mask (no hardcoded name)")
    import importlib.util as ilu
    twp_path = HERE.parent.parent / "skills" / "trace_window_policy.py"
    spec = ilu.spec_from_file_location("twp", twp_path)
    twp = ilu.module_from_spec(spec); spec.loader.exec_module(twp)
    md = Path(tmp) / "mission"
    (md / "results").mkdir(parents=True)
    (md / "mission.env").write_text('NODE_TYPE="CRGNB"\n')
    (md / "CRGNB_Log.txt").write_text(
        "mon-\nl $moncommand > LOG_TRACE_01_$nodename_RAC_TEST12_10.log &\n")
    glob = twp.resolve_trace_glob(md)
    check("glob derived from mask", glob == "LOG_TRACE_01_*.log", glob)
    # a different mask literal must yield a different glob (not hardcoded)
    (md / "CRGNB_Log.txt").write_text(
        "l $moncommand > LOG_TRACE_09_$nodename_$(date +%Y%m%d)_FOO.log &\n")
    glob2 = twp.resolve_trace_glob(md)
    # The exact collapse of adjacent runtime tokens is not important; what matters
    # is that the glob TRACKS THE ACTUAL MASK LITERALS (LOG_TRACE_09_.../_FOO.log)
    # and is NOT the hardcoded RAC_TEST12_10 name.
    check("glob tracks the actual mask (not RAC_TEST12_10)",
          glob2 is not None and glob2.startswith("LOG_TRACE_09_")
          and glob2.endswith("_FOO.log") and "RAC_TEST12_10" not in glob2,
          glob2)


def test_policy_profile_max(tmp):
    print("TEST 10: profile-max resolution (THROUGHPUT_SHORT=30, others None)")
    import importlib.util as ilu
    twp_path = HERE.parent.parent / "skills" / "trace_window_policy.py"
    spec = ilu.spec_from_file_location("twp", twp_path)
    twp = ilu.module_from_spec(spec); spec.loader.exec_module(twp)
    md = Path(tmp) / "m2"
    (md / "results").mkdir(parents=True)
    # plan with evidence_profile THROUGHPUT_SHORT
    (md / "results" / "test-plan.json").write_text(json.dumps({"evidence_profile": "THROUGHPUT_SHORT"}))
    (md / "mission.env").write_text('LOG_PROFILE="THROUGHPUT_SHORT"\n')
    check("THROUGHPUT_SHORT max=30", twp.resolve_max_trace_seconds(md) == 30.0,
          twp.resolve_max_trace_seconds(md))
    # plan with RCA_CALL_FLOW -> None (no watchdog)
    (md / "results" / "test-plan.json").write_text(json.dumps({"evidence_profile": "RCA_CALL_FLOW"}))
    check("RCA_CALL_FLOW max None", twp.resolve_max_trace_seconds(md) is None,
          twp.resolve_max_trace_seconds(md))


def test_pm_freshness_floor(tmp):
    """Freshness-floor regression for the stale-PM-T0 bug (the ~33-min-early T0).
    Direct unit tests of _detect_t0_from_pm covering: stale-only, mixed
    stale+fresh, fresh-only, missing-launch (legacy), the normal-run reuse case,
    and the RE_EXECUTE reuse case."""
    print("TEST 11: PM freshness floor (reject pre-launch stale advances)")
    pm_interval = 5.0
    launch = 1_000_000.0  # synthetic current-run launch epoch

    def _cf(name, rows):
        p = Path(tmp) / name
        p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        return str(p)

    # (a) STALE-ONLY: the single advance is ~33 min before launch -> rejected.
    stale = _cf("pm_stale.jsonl", [
        {"status": "OK", "value": 10, "ts_before_epoch": launch - 2000},
        {"status": "OK", "value": 999, "ts_before_epoch": launch - 1980},  # stale advance
    ])
    t0, detail = tsw._detect_t0_from_pm([stale], pm_interval, launch_epoch=launch)
    check("(a) stale-only advance rejected -> no T0", t0 is None, f"{t0} :: {detail}")
    check("(a) detail flags stale skip", "stale" in detail.lower() or "preceded" in detail.lower(), detail)

    # (b) MIXED: an early stale advance THEN a genuine in-window advance -> picks fresh.
    mixed = _cf("pm_mixed.jsonl", [
        {"status": "OK", "value": 10, "ts_before_epoch": launch - 2000},
        {"status": "OK", "value": 500, "ts_before_epoch": launch - 1980},   # stale advance (skip)
        {"status": "OK", "value": 500, "ts_before_epoch": launch + 12},     # steady (no advance)
        {"status": "OK", "value": 9000, "ts_before_epoch": launch + 24},    # FRESH advance
    ])
    t0, detail = tsw._detect_t0_from_pm([mixed], pm_interval, launch_epoch=launch)
    check("(b) mixed -> fresh advance selected",
          t0 is not None and abs(t0 - ((launch + 24) - pm_interval)) < 0.001, f"{t0} :: {detail}")
    check("(b) fresh T0 is at/after launch-interval (not 33 min early)",
          t0 is not None and t0 >= launch - pm_interval, t0)

    # (c) FRESH-ONLY: first advance already in-window -> unchanged conservative T0.
    fresh = _cf("pm_fresh.jsonl", [
        {"status": "OK", "value": 0, "ts_before_epoch": launch + 10},
        {"status": "OK", "value": 4242, "ts_before_epoch": launch + 22},  # fresh advance
    ])
    t0, detail = tsw._detect_t0_from_pm([fresh], pm_interval, launch_epoch=launch)
    check("(c) fresh-only -> T0 = ts_before - interval",
          t0 is not None and abs(t0 - ((launch + 22) - pm_interval)) < 0.001, f"{t0} :: {detail}")

    # (d) MISSING launch (legacy caller) -> no floor, prior behaviour preserved.
    t0, detail = tsw._detect_t0_from_pm([stale], pm_interval, launch_epoch=None)
    check("(d) no launch floor -> legacy behaviour (stale advance accepted)",
          t0 is not None and abs(t0 - ((launch - 1980) - pm_interval)) < 0.001, f"{t0} :: {detail}")

    # (e) NORMAL execution reuse: file carries one prior-run advance BEFORE launch
    #     plus this run's fresh advance -> fresh chosen (reproduces the live bug
    #     scenario but now corrected).
    normal = _cf("pm_normal.jsonl", [
        {"status": "OK", "value": 100, "ts_before_epoch": launch - 1960},
        {"status": "OK", "value": 200, "ts_before_epoch": launch - 1948},  # prior-run advance
        {"status": "OK", "value": 200, "ts_before_epoch": launch + 13},
        {"status": "OK", "value": 7777, "ts_before_epoch": launch + 25},   # this run
    ])
    t0, _ = tsw._detect_t0_from_pm([normal], pm_interval, launch_epoch=launch)
    check("(e) normal reuse -> fresh T0 (not the ~33min-early prior advance)",
          t0 is not None and t0 >= launch - pm_interval, t0)

    # (f) RE_EXECUTE reuse: two full prior attempts of advancing samples precede
    #     the current launch; current attempt's advance comes last -> fresh chosen.
    reexec = _cf("pm_reexec.jsonl", [
        {"status": "OK", "value": 5, "ts_before_epoch": launch - 4000},
        {"status": "OK", "value": 50, "ts_before_epoch": launch - 3988},    # attempt-1 advance
        {"status": "OK", "value": 60, "ts_before_epoch": launch - 2000},
        {"status": "OK", "value": 600, "ts_before_epoch": launch - 1988},   # attempt-2 advance
        {"status": "OK", "value": 600, "ts_before_epoch": launch + 11},
        {"status": "OK", "value": 88888, "ts_before_epoch": launch + 23},   # attempt-3 (current)
    ])
    t0, detail = tsw._detect_t0_from_pm([reexec], pm_interval, launch_epoch=launch)
    check("(f) RE_EXECUTE reuse -> current-attempt fresh T0",
          t0 is not None and abs(t0 - ((launch + 23) - pm_interval)) < 0.001, f"{t0} :: {detail}")


def test_run_rejects_stale_pm(tmp):
    """End-to-end run(): a reused PM file with ONLY a stale pre-launch advance must
    NOT anchor T0 to the stale time. With a launch_epoch provided, the watchdog
    falls back to the launch timestamp (bounded) instead of the ~33-min-early T0."""
    print("TEST 12: run() rejects stale PM T0 and uses bounded launch fallback")
    launch = time.time()
    cf = Path(tmp) / "pm_run_stale.jsonl"
    cf.write_text("\n".join(json.dumps(r) for r in [
        {"status": "OK", "value": 10, "ts_before_epoch": launch - 2000},
        {"status": "OK", "value": 999, "ts_before_epoch": launch - 1980},  # stale advance
    ]) + "\n", encoding="utf-8")
    out = Path(tmp) / "r12.json"
    a = Args(out=str(out),
             stop_log=make_stub_stop_log(tmp, 0),
             adb_read=make_stub_adb_read(tmp, iperf_etimes=None),  # force PM path
             carrier_file=[str(cf)], pm_interval=5.0,
             detect_timeout=2.0, profile_max=5.0, stop_lead_seconds=2.0,
             launch_epoch=launch)
    rc = tsw.run(a, ssh_fn=ssh_stub_factory(terminate_after=1))
    res = json.loads(out.read_text())
    check("did NOT anchor to the stale pm advance",
          res["t0_source"] != "pm_counter_advance_conservative", res["t0_source"])
    check("fell back to launch timestamp", res["t0_source"] == "launch_timestamp_fallback", res["t0_source"])
    check("T0 not ~33min before launch",
          res["t0_epoch"] >= launch - 5.001, f"t0={res['t0_epoch']} launch={launch}")
    check("exit 0 (bounded stop)", rc == 0, rc)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        test_success(tmp)
        test_pm_fallback(tmp)
        test_stop_failed(tmp)
        test_no_signal(tmp)
        test_independence(tmp)
        test_deadline_violation(tmp)
        test_launch_fallback(tmp)
        test_ssh_failure_not_success(tmp)
        test_dynamic_glob(tmp)
        test_policy_profile_max(tmp)
        test_pm_freshness_floor(tmp)
        test_run_rejects_stale_pm(tmp)
    print(f"\n==== {PASS} passed, {FAIL} failed ====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
