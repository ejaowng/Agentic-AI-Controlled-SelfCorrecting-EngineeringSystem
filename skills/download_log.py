#!/usr/bin/env python3
"""
download_log.py - Download and decompress a node trace log from the moshell server.

Implements the Analyzer's log-download boundary (workflow §3.D) as a FIXED,
non-negotiable sequence that is never replaced, bypassed, or reordered:
    1. create a NEW gzip archive of the target raw .log on the moshell server
    2. download that newly-created .gz via scp
    3. decompress it locally

Under the Graceful Failure Principle a failure at ANY step becomes STRUCTURED,
ROUTABLE EVIDENCE (a log-download-attempt record), never a crash. The script:
  * resolves the target RAW .log on the server (newest match for a pattern) —
    NEVER a pre-existing .gz; a leftover .gz that merely matches the filename
    pattern is never selected or downloaded,
  * ALWAYS compresses that raw .log to a fresh .log.gz on the server (gzip -kf),
    so the archive downloaded was created NOW,
  * downloads the .gz via scp,
  * decompresses it locally under <mission_dir>/results/,
  * prints the explicit marker  LOG_DOWNLOAD_SUCCESS=True|False  on stdout, and
  * writes results/log-download-attempt_<iteration>.json conforming to
    validation/log-download-attempt-schema.json.

Exit code reflects EXECUTION health (did the process run?). The business outcome
(did the download achieve its goal?) is the `success` field / marker, which the
orchestrator uses for routing — never exit_code alone.

Usage:
  python3 download_log.py <remote_log_name_or_pattern> <mission_dir> [iteration] \
      [--run-start <epoch_seconds>]

<remote_log_name_or_pattern> may be an EXACT filename or a glob PATTERN with `*`
wildcards (or `<...>` / `$...` placeholders, which are normalized to `*`). A
trailing `.gz` is stripped: the target is ALWAYS the raw .log. The node names each
trace with a per-run timestamp (an `$(date ...)` segment), so the name authored in
feature.md is a pattern; this script resolves the raw .log on the moshell server
with `ls -1t` and takes the NEWEST matching raw trace (never a pre-existing .gz).

--run-start <epoch_seconds> (OPTIONAL override of the freshness guard): the
run-start wall-clock epoch for this run. Normally UNNEEDED — start_log.py writes
results/log-run-start.json and this script reads it automatically. When a
run-start is known (from the flag or the marker), the resolved RAW .log is
rejected as REMOTE_FILE_NOT_FOUND (no download) if its embedded `$(date ...)`
timestamp OR server mtime predates run_start - 120s, AND the freshly-created .gz
is independently re-checked to have been created after run_start - 120s. So
"newest match" can never silently resolve to a PRIOR run's trace, and a stale
pre-existing archive can never be downloaded. With no flag AND no marker, the
freshness guard stays off (backward compatible), but the ALWAYS-create-new-.gz
sequence still holds.

Connection details come from mission.env (MOSHELL_HOST/USER/PASSWORD) via the
same convention as start_log.py / stop_log.py. They may be overridden with the
env vars MOSHELL_HOST / MOSHELL_USER / MOSHELL_PASSWORD.
"""
import datetime
import gzip
import json
import os
import re
import shutil
import subprocess
import sys

# --- Moshell server credentials (same defaults as start_log.py/stop_log.py) ---
MOS_HOST = os.environ.get("MOSHELL_HOST", "10.107.11.3")
MOS_USER = os.environ.get("MOSHELL_USER", "ejaowng")
MOS_PASS = os.environ.get("MOSHELL_PASSWORD", "Ericsson123@")

CHAIN_FLAGS = [
    "connection_succeeded",
    "remote_file_exists",
    "download_completed",
    "decompression_succeeded",
    "local_file_exists",
    "local_file_non_empty",
]


