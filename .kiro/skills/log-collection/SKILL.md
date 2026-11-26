---
name: log-collection
description: Start and stop moshell trace/log collection on Ericsson nodes. Use when the test plan requires log collection before/after traffic.
---

# Log Collection

## Usage

```bash
# ALWAYS stop first to release file handles, then start
python3 skills/stop_log.py $NODE_IP
python3 skills/start_log.py $NODE_IP $NODE_TYPE $MISSION_DIR   # NODE_TYPE: CRGNB | MSRBS

# Stop after test
python3 skills/stop_log.py $NODE_IP

# ANALYZER ONLY — after traffic + stop_log: download and decompress the trace.
# gzip (on the moshell server) -> scp download -> gunzip (locally)
python3 skills/download_log.py <remote_log_name_or_pattern> $MISSION_DIR [iteration] [--run-start <epoch>]
# The node names each trace with a per-run timestamp, so the name in feature.md is
# a PATTERN (contains an $(date ...) segment). Pass the pattern straight through;
# download_log.py resolves it on the server (ls -1t, newest match) and downloads
# the concrete file. Example pattern:
#   LOG_TRACE_01_${NODE_GNB_ID}_CGNB_PLDL05_*_RAC_TEST12_10.log
#   (the exact trace file name is defined in feature.md's "Analysis Log File")
# --run-start <epoch>: OPTIONAL override of the freshness guard's reference time.
#   Normally UNNEEDED — start_log.py writes results/log-run-start.json and
#   download_log.py reads it automatically, rejecting a resolved file older than
#   run_start-120s (REMOTE_FILE_NOT_FOUND) so "newest match" can never pick a
#   prior run's trace. Pass --run-start only to override that marker.
```

All variables ($NODE_IP, $NODE_TYPE, $MISSION_DIR) come from the active mission's `mission.env`.

## What It Does

### start_log.py
1. Reads log commands from `$MISSION_DIR/CRGNB_Log.txt` or `$MISSION_DIR/MSRBS_Log.txt`
2. Connects to the node via moshell
3. Executes `mon-` to clear existing monitors
4. Executes each log command from the file
5. Writes `results/log-run-start.json` (a `run_start_epoch` marker) at the moment
   the trace is launched — when a `$MISSION_DIR` is given. `download_log.py` reads
   this automatically to enforce trace freshness (see below), so the Analyzer does
   NOT need to capture or pass the run-start epoch by hand.

If `$MISSION_DIR` is omitted, falls back to the script's own directory.

### stop_log.py
1. Connects to the node via moshell
2. Executes `mon-` to stop all active monitors/traces

### download_log.py (Analyzer boundary — gzip → download → unzip)
Downloads the node trace log named in `feature.md` from the moshell server and
decompresses it locally for analysis. The name in `feature.md` is a PATTERN with
a per-run `$(date ...)` timestamp segment; the script resolves it to the concrete
file on the server (newest match) before downloading. Runs the chain:
1. SSH probe — connect to `$MOSHELL_HOST`, resolve the pattern with
   `ls -1t <pattern> <pattern>.gz` and take the NEWEST matching trace (for an
   exact name this is just that file / its `.gz`)
1b. FRESHNESS GUARD (automatic via `results/log-run-start.json`, or override with
   `--run-start <epoch>`) — reject the resolved file if its embedded `$(date ...)`
   timestamp OR server mtime predates `run_start - 120s`, as `REMOTE_FILE_NOT_FOUND`
   with no download. This HARD-ENFORCES defense #1 below: "newest match" can never
   resolve to a prior run.
2. `gzip -kf <resolved>` on the server (skipped if a `.gz` already exists; keeps the raw file)
3. `scp` the `.gz` to `$MISSION_DIR/results/`
4. `gunzip` locally to `results/<resolved>` and verify it exists + is non-empty
5. Remove the intermediate `.gz`

The resolved concrete filename is written back into the download record
(`remote_file` / `local_file`), so every downstream component references the real
timestamped name rather than re-deriving it from the pattern.

It is a **Graceful-Failure boundary**: a failure at any step is captured as
structured evidence, never a crash. The script
- prints `LOG_DOWNLOAD_SUCCESS=True|False` on stdout, and
- writes `results/log-download-attempt_<iteration>.json` conforming to
  `validation/log-download-attempt-schema.json` (validate with
  `validation/validate_log_download.py --output results/log-download-attempt_<iteration>.json`).

Exit code = execution health; the `success` field / marker = business outcome.
Routing is derived from both, never from exit code alone.

## Rules (MANDATORY)

- **Always stop before starting** — If an old moshell session still holds the file handle, the `>` redirect in `start_log.py` cannot overwrite the file
- **Do NOT delete old log files manually** — the `>` redirect handles overwrite automatically
- **Start log BEFORE UE traffic** — wait 2 minutes between log start and traffic start
- **Stop log AFTER traffic stops**

