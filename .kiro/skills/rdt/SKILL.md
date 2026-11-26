---
name: rdt-phone-operations
description: Remote Desktop and UE/phone operations via ADB. Use when attaching UE, toggling airplane mode, running iPerf3 traffic, or deploying PowerShell scripts to the RDT.
---

# RDT & Phone Operations

## Two-Script Pattern (MANDATORY)

Always use TWO separate PS1 scripts. NEVER combine airplane toggle + traffic in one script.

### Script A — Attach (deploy first, wait for completion)

```powershell
$adb_cmd = "C:\platform-tools\adb.exe"
$deviceId = "$DEVICE_ID"   # ← from mission.env
& $adb_cmd -s $deviceId shell am force-stop com.termux
Start-Sleep -Seconds 2
& $adb_cmd -s $deviceId shell svc wifi disable
Start-Sleep -Seconds 2
& $adb_cmd -s $deviceId shell cmd connectivity airplane-mode enable
Start-Sleep -Seconds 5
& $adb_cmd -s $deviceId shell cmd connectivity airplane-mode disable
Start-Sleep -Seconds 2
& $adb_cmd -s $deviceId shell svc wifi disable
Start-Sleep -Seconds 25
```

### Script B — Traffic (deploy AFTER Script A finishes)

```powershell
$adb_cmd = "C:\platform-tools\adb.exe"
$deviceId = "$DEVICE_ID"   # ← from mission.env
& $adb_cmd -s $deviceId shell svc wifi disable
Start-Sleep -Seconds 2
& $adb_cmd -s $deviceId shell am force-stop com.osp.app.signin
Start-Sleep -Seconds 2
& $adb_cmd -s $deviceId shell am force-stop com.termux
Start-Sleep -Seconds 2
# Dismiss any open notification shade / dialog BEFORE launching Termux, so the
# shade cannot swallow the subsequent `input text` (observed focus-loss cause).
& $adb_cmd -s $deviceId shell input keyevent 4    # BACK — closes an open shade
Start-Sleep -Milliseconds 500
& $adb_cmd -s $deviceId shell input keyevent 3    # HOME — ensures shade is down
Start-Sleep -Milliseconds 500
& $adb_cmd -s $deviceId shell am start -n com.termux/.app.TermuxActivity
Start-Sleep -Seconds 16
# Grab input focus with a double-tap on the terminal body (established working
# coordinate; see Termux Typing Rules). Without this, typing lands nowhere.
& $adb_cmd -s $deviceId shell input tap 540 950
Start-Sleep -Milliseconds 800
& $adb_cmd -s $deviceId shell input tap 540 950
Start-Sleep -Milliseconds 800
# Clean prompt
& $adb_cmd -s $deviceId shell input text "clear"
Start-Sleep -Milliseconds 500
& $adb_cmd -s $deviceId shell input keyevent 66
Start-Sleep -Seconds 2
# Then type the WHOLE iPerf3 command in ONE input text call (see Termux Typing
# Rules below) — never word-by-word.
```

### Why Two Scripts

Combining them causes Termux input text commands to fail — the UE is still finalizing RRC setup or a notification steals focus from Termux. Separating ensures a stable cellular connection before Termux opens.

## Timing Rules (MANDATORY)

- After deploying Script A: wait **45 seconds** before proceeding
- After deploying Script B: wait **30 seconds** — do NOT check if iPerf is running
- Do NOT add retry logic — just wait and proceed
- **SPEED IS CRITICAL** between log start and log stop — minimize delays

## Termux Typing Rules

Type the WHOLE command in ONE `input text` call, encoding spaces as `%s`
(Android `input text` treats `%s` as a space). Do NOT type word-by-word — the
per-word approach has been observed to silently DROP a flag (e.g. `-p`), which
sends iperf3 to the wrong/default port. One call cannot drop a flag:

```powershell
# Secure focus first (double-tap the terminal body), then type in ONE call:
& $adb_cmd -s $deviceId shell input tap 540 950
Start-Sleep -Milliseconds 800
& $adb_cmd -s $deviceId shell input tap 540 950
Start-Sleep -Milliseconds 800
& $adb_cmd -s $deviceId shell input text "iperf3%s-c%s$IPERF_SERVER%s-p%s$IPERF_PORT%s-t%s$IPERF_DURATION%s-i%s1%s-R"
Start-Sleep -Milliseconds 800
& $adb_cmd -s $deviceId shell input keyevent 66   # Enter — execute
```

- `%s` inside the single `input text` string = Space (between words/flags)
- `keyevent 66` = Enter (to execute)
- Wait 16 seconds after opening Termux before typing
- Type `clear` + Enter + wait 2s before the actual command
- `540 950` is the established working tap coordinate for this UE; reuse it
  rather than inventing a new one.

## Deployment

```bash
# Connection info from mission.env: RDT_HOST, RDT_USER, RDT_PASSWORD
python3 skills/run_on_rdt.py $RDT_HOST $RDT_USER $RDT_PASSWORD <local_ps1_file>
```

`run_on_rdt.py` remains the tool for deploying PS1 scripts (Script A / Script B).

## Recording Skill Steps Into The Sub-Loop (MANDATORY)