def _now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _ssh(cmd, timeout=120):
    return subprocess.run(
        ["sshpass", "-p", MOS_PASS, "ssh", "-o", "StrictHostKeyChecking=no",
         "-o", "ConnectTimeout=15", f"{MOS_USER}@{MOS_HOST}", cmd],
        capture_output=True, text=True, timeout=timeout,
    )


def _scp(remote_rel, local_path, timeout=1800):
    return subprocess.run(
        ["sshpass", "-p", MOS_PASS, "scp", "-o", "StrictHostKeyChecking=no",
         "-o", "ConnectTimeout=15", f"{MOS_USER}@{MOS_HOST}:{remote_rel}", local_path],
        capture_output=True, text=True, timeout=timeout,
    )


def _to_glob(name):
    """Normalize an authored log name to a shell glob PATTERN.

    `<...>` placeholders (e.g. <nodename>, <YYYYMMDD_HHMMSS>) and leftover shell
    `$(date ...)` / `$var` tokens all become a single `*` wildcard. An exact name
    (no placeholders, no `*`) is returned unchanged.
    """
    pat = re.sub(r"<[^>]*>", "*", name)
    pat = re.sub(r"\$\([^)]*\)", "*", pat)
    pat = re.sub(r"\$\{?\w+\}?", "*", pat)
    pat = re.sub(r"\*+", "*", pat)
    return pat


def _is_pattern(name):
    return "*" in name


# Allowable clock skew (seconds) between the orchestrator's run-start epoch and
# the server-side file timestamps. Covers minor NTP drift and the gap between
# "run started" and "first trace bytes written".
_FRESHNESS_SKEW_SECONDS = 120


def _embedded_epoch(name):
    """Parse a `_YYYYMMDD_HHMMSS_` timestamp embedded in the filename -> epoch.

    The node writes the trace with a `$(date +%Y%m%d_%H%M%S)` segment in LOCAL
    time. Returns a naive-local epoch (seconds) or None if no such segment.
    """
    m = re.search(r"(\d{8})_(\d{6})", name)
    if not m:
        return None
    try:
        dt = datetime.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
        return dt.timestamp()
    except ValueError:
        return None


def _parse_args(argv):
    """Return (remote_arg, mission_dir, iteration, run_start_epoch_or_None).

    Backward compatible: positional  <remote> <mission_dir> [iteration]  still
    works. The run-start freshness guard is OPT-IN via `--run-start <epoch>`
    (seconds since epoch, local). When omitted, no freshness guard is applied.
    """
    run_start = None
    pos = []
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--run-start":
            if i + 1 >= len(argv):
                return None
            try:
                run_start = float(argv[i + 1])
            except ValueError:
                return None
            i += 2
            continue
        if a.startswith("--run-start="):
            try:
                run_start = float(a.split("=", 1)[1])
            except ValueError:
                return None
            i += 1
            continue
        pos.append(a)
        i += 1
    if not (2 <= len(pos) <= 3):
        return None
    remote_arg = pos[0]
    mission_dir = os.path.abspath(pos[1])
    iteration = int(pos[2]) if len(pos) == 3 else 1
    return remote_arg, mission_dir, iteration, run_start


