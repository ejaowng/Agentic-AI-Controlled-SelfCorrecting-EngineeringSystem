#!/usr/bin/env python3
"""
adb_read.py — stable single-session ADB *read* on the RDT (Fix 1).

Problem this solves (observed, repeatedly, in live runs): when the RDT's adb
client/server versions disagree (e.g. "adb server version (41) doesn't match
this client (40)"), each FRESH ssh session that issues a lone `adb -s <dev>
shell ...` races the daemon — the first call starts the server, the next call
"cannot connect to daemon". Read-only state checks (getprop, ping, ps, dumpsys,
date) then return daemon-startup noise instead of the value.

The reliable pattern discovered in those runs is to run `adb start-server`
and the actual `adb -s <device> shell <cmd>` in ONE ssh session so the daemon
stays up for the read. This helper encapsulates exactly that — nothing more.

Scope / non-goals (per approved Stage 2 safeguards):
  * READ-only convenience for quick device state checks. It does NOT replace or
    change run_on_rdt.py's deploy path (scheduled-task PS1 launch), which stays
    exactly as-is.
  * NON-DESTRUCTIVE to a shared ADB server: this helper NEVER issues
    `adb kill-server` and NEVER `taskkill` — it only `adb start-server`s, which
    brings the host's existing server up if it is down and is a no-op if it is
    already running. The observed daemon churn was caused by using SEPARATE ssh
    sessions for start vs read; running both in ONE session fixes it without
    touching the server other devices/users may share.
  * Recovery is at most ONE retry, using the SAME non-destructive single-session
    approach, and only when the first read did NOT succeed AND the output shows
    the daemon-churn signature. A read that succeeded but merely printed
    transient daemon startup noise never triggers a retry.

Success / failure (unambiguous):
  The device read is gated with `&&` on a unique success sentinel that is echoed
  ONLY when `adb -s <device> shell <cmd>` exits 0. Success is defined as "ssh
  transport ran AND the sentinel is present" — NOT process-ran, and NOT nonempty
  stdout (a valid read may be legitimately empty). An SSH/ADB transport failure
  or a nonzero adb shell command therefore yields a nonzero exit code. The
  sentinel is stripped from stdout before output, so it never leaks into the
  caller's parsed device value; stdout/stderr are otherwise preserved verbatim.

Usage:
  python3 adb_read.py <rdt_host> <rdt_user> <rdt_password> <device_id> <adb_shell_cmd>

  <adb_shell_cmd> is the part AFTER `adb -s <device> shell`, e.g.:
     "getprop gsm.network.type"
     "ping -c 2 10.238.88.6"
     "ps -A | grep iperf"

Exit code: 0 only when the read succeeded (sentinel present); nonzero otherwise.
The command's own output is printed to stdout for the caller to parse.
"""
from __future__ import annotations

import os
import subprocess
import sys

# Collection-phase guard: an RDT/ADB read during a workflow run is a
# data-COLLECTION action (Coder/CODING only), same boundary as run_on_rdt.py.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _collection_guard import enforce_coding_phase  # noqa: E402

ADB = r"C:\platform-tools\adb.exe"

# Unique success sentinel. Emitted (via `&&`) only when the device-scoped
# `adb shell` exits 0, so it cleanly separates a real read (even an empty one)
# from transport/daemon failure. Stripped from stdout before returning.
_OK_MARKER = "ADB_READ_OK_8f3c2a"

# Substrings that indicate the version-mismatch / daemon-churn condition. Used
# ONLY to decide whether a FAILED read is worth one non-destructive retry;
# matched case-insensitively against combined stdout+stderr.
_CHURN_MARKERS = (
    "doesn't match this client",
    "cannot connect to daemon",
    "could not read ok from adb server",
    "failed to start daemon",
)


def _ssh_opts():
    return ["-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=25"]


def _run_session(host, user, password, remote_cmd, timeout=90):
    """Run one remote command string in a single ssh session on the RDT."""
    return subprocess.run(
        ["sshpass", "-p", password, "ssh", *_ssh_opts(), f"{user}@{host}", remote_cmd],
        capture_output=True, text=True, timeout=timeout,
    )


