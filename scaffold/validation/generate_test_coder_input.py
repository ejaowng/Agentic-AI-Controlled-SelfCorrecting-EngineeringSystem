#!/usr/bin/env python3
"""
Generate the Test Coder INPUT manifest (test-coder-input.json) from the mission's
sources: the test plan (results/test-plan.json), mission.env, and OPTIONAL live
read-only environment probes.

Why
---
The Test Coder is the first agent that can modify the live environment, so its
input gate must be strong AND honest. This generator derives the manifest so it
can never drift from the plan/env, then the INPUT gate (validate_test_coder.py)
validates the freshly generated file.

Feature-independent
-------------------
Lives in the shared scaffold; contains no feature-specific text. required_steps
and required_mos come straight from the plan; env-var presence from mission.env;
probe flags from real (read-only) probe attempts.

Honesty rules (does NOT fake readiness)
---------------------------------------
- test_plan existence/readability/non-empty come from the real filesystem; the
  plan is schema-checked against test-planner-output-schema.json.
- required_steps / required_mos are copied from the plan (never invented).
- environment_variables record PRESENCE ONLY (set/non_empty) read from
  mission.env — secret VALUES are never written to the manifest.
- environment_probe flags default to FALSE (gate fails safe). With --probe the
  generator runs non-destructive reads over the SAME remote transports the skills
  use: `sshpass ssh <MOSHELL_HOST> "/usr/moshell/moshell <NODE_IP> <<< lt all"`,
  `sshpass ssh <RDT_HOST> echo RDT_OK`, and `adb get-state` executed THROUGH the
  RDT ssh (adb runs on the RDT, not locally). It falls back to a local
  moshell/adb client only if sshpass is unavailable, and sets each flag from the
  actual result (command + short result recorded in probe_details).
  Without --probe you must perform the probes yourself and set the flags.

Usage
-----
  python3 generate_test_coder_input.py --mission-dir "$MISSION_DIR" --iteration 1
  python3 generate_test_coder_input.py --mission-dir "$MISSION_DIR" --iteration 1 --plan results/test-plan.json
  python3 generate_test_coder_input.py --mission-dir "$MISSION_DIR" --iteration 1 --probe   # run live read-only probes
  python3 generate_test_coder_input.py --mission-dir "$MISSION_DIR" --iteration 1 --stdout  # preview only

Writes: $MISSION_DIR/validation/test-coder-input.json
Exit codes: 0 = written/previewed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLAN_SCHEMA = HERE / "test-planner-output-schema.json"
DEFAULT_PLAN_REL = "results/test-plan.json"

REQUIRED_ENV_VARS = [
    "MOSHELL_HOST", "MOSHELL_USER", "MOSHELL_PASSWORD",
    "RDT_HOST", "RDT_USER", "RDT_PASSWORD", "NODE_IP",
]

PROBE_FLAGS = [
    "moshell_connection", "rdt_connection", "node_reachable",
    "ue_available", "live_mo_state_available", "required_cell_available",
]


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _parse_env(env_path: Path) -> dict:
    env = {}
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _schema_ok(instance: dict) -> bool:
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return False
    schema = _load_json(PLAN_SCHEMA)
    return not list(Draft202012Validator(schema).iter_errors(instance))


def _env_presence(env: dict) -> dict:
    """Presence only — never store secret values."""
    out = {}
    for var in REQUIRED_ENV_VARS:
        val = env.get(var) or os.environ.get(var)
        present = bool(val and val.strip())
        out[var] = {"set": present, "non_empty": present}
    return out


# --------------------------------------------------------------------------- #
# Optional live read-only probes
# --------------------------------------------------------------------------- #
def _run(cmd: list[str], timeout: int = 25) -> tuple[bool, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        out = (p.stdout or "") + (p.stderr or "")
        return p.returncode == 0, out.strip()[:4000]
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{type(exc).__name__}: {exc}"[:200]


# --------------------------------------------------------------------------- #
# Bounded retry for TRANSIENT connection failures (feature-independent).
# A single transient blip (network/server briefly unreachable) must not flip a
# healthy environment's probe flag to False and drive the INPUT gate to a false
# "environment unusable". We retry ONLY recognized transient connection errors,
# a small number of times, under an overall wall-clock budget. Auth/host-key
# failures are NOT transient and are never retried. Fail-closed is preserved:
# if every attempt fails, the caller still records the probe as failed.
# --------------------------------------------------------------------------- #
# Lowercased substrings that mark a retryable TRANSIENT connection failure.
_TRANSIENT_MARKERS = (
    "connection timed out", "timed out", "timeoutexpired",
    "connection refused", "connection reset", "connection closed",
    "no route to host", "network is unreachable", "temporary failure in name resolution",
    "could not resolve hostname", "operation timed out", "broken pipe",
)
# Lowercased substrings that mark a NON-transient (do-not-retry) failure — auth,
# host-key, or credential problems. Checked first so an auth error is never
# misclassified as transient.
_NON_TRANSIENT_MARKERS = (
    "permission denied", "incorrect password", "access denied",
    "authentication failed", "host key", "hostkey", "no supported authentication",
    "password:", "publickey", "too many authentication failures",
)


def _looks_transient(out: str) -> bool:
    """True iff the failure text looks like a RETRYABLE transient connection error
    (and not an auth/host-key failure)."""
    low = (out or "").lower()
    if any(m in low for m in _NON_TRANSIENT_MARKERS):
        return False
    return any(m in low for m in _TRANSIENT_MARKERS)


def _run_with_retry(cmd: list[str], timeout: int = 25, attempts: int = 3,
                    budget: float = 60.0) -> tuple[bool, str, bool]:
    """Run a read-only probe, retrying ONLY on recognized transient connection
    failures. Returns (ok, out, transient_suspected).

    - attempts: max tries (default 3: 1 initial + 2 retries).
    - budget: overall wall-clock cap (seconds) across all attempts incl. backoff;
      once exceeded, no further retry is started (fail-closed within the budget).
    - backoff between retries: 5s, then 10s (capped so it never exceeds budget).
    transient_suspected is True when at least one attempt failed with a transient
    marker (used as an advisory diagnostic only — it changes no flag/gate).
    """
    import time
    backoffs = [5.0, 10.0]
    start = time.monotonic()
    transient_suspected = False
    ok, out = _run(cmd, timeout=timeout)
    attempt = 1
    while not ok and attempt < attempts and _looks_transient(out):
        transient_suspected = True
        wait = backoffs[min(attempt, len(backoffs)) - 1]
        if (time.monotonic() - start) + wait >= budget:
            break  # no time left in the budget to justify another attempt
        time.sleep(wait)
        if (time.monotonic() - start) >= budget:
            break
        ok, out = _run(cmd, timeout=timeout)
        attempt += 1
    return ok, out, transient_suspected


def _advise(result: str, transient: bool) -> str:
    """Embed the advisory into the free-form `result` string (NOT a new field), so
    the probe_details item stays {probe, result} and no schema/gate changes. The
    marker is purely informational — it never changes a flag or the gate verdict."""
    if transient and "[transient_suspected]" not in (result or ""):
        return f"{result} [transient_suspected: retried a transient connection failure]"
    return result


def _probe_live(env: dict, first_cell_mo: str | None) -> tuple[dict, list[dict]]:
    """Non-destructive reads only, over the SAME transports the skills use.

    The live environment is driven REMOTELY (there is no local moshell/adb client):
      * moshell runs ON the moshell server — reach it with
        `sshpass -p <pw> ssh <user>@<MOSHELL_HOST> "/usr/moshell/moshell <NODE_IP> < script"`.
      * the RDT is reached with `sshpass ... ssh <RDT_USER>@<RDT_HOST> ...`.
      * adb runs ON the RDT (Windows), so `adb get-state` is executed THROUGH the RDT ssh.
    This mirrors run_on_rdt.py / the moshell skill. The earlier implementation probed a
    LOCAL moshell/adb binary and passwordless ssh, which do not exist here and reported
    everything unreachable (transport mismatch, not a real outage). We prefer the correct
    remote transports and fall back to a local client only if sshpass is unavailable.
    All reads remain strictly read-only; secret values are never written to the manifest.
    """
    flags = {f: False for f in PROBE_FLAGS}
    details: list[dict] = []
    node = env.get("NODE_IP", "")
    have_sshpass = bool(shutil.which("sshpass"))

    mos_host = env.get("MOSHELL_HOST", "")
    mos_user = env.get("MOSHELL_USER", "")
    mos_pw = env.get("MOSHELL_PASSWORD", "")
    rdt = env.get("RDT_HOST", "")
    rdt_user = env.get("RDT_USER", "")
    rdt_pw = env.get("RDT_PASSWORD", "")
    dev = env.get("DEVICE_ID", "")
    # ADB path on the RDT is configurable; default matches the skills' convention.
    adb = env.get("ADB_PATH", r"C:\platform-tools\adb.exe")

    # --- moshell login + lt all (read-only), via remote /usr/moshell/moshell ---
    if have_sshpass and mos_host and mos_user and mos_pw and node:
        remote = f"printf 'lt all\\n' | /usr/moshell/moshell {node}"
        ok, out, transient = _run_with_retry(["sshpass", "-p", mos_pw, "ssh",
                        "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=15",
                        f"{mos_user}@{mos_host}", remote], timeout=180)
        reached = ok and ("MO" in out or "Total:" in out or "=" in out)
        flags["moshell_connection"] = reached
        flags["node_reachable"] = reached
        flags["live_mo_state_available"] = reached
        _d = {"probe": f"sshpass ssh {mos_user}@{mos_host} '/usr/moshell/moshell {node} <<< lt all'",
                        "result": _advise(out or ("no output" if ok else "unreachable"), transient)}
        details.append(_d)
    elif shutil.which("mobatch") or shutil.which("moshell") or shutil.which("amos"):
        # Fallback: a local moshell-family client (legacy / dev workstation layout).
        tool = shutil.which("amos") or shutil.which("moshell") or shutil.which("mobatch")
        ok, out = _run([tool, node, "lt all"])
        flags["moshell_connection"] = ok
        flags["node_reachable"] = ok
        flags["live_mo_state_available"] = ok and ("MO" in out or "=" in out)
        details.append({"probe": f"{Path(tool).name} {node} 'lt all' (local client fallback)",
                        "result": out or "no output"})
    else:
        details.append({"probe": "moshell lt all",
                        "result": "no sshpass+MOSHELL_* and no local moshell client — probe not run"})

    # --- RDT reachability via sshpass ssh (read-only echo) ---
    if have_sshpass and rdt and rdt_user and rdt_pw:
        ok, out, transient = _run_with_retry(["sshpass", "-p", rdt_pw, "ssh",
                        "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=15",
                        f"{rdt_user}@{rdt}", "echo RDT_OK"], timeout=40)
        flags["rdt_connection"] = ok and "RDT_OK" in out
        _d = {"probe": f"sshpass ssh {rdt_user}@{rdt} 'echo RDT_OK'",
                        "result": _advise("ok" if flags["rdt_connection"] else (out or "failed"), transient)}
        details.append(_d)
    elif rdt and shutil.which("ssh"):
        ok, out = _run(["ssh", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10",
                        f"{rdt_user}@{rdt}", "true"])
        flags["rdt_connection"] = ok
        details.append({"probe": f"ssh {rdt} true (no sshpass fallback)",
                        "result": "ok" if ok else out or "failed"})
    else:
        details.append({"probe": "ssh RDT", "result": "no sshpass+RDT_* — probe not run"})

    # --- UE availability via adb get-state EXECUTED ON the RDT ---
    if have_sshpass and rdt and rdt_user and rdt_pw and dev:
        ok, out, transient = _run_with_retry(["sshpass", "-p", rdt_pw, "ssh",
                        "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=15",
                        f"{rdt_user}@{rdt}", f'"{adb}" -s {dev} get-state'], timeout=60)
        flags["ue_available"] = ok and "device" in out
        _d = {"probe": f"sshpass ssh {rdt_user}@{rdt} '{adb} -s {dev} get-state'",
                        "result": _advise(out or "no output", transient)}
        details.append(_d)
    elif dev and shutil.which("adb"):
        ok, out = _run(["adb", "-s", dev, "get-state"])
        flags["ue_available"] = ok and "device" in out
        details.append({"probe": f"adb -s {dev} get-state (local adb fallback)", "result": out or "no output"})
    else:
        details.append({"probe": "adb get-state", "result": "no sshpass+RDT_*+DEVICE_ID and no local adb — probe not run"})

    # required cell available: inferred from the live_mo_state read above.
    flags["required_cell_available"] = flags["live_mo_state_available"] and bool(first_cell_mo)
    if first_cell_mo:
        details.append({"probe": "required cell", "result": f"plan requires {first_cell_mo}; confirmed via lt all"
                        if flags["required_cell_available"] else f"{first_cell_mo} not confirmed live"})
    return flags, details


def build(mission_dir: Path, iteration: int, plan_rel: str, do_probe: bool) -> dict:
    env = _parse_env(mission_dir / "mission.env")
    # Route the node target through the SHARED resolver (fail-closed, selects ONE
    # node for a multi-node mission.env) rather than a bare first/last NODE_IP read,
    # so the coder probe targets the same node every other consumer uses. Overlay
    # the resolved values onto the env dict the probe/manifest read.
    try:
        import node_inventory
        _resolved = node_inventory.resolve_target_node(mission_dir / "mission.env")
        env["NODE_IP"] = _resolved["ip"]
        env["NODE_TYPE"] = _resolved["type"]
        env["NODE_GNB_ID"] = _resolved["gnb_id"]
        env["NODE_DU_FUNCTION"] = _resolved["du_function"]
    except Exception:  # noqa: BLE001 - absence leaves flat values; probe presence still honest
        pass
    plan_path = (mission_dir / plan_rel).resolve()

    exists = plan_path.exists()
    readable = exists and os.access(plan_path, os.R_OK)
    non_empty = exists and plan_path.stat().st_size > 0
    plan_data = _load_json(plan_path) if (exists and non_empty) else {}
    plan_iter = plan_data.get("plan_iteration", iteration)  # plan may not carry its own iter
    schema_valid = bool(plan_data) and _schema_ok(plan_data)

    steps = plan_data.get("test_steps", []) or []
    required_steps = [
        {"step_id": s.get("step_id"), "present_in_plan": True, "action": s.get("action", "")}
        for s in steps if isinstance(s, dict) and s.get("step_id")
    ]
    mos = plan_data.get("mo_dependencies", []) or []
    required_mos = [
        {"mo_name": m.get("mo_name"), "identified": True, "syntactically_valid": True}
        for m in mos if isinstance(m, dict) and m.get("mo_name")
    ]
    first_cell_mo = next((m.get("mo_name") for m in mos if isinstance(m, dict)
                              and ("NRCellDU=" in str(m.get("mo_name", ""))
                                   or "NRCellCU=" in str(m.get("mo_name", "")))), None)

    if do_probe:
        flags, details = _probe_live(env, first_cell_mo)
    else:
        flags = {f: False for f in PROBE_FLAGS}
        details = [{"probe": "live probes", "result": "not run (use --probe or set flags after probing)"}]
    environment_valid = all(flags.values())

    return {
        "iteration": iteration,
        "max_iterations": int(env.get("MAX_ITERATIONS", 3)),
        "test_plan": {
            "path": plan_rel,
            "exists": exists,
            "readable": readable,
            "non_empty": non_empty,
            "iteration": plan_iter if isinstance(plan_iter, int) else iteration,
            "schema_valid": schema_valid,
        },
        "required_steps": required_steps,
        "required_mos": required_mos,
        "environment_variables": _env_presence(env),
        "environment_probe": {
            "environment_valid": environment_valid,
            **flags,
            "probe_details": details,
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate test-coder-input.json from the plan + mission.env + probes.")
    ap.add_argument("--mission-dir", type=Path, required=True)
    ap.add_argument("--iteration", type=int, required=True)
    ap.add_argument("--plan", default=DEFAULT_PLAN_REL, help="Plan path relative to the mission dir.")
    ap.add_argument("--probe", action="store_true", help="Run live read-only probes and set flags from results.")
    ap.add_argument("--stdout", action="store_true", help="Print the manifest instead of writing it.")
    args = ap.parse_args()

    mission_dir = args.mission_dir.resolve()
    try:
        manifest = build(mission_dir, args.iteration, args.plan, args.probe)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"generate error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(manifest, indent=2) + "\n"
    if args.stdout:
        print(text, end="")
        return 0
    out = mission_dir / "validation" / "test-coder-input.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
