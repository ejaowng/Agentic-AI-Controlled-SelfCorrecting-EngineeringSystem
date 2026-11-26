#!/usr/bin/env python3
"""Run moshell commands on the node via the moshell server (stdin-pipe pattern).
Usage: run_mos2.py <node_ip> <local_mos_file>
Feeds the .mos file contents to `moshell <node_ip>` over stdin (no -b flag, which
is illegal on this moshell version). Matches the working start_log.py pattern.
"""
import subprocess, sys, os

MOS_HOST = "10.107.11.3"
MOS_USER = "ejaowng"
MOS_PASS = "Ericsson123@"
MOSHELL = "/usr/moshell/moshell"

if len(sys.argv) != 3:
    print(f"Usage: {sys.argv[0]} <node_ip> <local_mos_file>", file=sys.stderr); sys.exit(2)
node_ip, local_mos = sys.argv[1], sys.argv[2]
mos_body = open(local_mos).read()
# ensure trailing newline + an explicit 'q' so moshell exits cleanly (no TIMEOUT wait)
if not mos_body.endswith("\n"):
    mos_body += "\n"
mos_body += "q\n"

def ssh(cmd, input_data=None, timeout=200):
    return subprocess.run(
        ["sshpass", "-p", MOS_PASS, "ssh", "-o", "StrictHostKeyChecking=no",
         "-o", "ConnectTimeout=25", f"{MOS_USER}@{MOS_HOST}", cmd],
        input=input_data, capture_output=True, text=True, timeout=timeout)

run = ssh(f"timeout 180 {MOSHELL} {node_ip}", input_data=mos_body)
sys.stdout.write((run.stdout or "").replace("\r", ""))
if (run.stderr or "").strip():
    sys.stderr.write("\n[stderr]\n" + run.stderr.replace("\r", ""))
sys.exit(run.returncode)