def main():
    parsed = _parse_args(sys.argv)
    if parsed is None:
        print(f"Usage: {sys.argv[0]} <remote_log_name_or_pattern> <mission_dir> "
              f"[iteration] [--run-start <epoch_seconds>]", file=sys.stderr)
        sys.exit(2)
    remote_arg, mission_dir, iteration, run_start = parsed

    results_dir = os.path.join(mission_dir, "results")
    os.makedirs(results_dir, exist_ok=True)

    # If --run-start was not given, fall back to the marker start_log.py persisted
    # into results/log-run-start.json. This makes the freshness guard automatic:
    # the Analyzer need not remember to capture the epoch. An explicit --run-start
    # always wins.
    if run_start is None:
        marker_path = os.path.join(results_dir, "log-run-start.json")
        try:
            with open(marker_path, encoding="utf-8") as fh:
                run_start = float(json.load(fh).get("run_start_epoch"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            run_start = None  # no marker / unreadable -> guard simply stays off

    # The authored name may be a glob PATTERN (per-run timestamp). Normalize any
    # placeholders to `*`; the concrete remote_name is resolved after the SSH probe
    # (newest match). Until resolved we keep the pattern for the record/messages.
    remote_glob = _to_glob(remote_arg)
    remote_name = remote_glob  # replaced with the resolved exact name below

    # Derived local names are (re)computed in _set_names once the exact remote
    # filename is known; seed them from the pattern so the record is always valid.
    local_file = os.path.join("results", remote_glob[:-3] if remote_glob.endswith(".gz") else remote_glob)
    local_abs = os.path.join(mission_dir, local_file)
    local_gz_abs = local_abs + ".gz"

    record = {
        "iteration": iteration,
        "operation": "LOG_DOWNLOAD",
        "status": "FAILED",
        "success": False,
        "exit_code": 0,
        "stdout": "",
        "stderr": "",
        "error_type": None,
        "error_message": None,
        "remote_file": remote_name,
        "local_file": local_file,
        "connection_succeeded": False,
        "remote_file_exists": False,
        "download_completed": False,
        "decompression_succeeded": False,
        "local_file_exists": False,
        "local_file_non_empty": False,
        "started_at": _now(),
        "completed_at": None,
    }

    def _set_names(exact_name):
        """Bind all derived names once the exact remote filename is resolved."""
        nonlocal remote_name, local_file, local_abs, local_gz_abs
        remote_name = exact_name
        base = exact_name[:-3] if exact_name.endswith(".gz") else exact_name
        local_file = os.path.join("results", base)
        local_abs = os.path.join(mission_dir, local_file)
        local_gz_abs = local_abs + ".gz"
        record["remote_file"] = remote_name
        record["local_file"] = local_file

    def finish(success, error_type=None, error_message=None, exit_code=0):
        record["success"] = bool(success)
        record["status"] = "SUCCEEDED" if success else "FAILED"
        if success:
            # On success error_type/error_message must be ABSENT (schema enum has no
            # null, and additionalProperties is false) — remove them entirely.
            record.pop("error_type", None)
            record.pop("error_message", None)
        else:
            record["error_type"] = error_type
            record["error_message"] = error_message
        record["exit_code"] = exit_code
        record["completed_at"] = _now()
        marker = f"LOG_DOWNLOAD_SUCCESS={'True' if success else 'False'}"
        record["stdout"] = (record["stdout"] + "\n" + marker).strip()
        out_path = os.path.join(results_dir, f"log-download-attempt_{iteration}.json")
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(record, fh, indent=2)
        print(marker)
        print(f"record: {out_path}")
        if not success:
            print(f"error_type={error_type} error_message={error_message}", file=sys.stderr)
        sys.exit(0 if success else 1)

    # 1) Connectivity + resolve the exact remote RAW .log from the pattern.
    #    HARDENING: we resolve ONLY the raw .log (never a pre-existing .gz). The
    #    fixed download sequence ALWAYS creates a NEW .gz from this raw log, so a
    #    stale leftover .gz that merely matches the filename pattern can never be
    #    selected or downloaded. (Confirmed failure mode: `ls -1t` previously
    #    returned an OLD .gz that shadowed the fresh .log.)
    raw_glob = remote_glob[:-3] if remote_glob.endswith(".gz") else remote_glob
    if _is_pattern(raw_glob):
        probe_cmd = f'ls -1t {raw_glob} 2>/dev/null | head -1'
    else:
        probe_cmd = (
            f'if [ -f "{raw_glob}" ]; then echo "{raw_glob}"; else echo ""; fi'
        )
    try:
        probe = _ssh(probe_cmd)
    except subprocess.TimeoutExpired:
        finish(False, "CONNECTION_FAILURE", "SSH probe timed out", exit_code=None)
    record["stderr"] = probe.stderr
    if probe.returncode != 0:
        et = "AUTHENTICATION_FAILURE" if "permission denied" in probe.stderr.lower() else "CONNECTION_FAILURE"
        finish(False, et, probe.stderr.strip() or "SSH probe failed", exit_code=probe.returncode)
    record["connection_succeeded"] = True

    matched = probe.stdout.strip().splitlines()[-1].strip() if probe.stdout.strip() else ""
    if not matched:
        finish(False, "REMOTE_FILE_NOT_FOUND",
               f"No RAW .log matching {raw_glob} on {MOS_HOST}. The fixed sequence "
               f"requires the target .log so a FRESH .gz can be created; a pre-existing "
               f".gz is never downloaded directly.")
    record["remote_file_exists"] = True

    # Bind the exact resolved RAW filename.
    exact = matched[:-3] if matched.endswith(".gz") else matched
    _set_names(exact)

    # 1b) FRESHNESS GUARD on the resolved RAW .log (when a run-start is known):
    #     `ls -1t` resolves the NEWEST matching raw .log, which could be a PRIOR
    #     run's trace if THIS run never wrote a fresh file. Reject a resolved raw
    #     log that predates the run window on BOTH signals we have: (a) the
    #     filename's embedded $(date ...) timestamp and (b) the server-side mtime.
    #     Either older than run_start - skew => the fresh trace is missing; fail as
    #     REMOTE_FILE_NOT_FOUND so the orchestrator re-collects instead of
    #     compressing+analyzing the wrong session. (The newly-created .gz is
    #     independently re-checked in step 2b.)
    if run_start is not None:
        threshold = run_start - _FRESHNESS_SKEW_SECONDS

        emb = _embedded_epoch(matched)
        if emb is not None and emb < threshold:
            finish(False, "REMOTE_FILE_NOT_FOUND",
                   f"Resolved {matched} is STALE: embedded timestamp "
                   f"{datetime.datetime.fromtimestamp(emb).isoformat()} predates run start "
                   f"{datetime.datetime.fromtimestamp(run_start).isoformat()} "
                   f"(skew {_FRESHNESS_SKEW_SECONDS}s). No fresh trace for this run — re-collect.")

        # Server-side mtime (epoch seconds). Best-effort: if stat fails we still
        # have the embedded-timestamp check above; a missing mtime does not pass
        # the guard on its own.
        mt = _ssh(f'stat -c %Y "{matched}" 2>/dev/null || echo ""')
        mtime_line = mt.stdout.strip().splitlines()[-1].strip() if mt.stdout.strip() else ""
        try:
            mtime_epoch = float(mtime_line) if mtime_line else None
        except ValueError:
            mtime_epoch = None
        if mtime_epoch is not None and mtime_epoch < threshold:
            finish(False, "REMOTE_FILE_NOT_FOUND",
                   f"Resolved {matched} is STALE: server mtime "
                   f"{datetime.datetime.fromtimestamp(mtime_epoch).isoformat()} predates run start "
                   f"{datetime.datetime.fromtimestamp(run_start).isoformat()} "
                   f"(skew {_FRESHNESS_SKEW_SECONDS}s). No fresh trace for this run — re-collect.")
        if emb is None and mtime_epoch is None:
            # Nothing to verify freshness against; record it but do not hard-fail,
            # since an exact (non-timestamped) name legitimately has no embedded ts.
            record["stderr"] = (record["stderr"] +
                                f"\nfreshness: no embedded timestamp and no mtime for {matched}; "
                                f"guard could not be applied").strip()

    # 2) FIXED SEQUENCE STEP 1 — ALWAYS create a NEW .gz archive of the target raw
    #    .log on the server. We never download a pre-existing .gz. `-k` keeps the
    #    raw .log (so a re-run still resolves it); `-f` overwrites any stale .gz so
    #    the archive we download is guaranteed to be freshly created NOW.
    remote_gz = f"{remote_name}.gz"
    try:
        gz = _ssh(f'gzip -kf "{remote_name}"', timeout=1800)
    except subprocess.TimeoutExpired:
        finish(False, "SCRIPT_EXECUTION_ERROR", "remote gzip timed out", exit_code=None)
    if gz.returncode != 0:
        finish(False, "SCRIPT_EXECUTION_ERROR", gz.stderr.strip() or "remote gzip failed",
               exit_code=gz.returncode)

    # Verify the freshly-created .gz is present and non-empty on the server, and
    # capture its mtime so we can confirm it was created AFTER this run's start.
    chk = _ssh(f'[ -s "{remote_gz}" ] && stat -c %Y "{remote_gz}" || echo ""')
    gz_mtime_line = chk.stdout.strip().splitlines()[-1].strip() if chk.stdout.strip() else ""
    if chk.returncode != 0 or not gz_mtime_line:
        finish(False, "REMOTE_FILE_EMPTY", f"{remote_gz} missing or empty after compression")
    try:
        gz_mtime_epoch = float(gz_mtime_line)
    except ValueError:
        gz_mtime_epoch = None

    # 2b) FRESHNESS GUARD on the NEWLY-CREATED .gz: when a run-start is known,
    #     confirm the archive we are about to download was created AFTER the run's
    #     log-start time. Because we ALWAYS recompress above, the .gz mtime is
    #     "now" for a genuine fresh trace; a .gz mtime predating run_start - skew
    #     means the underlying raw .log is stale (gzip stamps the current time, so
    #     a stale result here indicates a clock/stale-source problem) and we refuse
    #     to download it rather than analyze the wrong session.
    if run_start is not None:
        threshold = run_start - _FRESHNESS_SKEW_SECONDS
        if gz_mtime_epoch is not None and gz_mtime_epoch < threshold:
            finish(False, "REMOTE_FILE_NOT_FOUND",
                   f"Freshly-created {remote_gz} has mtime "
                   f"{datetime.datetime.fromtimestamp(gz_mtime_epoch).isoformat()} which predates "
                   f"run start {datetime.datetime.fromtimestamp(run_start).isoformat()} "
                   f"(skew {_FRESHNESS_SKEW_SECONDS}s). No fresh trace for this run — re-collect.")

    # 3) Download the .gz.
    try:
        dl = _scp(remote_gz, local_gz_abs)
    except subprocess.TimeoutExpired:
        finish(False, "DOWNLOAD_TIMEOUT", "scp download timed out", exit_code=None)
    if dl.returncode != 0:
        finish(False, "DOWNLOAD_INTERRUPTED", dl.stderr.strip() or "scp failed", exit_code=dl.returncode)
    if not (os.path.exists(local_gz_abs) and os.path.getsize(local_gz_abs) > 0):
        finish(False, "DOWNLOAD_INTERRUPTED", "downloaded .gz missing or empty")
    record["download_completed"] = True

    # 4) Decompress locally.
    try:
        with gzip.open(local_gz_abs, "rb") as f_in, open(local_abs, "wb") as f_out:
            shutil.copyfileobj(f_in, f_out)
    except (OSError, EOFError, gzip.BadGzipFile) as exc:
        finish(False, "DECOMPRESSION_FAILURE", f"local gunzip failed: {exc}")
    record["decompression_succeeded"] = True

    # 5) Verify the local decompressed file.
    if not os.path.exists(local_abs):
        finish(False, "LOCAL_FILE_MISSING", f"decompressed file not found: {local_file}")
    record["local_file_exists"] = True
    if os.path.getsize(local_abs) == 0:
        finish(False, "LOCAL_FILE_EMPTY", f"decompressed file is empty: {local_file}")
    record["local_file_non_empty"] = True

    # cleanup the intermediate .gz (best effort)
    try:
        os.remove(local_gz_abs)
    except OSError:
        pass

    record["stdout"] = f"downloaded {remote_gz} -> {local_file} ({os.path.getsize(local_abs)} bytes)"
    finish(True, exit_code=0)


if __name__ == "__main__":
    main()