def _single_session_read(host, user, password, device, shell_cmd):
    """Build + run the one-session read (NON-destructive).

    One SSH session: `adb start-server` (bring the host's existing server up if
    it is not already running — never kills it) then the device-scoped read.
    The read is gated with `&&` on a unique success sentinel, so the marker is
    emitted ONLY when the `adb -s <device> shell <cmd>` itself exits 0. This
    lets the caller distinguish a real read (even one with empty output) from a
    transport/daemon failure, without relying on nonempty stdout.

    No `kill-server` and no `taskkill`: this never tears down a shared ADB
    server that other devices/users may be relying on.

    `& ping -n 2 127.0.0.1 >nul &` is a portable in-session settle delay on the
    Windows RDT so a freshly started daemon is ready before the read.
    """
    read = (
        f'"{ADB}" -s {device} shell {shell_cmd} '
        f"&& echo {_OK_MARKER}"
    )
    remote = f'"{ADB}" start-server & ping -n 2 127.0.0.1 >nul & {read}'
    return _run_session(host, user, password, remote)


def _succeeded(cp):
    """A read succeeded iff the ssh/transport ran AND the success sentinel is
    present in the RAW output (i.e. the device-scoped `adb shell` exited 0).

    Call this on the RAW CompletedProcess BEFORE the marker is stripped. On the
    object returned by `adb_read()` the verdict is also recorded as `.read_ok`
    (stable regardless of stripping) — prefer that attribute when available.
    """
    if getattr(cp, "read_ok", None) is not None:
        return cp.read_ok
    return cp.returncode == 0 and _OK_MARKER in (cp.stdout or "")


def _strip_marker(stdout):
    """Remove the success sentinel line(s) from stdout before returning it to
    the caller, so the marker never leaks into parsed device output."""
    if not stdout:
        return stdout
    kept = [ln for ln in stdout.splitlines() if ln.strip() != _OK_MARKER]
    # Preserve a trailing newline shape similar to the original.
    text = "\n".join(kept)
    if stdout.endswith("\n") and text:
        text += "\n"
    return text


def _finalize(cp, ok):
    """Record the success verdict (computed BEFORE stripping) on the object and
    strip the sentinel from stdout, then return it."""
    cp.read_ok = ok
    cp.stdout = _strip_marker(cp.stdout)
    return cp


def adb_read(host, user, password, device, shell_cmd):
    """Perform a stable single-session adb read with at most ONE non-destructive
    retry.

    Returns the CompletedProcess of the attempt returned to the caller, with a
    `.read_ok` bool recorded (success computed BEFORE stripping) and the success
    sentinel stripped from stdout. Callers/CLI derive success from `.read_ok`
    (equivalently `_succeeded()`), NOT from exit code or nonempty stdout.
    """
    first = _single_session_read(host, user, password, device, shell_cmd)
    if _succeeded(first):
        return _finalize(first, True)

    # Only retry when the read did NOT succeed AND the output shows the
    # daemon-churn signature. A successful read whose output merely contained
    # transient daemon noise never reaches here (it returned above), so daemon
    # startup messages cannot trigger an unnecessary retry.
    combined = f"{first.stdout}\n{first.stderr}".lower()
    if any(marker in combined for marker in _CHURN_MARKERS):
        second = _single_session_read(host, user, password, device, shell_cmd)
        return _finalize(second, _succeeded(second))

    return _finalize(first, False)


def main(argv):
    if len(argv) != 6:
        print(
            f"Usage: {argv[0]} <rdt_host> <rdt_user> <rdt_password> <device_id> "
            f"<adb_shell_cmd>",
            file=sys.stderr,
        )
        return 2

    enforce_coding_phase("adb_read.py")

    host, user, password, device, shell_cmd = argv[1:6]
    result = adb_read(host, user, password, device, shell_cmd)
    if result.stdout:
        sys.stdout.write(result.stdout)
    if result.stderr:
        sys.stderr.write(result.stderr)
    # Success is the presence of the success sentinel (SSH ran AND the adb shell
    # exited 0) — NOT process-ran and NOT nonempty stdout. A failed SSH/ADB
    # transport or a nonzero adb shell command yields a nonzero exit here.
    return 0 if _succeeded(result) else 1



if __name__ == "__main__":
    sys.exit(main(sys.argv))
