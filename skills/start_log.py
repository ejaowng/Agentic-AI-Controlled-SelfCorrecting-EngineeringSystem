#!/usr/bin/env python3
import subprocess, sys, os, json, datetime

# Collection-phase guard: start_log is a data-COLLECTION tool (Coder/CODING only).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _collection_guard import enforce_coding_phase
enforce_coding_phase("start_log.py")

if len(sys.argv) < 3 or len(sys.argv) > 4:
    print(f"Usage: {sys.argv[0]} <node_ip> <node_type> [mission_dir]", file=sys.stderr)
    print("  node_type: CRGNB or MSRBS", file=sys.stderr)
    print("  mission_dir: path to mission directory containing <node_type>_Log.txt (optional, defaults to script directory)", file=sys.stderr)
    sys.exit(1)

node_ip = sys.argv[1]
node_type = sys.argv[2].upper()

if node_type not in ("CRGNB", "MSRBS"):
    print(f"Error: node_type must be CRGNB or MSRBS, got '{node_type}'", file=sys.stderr)
    sys.exit(1)

# Moshell server credentials
MOS_HOST = "10.107.11.3"
MOS_USER = "ejaowng"
MOS_PASS = "Ericsson123@"

# Read log commands from file
if len(sys.argv) == 4:
    log_dir = sys.argv[3]
else:
    log_dir = os.path.dirname(os.path.abspath(__file__))
log_file = os.path.join(log_dir, f"{node_type}_Log.txt")

if not os.path.exists(log_file):
    print(f"Error: Log file not found: {log_file}", file=sys.stderr)
    sys.exit(1)

with open(log_file, "r") as f:
    commands = [line.strip() for line in f if line.strip() and not line.strip().startswith("#")]

screen_name = f"moslog_{node_ip.replace(':', '_')}"

def ssh_run(cmd, input_data=None, timeout=30):
    return subprocess.run(
        ["sshpass", "-p", MOS_PASS, "ssh", "-o", "StrictHostKeyChecking=no",
         f"{MOS_USER}@{MOS_HOST}", cmd],
        input=input_data, capture_output=True, text=True, timeout=timeout
    )

# Kill any existing screen session for this node
ssh_run(f"screen -S {screen_name} -X quit 2>/dev/null")

# Build a wrapper script: use tail -f to keep moshell stdin open,
# then append commands which get fed to moshell as they come
all_commands = ["mon-"] + commands
cmd_file = f"/tmp/mos_cmds_{node_ip.replace(':', '_')}"

wrapper = f"""#!/bin/bash
rm -f {cmd_file}
touch {cmd_file}
tail -f {cmd_file} | moshell {node_ip} &
MOSPID=$!
# Append commands
{chr(10).join(f"echo '{cmd}' >> {cmd_file}; sleep 1" for cmd in all_commands)}
wait $MOSPID
"""

# Upload and run in detached screen
ssh_run(f"cat > /tmp/mos_wrapper_{node_ip.replace(':', '_')}.sh", input_data=wrapper, timeout=30)

# Capture the run-start epoch at the moment the trace is launched. download_log.py's
# freshness guard reads this to reject a resolved trace that predates this run
# (so "newest match" can never pick a prior run's file). Written best-effort:
# a failure here must never break log collection.
_run_start = datetime.datetime.now().astimezone()
ssh_run(f"screen -dmS {screen_name} bash /tmp/mos_wrapper_{node_ip.replace(':', '_')}.sh")

# Persist the marker into the mission's results/ (only when a mission_dir was given;
# with the script-dir fallback there is no mission results/ to write to).
if len(sys.argv) == 4:
    try:
        results_dir = os.path.join(log_dir, "results")
        os.makedirs(results_dir, exist_ok=True)
        marker_path = os.path.join(results_dir, "log-run-start.json")
        with open(marker_path, "w", encoding="utf-8") as fh:
            json.dump({
                "run_start_epoch": _run_start.timestamp(),
                "run_start_iso": _run_start.isoformat(timespec="seconds"),
                "node_ip": node_ip,
                "node_type": node_type,
            }, fh, indent=2)
        print(f"run-start marker: {marker_path} (epoch {_run_start.timestamp():.0f})")
    except OSError as exc:
        print(f"warning: could not write run-start marker: {exc}", file=sys.stderr)

print(f"Log collection started on {node_ip} ({node_type}).")
