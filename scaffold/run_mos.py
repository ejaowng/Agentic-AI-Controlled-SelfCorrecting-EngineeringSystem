#!/usr/bin/env python3
"""Run a single .mos script on the remote moshell server against the node.
Usage: run_mos.py <node_ip> <local_mos_file>"""
import subprocess, sys, os

MOS_HOST = "10.107.11.3"
MOS_USER = "ejaowng"
MOS_PASS = "Ericsson123@"
MOSHELL = "/usr/moshell/moshell"

if len(sys.argv) != 3:
    print(f"Usage: {sys.argv[0]} <node_ip> <local_mos_file>", file=sys.stderr); sys.exit(2)
node_ip, local_mos = sys.argv[1], sys.argv[2]
mos_body = open(local_mos).read()
remote_mos = f"/tmp/run_mos_{os.getpid()}.mos"

def ssh(cmd, input_data=None, timeout=180):
    return subprocess.run(["sshpass","-p",MOS_PASS,"ssh","-o","StrictHostKeyChecking=no",
        "-o","ConnectTimeout=20",f"{MOS_USER}@{MOS_HOST}",cmd],
        input=input_data, capture_output=True, text=True, timeout=timeout)

up = ssh(f"cat > {remote_mos}", input_data=mos_body)
if up.returncode != 0:
    print("UPLOAD_FAILED", up.stderr, file=sys.stderr); sys.exit(1)
run = ssh(f"{MOSHELL} -b {node_ip} {remote_mos}; rm -f {remote_mos}", timeout=180)
sys.stdout.write((run.stdout or "").replace("\r",""))
if (run.stderr or "").strip():
    sys.stderr.write("\n[stderr]\n"+run.stderr.replace("\r",""))
sys.exit(run.returncode)
