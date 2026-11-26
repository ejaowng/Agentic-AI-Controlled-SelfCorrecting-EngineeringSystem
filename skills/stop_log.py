#!/usr/bin/env python3
import subprocess, sys

# Collection-phase guard: stop_log is a data-COLLECTION tool (Coder/CODING only).
import os as _os
sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
from _collection_guard import enforce_coding_phase
enforce_coding_phase("stop_log.py")

if len(sys.argv) != 2:
    print(f"Usage: {sys.argv[0]} <node_ip>", file=sys.stderr)
    sys.exit(1)

node_ip = sys.argv[1]

# Moshell server credentials
MOS_HOST = "10.107.11.3"
MOS_USER = "ejaowng"
MOS_PASS = "Ericsson123@"

screen_name = f"moslog_{node_ip.replace(':', '_')}"

def ssh_run(cmd, timeout=120):
    return subprocess.run(
        ["sshpass", "-p", MOS_PASS, "ssh", "-o", "StrictHostKeyChecking=no",
         f"{MOS_USER}@{MOS_HOST}", cmd],
        capture_output=True, text=True, timeout=timeout
    )

# Send mon- into the screen session to stop traces, then quit moshell
ssh_run(f"screen -S {screen_name} -X stuff 'mon-\\n'", timeout=30)

# Give it a moment to process
import time
time.sleep(5)

# Kill the screen session
ssh_run(f"screen -S {screen_name} -X quit 2>/dev/null", timeout=30)

print(f"Log collection stopped on {node_ip}.")