## Log Command Files

| Node Type | File |
|-----------|------|
| CRGNB | `$MISSION_DIR/CRGNB_Log.txt` |
| MSRBS | `$MISSION_DIR/MSRBS_Log.txt` |

## Log-Collection Profiles (MANDATORY — source the `## Logging Sequence` of feature.md)

Log-collection ordering is **reusable, cross-feature procedural knowledge** that a
feature document does NOT contain. It is owned HERE, not in any one `feature.md`.
The machine-readable source of truth is
`scaffold/validation/log-collection-profiles.json` (the Feature Author renders the
selected profile into `feature.md`'s `## Logging Sequence`, and
`validate_feature_author.py` enforces the match — the `[logging]` gate).

The profile is selected per mission by `LOG_PROFILE` in `mission.env`
(default `RCA_CALL_FLOW`). Two profiles exist:

### `RCA_CALL_FLOW` (default — most test cases)
Full attach + traffic window trace, used whenever the trace must capture the whole
call flow (signalling / mobility / SCell-selection, etc.). Mandatory ordering:

1. stop any existing log session
2. set UE airplane mode ON
3. start the moshell trace log
4. set UE airplane mode OFF (UE re-attaches)
5. run the DL traffic
6. stop the log

The trace must be running **across the whole attach + traffic window** so the
decision under test is captured.

### `THROUGHPUT_SHORT` (throughput / Tput tests)
Start the trace BEFORE the UE attaches so attach and traffic startup are captured,
then stop the trace shortly after the traffic stabilizes — a short window to
**keep the log size manageable**. PM-counter sampling and the DL traffic continue
independently after the log stops. Ordering:

1. stop any existing log session
2. start the moshell trace log (via `start_log.py` with the supplied mask) — **before the UE attaches**
3. wait for trace initialization to complete (let `start_log.py` finish arming the mask before attaching)
4. set UE airplane mode ON
5. set UE airplane mode OFF (UE attaches)
6. start the DL traffic and the PM-counter sampling
7. wait for the traffic to stabilize — **approximately 30 seconds after traffic start**
8. stop the log (`stop_log.py`)
9. keep the DL traffic and PM-counter sampling running until the configured PM measurement duration is complete (they **continue** independently of the trace)

The trace is running before attach so the attach and traffic startup are
captured; the PM-counter sampling is the throughput evidence and runs for the full
configured measurement duration, independent of the short trace window.

> To add or change a profile, edit `log-collection-profiles.json` (and mirror the
> prose here). The Feature Author and its gate both read the JSON, so a new
> profile is picked up with no code change.

## Hard-maximum trace window — trace-stop watchdog (optional, profile-driven)

A profile MAY define an optional `max_trace_seconds_after_traffic` (seconds). When
present, trace collection must stop no later than that many seconds after ACTUAL
DL traffic start (T0) — a hard maximum to keep trace files processable. It is set
ONLY on `THROUGHPUT_SHORT` (=30); profiles without the key are unchanged.

Enforcement is NOT the Coder hand-timing `stop_log.py`. It is armed AUTOMATICALLY
as part of the traffic-launch step and owned by a background process:

```bash
# Arm as part of launching Script B. The launcher AUTO-resolves the profile
# maximum and the trace filename glob from mission/profile context; no number is
# passed by hand. Arms only if the selected profile defines a maximum.
python3 skills/run_on_rdt.py $RDT_HOST $RDT_USER $RDT_PASSWORD scriptB_traffic.ps1 \
  --arm-trace-watchdog --mission-dir "$MISSION_DIR" --node-ip $NODE_IP \
  --device-id $DEVICE_ID \
  --carrier-file results/pm_samples/<pcell>.jsonl \
  --carrier-file results/pm_samples/<scell>.jsonl
```

`skills/trace_window_policy.py` resolves, from existing metadata:
- the profile maximum (via `evidence_profiles.get_profile` over the plan's
  effective profile / `mission.env` LOG_PROFILE) — `None` => watchdog not armed;
- the trace filename glob, DERIVED from the mission log mask
  (`<mission>/<NODE_TYPE>_Log.txt`, the `> <file> &` redirect target with runtime
  tokens normalized to `*`) — never a hardcoded feature-specific name.

`skills/trace_stop_watchdog.py`:
- anchors T0 to the most reliable available actual-traffic-start signal — iperf3
  process elapsed time (`ps -o etimes`) first, else a CONSERVATIVE PM-counter
  first-advance (first increase MINUS one sampling interval), else a BOUNDED
  fallback to the traffic-LAUNCH timestamp (launch precedes real start, so the
  deadline fires no later than true_T0+max; flagged `t0_verified=false`). It never
  leaves the trace running indefinitely on a missing signal;
