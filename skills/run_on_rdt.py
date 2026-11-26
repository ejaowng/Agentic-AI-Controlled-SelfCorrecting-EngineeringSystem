#!/usr/bin/env python3
import argparse
import subprocess, sys, os

# Collection-phase guard: RDT deploys (airplane toggle / iPerf / Script A/B) are
# a data-COLLECTION action (Coder/CODING only).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _collection_guard import enforce_coding_phase
enforce_coding_phase("run_on_rdt.py")

HERE = os.path.dirname(os.path.abspath(__file__))

# Backward-compatible CLI: the original, universally-used form is exactly four
# positional args (host username password ps1_file) — that path is unchanged
# (same scp + scheduled-task launch + same prints). The OPTIONAL
# --arm-trace-watchdog flag makes the launcher AUTOMATICALLY arm the trace-stop
# watchdog WHENEVER the active mission's selected logging profile defines a hard
# trace maximum (resolved from mission/profile context, NOT from a number the
# Coder must remember). When the profile defines NO maximum, arming is a no-op, so
# every other profile/feature keeps legacy behavior. Absent => byte-for-byte the
# legacy launcher.
ap = argparse.ArgumentParser(add_help=True)
ap.add_argument("host")
ap.add_argument("username")
ap.add_argument("password")
ap.add_argument("ps1_file")
ap.add_argument("--arm-trace-watchdog", action="store_true",
                help="After launch, AUTO-arm the trace-stop watchdog iff the selected "
                     "profile defines max_trace_seconds_after_traffic.")
ap.add_argument("--mission-dir", default=os.environ.get("MISSION_DIR"),
                help="Active mission dir (for profile-max + trace-glob resolution).")
ap.add_argument("--node-ip", default=os.environ.get("NODE_IP"),
                help="moshell node IP for the watchdog stop.")
ap.add_argument("--carrier-file", action="append", default=[],
                help="Per-carrier PM sample JSONL (watchdog fallback T0 source); repeatable.")
ap.add_argument("--device-id", default=os.environ.get("DEVICE_ID"),
                help="UE device id (watchdog iperf T0 detection).")
ap.add_argument("--watchdog-out", default="results/trace-stop-watchdog.json",
                help="Where the watchdog writes its structured result.")
ap.add_argument("--watchdog-log", default="results/trace-stop-watchdog.out",
                help="Background watchdog stdout/stderr log.")
args = ap.parse_args()

host, user, password, file = args.host, args.username, args.password, args.ps1_file
filename = os.path.basename(file)
remote_path = "c:/test/" + filename
ssh_opts = ["-o", "StrictHostKeyChecking=no"]

# Transfer file
r = subprocess.run(["sshpass", "-p", password, "scp"] + ssh_opts + [file, f"{user}@{host}:{remote_path}"],
                   capture_output=True, text=True)
if r.returncode != 0:
    print(r.stderr, file=sys.stderr); sys.exit(r.returncode)
print("File transferred successfully.")

# Create and run a scheduled task to launch visibly on desktop
task_name = "RunPS1Script"
remote_file_win = "c:\\test\\" + filename
cmds = (
    f'schtasks /Create /TN {task_name} '
    f'/TR "powershell.exe -ExecutionPolicy Bypass -File {remote_file_win}" '
    f'/SC ONCE /ST 00:00 /F /RL HIGHEST /IT && '
    f'schtasks /Run /TN {task_name}'
)
r = subprocess.run(["sshpass", "-p", password, "ssh"] + ssh_opts + [f"{user}@{host}", cmds],
                   capture_output=True, text=True)
print(r.stdout)
if r.returncode != 0:
    print(r.stderr, file=sys.stderr); sys.exit(r.returncode)
print("Script launched on remote desktop via scheduled task.")

# --- OPTIONAL: AUTO-arm the profile-driven trace-stop watchdog ---------------
# Automatic whenever the selected profile defines max_trace_seconds_after_traffic.
# Resolution uses existing mission/profile metadata (trace_window_policy). If the
# profile defines NO maximum, arming is skipped => legacy behavior for every other
# profile/feature. The launch timestamp (captured NOW, right after the traffic
# task was launched) is passed as a conservative bounded fallback T0.
if args.arm_trace_watchdog:
    import time as _time
    launch_epoch = _time.time()
    try:
        import trace_window_policy as twp
    except ImportError:
        sys.path.insert(0, HERE)
        import trace_window_policy as twp
    from pathlib import Path as _Path
    mission_dir = _Path(args.mission_dir).resolve() if args.mission_dir else None
    profile_max = twp.resolve_max_trace_seconds(mission_dir) if mission_dir else None
    trace_glob = twp.resolve_trace_glob(mission_dir) if mission_dir else None

    if not args.mission_dir or not args.node_ip:
        print("WARNING: --arm-trace-watchdog needs --mission-dir and --node-ip; "
              "watchdog NOT armed.", file=sys.stderr)
    elif profile_max is None:
        # Selected profile defines no hard maximum -> legacy behavior (no watchdog).
        print("Trace-stop watchdog NOT armed: selected profile defines no "
              "max_trace_seconds_after_traffic (legacy behavior).")
    elif not trace_glob:
        print("WARNING: --arm-trace-watchdog: could not derive the trace filename "
              "glob from the mission log mask; watchdog NOT armed.", file=sys.stderr)
    else:
        wd = os.path.join(HERE, "trace_stop_watchdog.py")
        cmd = ["python3", wd, "--node-ip", args.node_ip,
               "--profile-max", str(profile_max),
               "--trace-glob", trace_glob,
               "--launch-epoch", str(launch_epoch),
               "--out", args.watchdog_out]
        if args.device_id:
            cmd += ["--device-id", args.device_id]
        for cf in args.carrier_file:
            cmd += ["--carrier-file", cf]
        try:
            logf = open(args.watchdog_log, "w", encoding="utf-8")
            # Detached background process so it survives this launcher returning
            # and owns the deadline independently of any later LLM/Coder action.
            subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT,
                             start_new_session=True)
            print(f"Trace-stop watchdog armed automatically (profile-max={profile_max}s, "
                  f"trace-glob={trace_glob}, launch-epoch={launch_epoch:.0f}, "
                  f"out={args.watchdog_out}).")
        except OSError as exc:
            # Arming failure must be visible but must NOT fail the traffic launch
            # (traffic already started). Report explicitly.
            print(f"WARNING: could not arm trace-stop watchdog: {exc}", file=sys.stderr)