RDT/UE/log-collection skill steps (`start_log.py`, `stop_log.py`, `download_log.py`,
`run_on_rdt.py`) are NOT moshell MO commands and touch NO MOs. Do **NOT** route them
through `subloop_driver.py` / the moshell Command Security Validator (C2) — the C2
allowlist only knows moshell verbs, so a skill script is rejected as an unknown verb.
Do **NOT** hand-write history records or invent an `APPROVED` security status for them.

Instead, record each skill step through the authorized recorder, **with `--strict`**, so
only recognized skill scripts can use the `rdt_log` channel and the record is honest
(`security.status = NOT_APPLICABLE`, meaning moshell C2 does not apply — not approved):

```bash
# After the skill step runs, capture its stdout to a file, then record it.
python3 scaffold/validation/record_rdt_step.py <iteration> <sequence> <milestone> <intent> \
    --command "stop_log.py $NODE_IP" \
    --observation "Existing log session stopped" \
    --exec-out /tmp/stepN.out --exit $rc \
    --strict
```

- Allocate `<sequence>` with `python3 scaffold/validation/subloop_driver.py --next-seq <iteration>`
  so a corrected retry takes the NEXT number; never reuse or delete a prior sequence.
- `--strict` REFUSES an unrecognized command (exit 3, nothing recorded) — an arbitrary
  command can never be laundered onto the `rdt_log` channel.
- History is append-only: the recorder only ever appends. Never rewrite the JSONL.

## Quick UE State Reads

For quick device-state checks (getprop, dumpsys, ping, ps, etc.), use
`skills/adb_read.py` instead of an ad-hoc inline `sshpass … adb shell …`. It
runs `adb start-server` and the device-scoped read in ONE SSH session (which
avoids the daemon-churn / "cannot connect to daemon" seen with separate
sessions), never issues `kill-server`/`taskkill` (safe on a shared ADB server),
retries at most once non-destructively, and exits nonzero if the read fails.

```bash
# Connection info from mission.env: RDT_HOST, RDT_USER, RDT_PASSWORD, DEVICE_ID
python3 skills/adb_read.py $RDT_HOST $RDT_USER $RDT_PASSWORD $DEVICE_ID "getprop gsm.network.type"
```

Keep using `run_on_rdt.py` for PS1 deploys; `adb_read.py` is only for reads.

## Pre-Deploy Check

Before deploying a new script, verify previous task isn't still running:
```powershell
Get-ScheduledTask -TaskName RunPS1Script | Select-Object State
```
If "Running", wait or stop it first.

## Critical Don'ts

- Do NOT use `adb shell /data/data/com.termux/files/usr/bin/iperf3` — fails (sandbox)
- Do NOT use `run-as com.termux` — package not debuggable
- Do NOT use `am broadcast -a android.intent.action.AIRPLANE_MODE` — SecurityException
- Do NOT re-deploy while previous task is Running
- Do NOT check if iPerf is running after deploying Script B — just wait and move on

## Critical Do's

- ALWAYS force-stop `com.osp.app.signin` before opening Termux (Samsung popup steals focus)
- ALWAYS disable WiFi immediately after airplane-mode disable (within 1-2s)
- ALWAYS use iPerf3 reverse mode for DL traffic: `iperf3 -c $IPERF_SERVER -p $IPERF_PORT -t 240 -i 1 -R`

## Live Traffic Monitoring (during the 240s window)

> Lesson EP-2026-RDT-LIVE-TRAFFIC-MONITORING. This does NOT contradict "don't
> check iPerf right after deploying Script B": that rule is about the ~30s
> startup (don't poll while Termux is still grabbing focus / typing). Once
> traffic is established, verify it LIVE instead of trusting only a post-run
> screencap.

Run these as read-only `adb` commands FROM the RDT shell (they do not touch
Termux input/focus), SPARSELY — a handful of checks across the 240s, never a
tight loop:

- iperf3 liveness (proves this run is really sending, not stale scrollback):
  `adb -s $DEVICE_ID shell ps -A | findstr iperf`   (Windows RDT uses findstr)
- live CA / serving-cell state (record the RAW observed value — do NOT judge it):
  `adb -s $DEVICE_ID shell dumpsys telephony.registry | findstr /i "isUsingCarrierAggregation mNrArfcn"`
- freshness (device clock must match wall-clock; cross-check the screencap's
  status-bar clock and the node trace's UTC timestamps):
  `adb -s $DEVICE_ID shell date`

Why: a single post-run screencap cannot prove traffic flowed THIS run; stale
terminal scrollback can fake an "iperf Done" summary. Live checks detect a failed
traffic start early and give in-window execution evidence. KEEP collecting all of
this (including the CA/serving-cell read) — detection is NOT reduced. But RECORD it
as a raw observation only; the Coder NEVER concludes whether the feature under test
behaved correctly. This is a general rule for every feature: quote the observed
value (e.g. "<observed metric> = <value>") but do NOT turn it into a verdict such as
"the feature is working / not working" or "PASS/FAIL". Whatever the feature (CA,
barring, mobility, reselection, throughput, …), the verdict belongs to the Analyzer
from the trace, not here. Still capture the final iPerf3 summary at the end for the
average bitrate (recorded as an observation, not a feature verdict).