- issues the stop via the EXISTING `stop_log.py` once, at `T0 + max − lead`;
- stops ONLY the trace screen session — PM sampling and iperf continue;
- confirms SSH-RETURN-CODE-AWARE: distinguishes STOPPED / RUNNING / UNKNOWN; an
  SSH failure or empty output from a FAILED command is NEVER read as success;
- writes `results/trace-stop-watchdog.json` and reports `deadline_violation` /
  `STOP_FAILED` / `STOP_UNCONFIRMED` / `NO_TRAFFIC_START_SIGNAL` explicitly.

Same mechanism for normal execution and RE_EXECUTE (no iteration-specific branch).
Profiles without a maximum are untouched (no watchdog armed).

This enforces the maximum to the extent `stop_log.py` supports; it does not claim
a strict mathematical guarantee (T0 detection lag and moshell stop latency remain,
handled by the conservative lead + explicit violation reporting).



## Integration with Test Workflow

```
# Coder scope (ends at stop_log):
1. stop_log.py (clear any existing)
2. start_log.py (begin trace)
3. Wait 2 minutes
4. Deploy Script A (UE attach)
5. Wait 45s
6. Deploy Script B (traffic)
7. Wait for traffic duration (e.g., 240s)
8. stop_log.py (end trace)

# Analyzer scope (download + analyze — NOT the Coder):
9. download_log.py <remote_log_pattern> $MISSION_DIR <iteration>
   # <remote_log_pattern> is the timestamped PATTERN from feature.md's
   # "Analysis Log File"; download_log.py resolves it to the newest match on the
   # server. gzip on server -> scp -> gunzip into results/; writes
   # results/log-download-attempt_<iteration>.json (graceful-failure record whose
   # remote_file/local_file carry the RESOLVED concrete filename).
10. Analyze the decompressed results/<resolved_log_name> against the PASS/FAIL
    criteria in feature.md. Use the resolved name from the download record (or the
    newest results/ match), NOT the raw pattern.
```

> Scope boundary: the Coder stops at step 8 (trace stop). Downloading and
> analyzing the log (steps 9–10) is the Analyzer's job.

## Stale / Mismatched Trace (MANDATORY — never analyze the wrong trace)

> Lesson EP-2026-LOG-STALE-TRACE-MISMATCH. The trace name now carries a per-run
> `$(date ...)` timestamp, so each run writes a DISTINCT file and the old
> "reused-name `.gz` shadows the fresh `.log`" failure no longer applies — a fresh
> run cannot overwrite or be shadowed by a prior run's file. The NEW risk is
> resolution: `download_log.py` resolves the feature.md pattern to the NEWEST
> match. If the current run failed to write a fresh trace, "newest match" can
> silently resolve to a PREVIOUS run's timestamped file, and the Analyzer then
> parses a different session's events as if they were this run's — the same
> silent, dangerous false result by a different path.

Three defenses, all required:

1. CONFIRM A FRESH FILE EXISTS (before download) — ENFORCED AUTOMATICALLY:
   `start_log.py` records this run's trace-start epoch in
   `results/log-run-start.json`, and `download_log.py` reads it with no extra
   flag. It rejects a resolved file whose embedded timestamp OR server mtime
   predates `run_start - 120s` as `REMOTE_FILE_NOT_FOUND` (no download), so a
   prior run's trace can never be analyzed by mistake. (Pass `--run-start <epoch>`
   only to override the marker.) You can also eyeball it manually:
   `ssh <MOSHELL_HOST> "ls -1t --time-style=full-iso /home/<user>/<LOG_PATTERN>"`
   — the newest match's `_YYYYMMDD_HHMMSS_` segment AND its mtime must both fall
   inside the run window. If the newest match predates this run, STOP — the fresh
   trace was never written; re-collect. Do NOT delete older timestamped files to
   "force" a match.

2. VERIFY FRESHNESS at collection: confirm the resolved server file's mtime is
   inside the run window AND a moshell process holds it open:
   `ls -la --time-style=full-iso /home/<user>/<RESOLVED_LOG_NAME>`  (mtime ≈ now)
   `ls -l /proc/<moshell_pid>/fd | grep <RESOLVED_LOG_NAME>`        (open for write)

3. VERIFY ALIGNMENT after download (Analyzer, before trusting any evidence): the
   node trace clock is UTC and is ACCURATE (a gNB cannot run with a wrong clock).
   Convert it to the run's local wall-clock (CDT = UTC−5) and confirm the trace's
   internal timestamp window ENCLOSES the traffic window:
   `grep -aoE "^\[20..-..-.. [0-9:.]+\]" <LOG> | head -1`  (first)
   `grep -aoE "^\[20..-..-.. [0-9:.]+\]" <LOG> | tail -1`  (last)
   If the window does NOT map to the run's wall-clock, STOP and re-collect — do
   NOT analyze the mismatched trace, and do NOT reinterpret the offset away.
