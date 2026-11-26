# Team Memory (Lessons Learned)

> Read this file ONCE at the start of every session. Do not re-read mid-session.
>
> **Rules:** Keep this file under 200 lines (~3,000 tokens). When adding new entries would exceed the limit, remove the oldest entries to make room.

## ⚠️ HIGHEST PRIORITY — NEVER IGNORE ⚠️

- **CODER: DETECT AND RECORD EVERYTHING, BUT JUDGE NOTHING (every feature).** Keep ALL detection/evidence the plan and skills call for (screencaps, process liveness, device clock, any live UE/node state reads, MO before/after) — do NOT reduce detection. But the Coder NEVER draws a FEATURE verdict from it. Record execution facts + raw observations only: the action ran (+exit status), the step's own success criterion (e.g. traffic process alive in-window; an attribute read back as set), and quoted observed values ("<metric> = <value observed>"). NEVER write "<feature> is working/not working", "the expected behaviour did/did not happen", or "PASS/FAIL". Report what you SAW and what you DID, not what it PROVES — the Analyzer decides the verdict from the trace. This rule is feature-independent; any specific MO/metric/feature named in the docs is only an example.
- **After deploying Script B, DO NOT check if iPerf is running. DO NOT create retry scripts. DO NOT waste time verifying.** Just wait 55s and move on to the next step. The traffic test is time-bounded (240s). Every second wasted on checks/retries is a second lost from the test window. If you spend 3 minutes on retry logic, the traffic may already be finished by the time you stop the log.
- **SPEED IS CRITICAL.** Between "start log" and "stop log", minimize all delays. Do not add unnecessary verification steps. Trust the scripts and move forward.

## ⚠️ MANDATORY RULES — READ AND FOLLOW EVERY RUN (incl. fresh calls) ⚠️

- **NEVER drop a requirement from the test plan.** Every condition stated in `feature.md`'s testing method is MANDATORY and must appear in the plan AND be executed. Violated example: feature says "PCell = HIGHER transmit power, SCell = LOWER transmit power on a different frequency." The power difference is a REQUIREMENT, not optional flavor. When rewriting/correcting a plan (e.g. after changing cells), carry EVERY original requirement forward. Re-read `feature.md` after any plan edit and diff it against the plan. Dropping a requirement = wrong test plan = failed run.
- **ALWAYS assume LIVE network access is available and USE it.** Do NOT fabricate, simulate, or "assume no connectivity." The moshell server (plink.exe -batch) and the RDT (sshpass ssh) ARE reachable. The whole job is to drive the REAL node and REAL UE. If a command seems to fail, debug the command — never fall back to synthetic/example data to "complete" the workflow. Example envelopes in `validation/*.example.json` are STRUCTURE references ONLY, never a substitute for real execution.
- **Cell selection order (MANDATORY): identify frequency FIRST, then pick, then fall back, troubleshoot LAST.** Before picking a PCell/SCell pair: (1) read `ssbFrequency` (NOT the `_10/_11` name suffix — that is NOT a reliable frequency indicator) AND `configuredMaxTxPower` for ALL NRCellDU/NRSectorCarrier up front; (2) CA REQUIRES the SCell on a DIFFERENT ssbFrequency than the PCell — never pick a same-frequency cell; (3) prefer a candidate backed by an already-ENABLED NRSectorCarrier (clean bring-up); (4) if a chosen cell is unhealthy (DEPENDENCY_FAILED etc.), DO NOT troubleshoot — immediately pick the NEXT different-frequency candidate; (5) ONLY when ALL valid different-frequency candidates fail do you troubleshoot, and if still blocked, fail the run → ticket generation. Map cells bottom-up once: NRCellDU → ssbFrequency → nRSectorCarrierRef → carrier admin/oper state.

## Lessons From Live Runs (DO NOT REPEAT)

0. **STALE SCROLLBACK TRAP — a screenshot of "iperf Done / 1.07 Gbits/sec" does NOT prove THIS run sent traffic (repeated self-deception, 2026-10-09).** Repeated failure mode: Script B's typing/focus failed, NO fresh traffic ran, yet a post-run screencap showed a complete iperf3 summary — because Termux keeps the PREVIOUS run's output in scrollback. Reading that stale text and declaring "traffic ran" is WRONG and has happened many times. TELLS that it is stale/failed, not success: (a) the first screencap shows the quick-settings SHADE open or a clean/`Welcome to Termux` prompt — in an unattended run nobody opens the shade, so Termux never had focus; (b) the status-bar CLOCK in the screenshot is far older than the real wall-clock time (e.g. shows 4:35 when it is 19:16) → the summary is from hours ago. MANDATORY reliable verification (freshness, not just content):
   - Before launching, in Script B type a UNIQUE marker then clear: `echo RUN_<epoch>` + Enter, so this run's output is identifiable and old scrollback cannot be mistaken for it.
   - Confirm the iperf3 PROCESS is actually alive on the UE DURING the window: `adb -s <dev> shell ps -A | findstr iperf` (Windows RDT uses `findstr`, NOT `grep`). No process + no in-progress interval lines = FAILED, re-run the traffic step.
   - Require the summary's interval lines to span a window that STARTED inside our run, and cross-check the device clock (`adb shell date`) against the screenshot's status-bar time. A terminal that shows `iperf Done` with NO currently-running process and an OLD clock = stale = FAILURE.
   - An open shade, a clean prompt, or only old scrollback = TRAFFIC FAILED. Never report PASS off a single stale screencap. (Speed rule still holds: don't POLL during the 240s window; do this verification AFTER stop_log.)

1. **RDT host key / SSH access (unblocks the first RDT connection):** `plink.exe -batch` ABORTS on an uncached RDT host key ("Cannot confirm a host key in batch mode") and will stall the run. For the RDT, use OpenSSH instead: `sshpass -p "$RDT_PASSWORD" ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 "$RDT_USER@$RDT_HOST" "<cmd>"`. (`run_on_rdt.py` already uses `ssh -o StrictHostKeyChecking=no`.) Keep plink only for the moshell server. Do NOT get stuck retrying plink on the RDT.
2. **ALWAYS verify traffic actually ran — capture the iPerf3 result (not optional):** No traffic → no demand → the trace is meaningless regardless of config, so the traffic step MUST be shown to have executed. After the run, capture the iPerf3 summary and record the observed bitrate (e.g. ~1.1–1.4 Gbit/s DL is typical here) as a raw observation — do NOT interpret it as a feature verdict (single-carrier vs. aggregated is the Analyzer's call from the trace). Capture method that works: `adb -s <dev> shell screencap -p /sdcard/termux_iperf.png`, pull to RDT (`adb pull`), then scp RDT→local, then read the PNG. The `> /sdcard/iperf_res.txt` redirect FAILS (Termux lacks shared-storage write unless `termux-setup-storage` was run) — do not rely on it.
3. **iPerf flag typing pitfall (the real "no traffic" cause):** When typing the iPerf command, type each flag as its own `input text "-c"` (quotes preserve the dash). NEVER prefix with `%` — an inline shell loop that sends `input text %-c` delivers a LITERAL `%`, so iperf3 sees `%-c` and dies with "parameter error - must either be a client (-c) or server (-s)" and NO traffic runs. The PS1 two-script pattern (quoted flags) is correct; the mistake came from an ad-hoc inline-bash attempt. A healthy run means the STEP executed and a bitrate appeared (record it as an observation); do NOT interpret the bitrate magnitude as single-carrier vs. aggregated — that feature verdict is the Analyzer's, from the trace.
4. **Termux typing landed NOWHERE — focus must be grabbed with a TAP (CONFIRMED FIX, traffic flowed 2026-10-03):** Opening Termux via `am start` is NOT enough to give it input focus. First symptom: a screencap shows the pristine "Welcome to Termux!" banner with an empty `~ $` prompt and ZERO typed characters — every `input text` went to the void. The UE was fully healthy (airplane off, rmnet_data0 UP, 5G, `ping 10.238.88.6` 0% loss, port 8112 correct) — it was PURELY a focus problem, not connectivity/port. FIX THAT WORKED: before typing, tap the terminal body TWICE — `input tap 540 950` → `Sleep 800ms` → `input tap 540 950` → `Sleep 800ms` — to secure input focus, THEN type the WHOLE command in ONE `input text` call with `%s` for spaces (`iperf3%s-c%s10.238.88.6%s-p%s8112%s-t%s240%s-i%s1%s-R`) + `keyevent 66`. The double-tap (not just one) is what reliably grabs focus. Build the taps INTO Script B right before the typing block; also keep them available as a standalone retype pass if a mid-run screencap shows the prompt is still clean. Without the tap, both word-by-word and single-string typing fail silently.
5. **Word-by-word typing silently DROPS a flag → use ONE `input text` with `%s` spaces (confirmed 2026-10-03):** Even with focus and 500ms sleeps, the per-word approach dropped the `-p` flag — the shell received `iperf3 -c 10.238.88.6  8112 -t 240 -i 1 -R` (missing `-p`), so iperf3 used DEFAULT port 5201 and died "unable to connect to server ... Connection refused". ROBUST FIX: type the ENTIRE command in a SINGLE call with `%s` encoding spaces (Android `input text` treats `%s` as space): `input text "iperf3%s-c%s10.238.88.6%s-p%s8113%s-t%s240%s-i%s1%s-R"` then `keyevent 66`. No flag can be dropped this way. "Connection refused" with the CORRECT command = WRONG PORT, not a typing fault: verify the live iPerf port (8112 failed; 8113/8115 are the real listeners on 10.238.88.6) and `adb shell ping -c 2 <server>` to prove the data path before blaming typing.

## Log File Overwrite (MANDATORY)

- **Always stop any existing log session BEFORE starting a new one.** Run `stop_log.py` first, then `start_log.py`. If an old moshell session still holds the file handle, the `>` redirect in `start_log.py` cannot overwrite the file.
- The `start_log.py` script uses `>` redirect (`l $moncommand > LOG_TRACE_01_$nodename_RAC_TEST12_10.log &`) which automatically overwrites the existing log file — but only if no other session is writing to it.
- Do NOT delete old log files manually.

## Moshell Script Design (MANDATORY)

- **One attribute per `get`/`set` command.** Do NOT combine multiple attributes in a single get/set line.
- **One objective per .mos script.** Get one value, evaluate it, then write the next script for the next action.
- Do NOT batch all reads into one big script. Do NOT pre-write scripts for steps you haven't reached yet.
- Pattern: write .mos → execute → read output → decide next action → write next .mos.
- For NRCellDU with long names, use regex: `get NRCellDU=.*0002_10 cellBarred` (the `.*` prefix is required because plain names return 0 MOs on CRGNB).

## One Action Per Script — ALL Script Types (MANDATORY)

- **Never combine multiple test steps into a single Python script.** Each action (deploy RDT script, start log, stop log, poll for file, wait, run moshell command) must be its own separate invocation.
- Execute one action → read the output → evaluate → then decide and write the next action.
- Do NOT create "orchestrator" scripts that chain SSH calls, RDT deployments, log start/stop, and waits together. Each must be a standalone step with visible output between them.
- This extends the `.mos` one-objective rule to ALL scripts (Python, PowerShell, bash).

## RDT / Phone Commands (Critical) — TWO-SCRIPT PATTERN (MANDATORY)

**Always use TWO separate PS1 scripts. Do NOT combine airplane toggle + traffic in one script.**

**Script A — Attach (deploy first, wait for completion):**
```powershell
$adb_cmd = "C:\platform-tools\adb.exe"
$deviceId = "RFCX11BXS9X"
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

**Script B — Traffic (deploy AFTER Script A finishes):**
```powershell
$adb_cmd = "C:\platform-tools\adb.exe"
$deviceId = "RFCX11BXS9X"
& $adb_cmd -s $deviceId shell svc wifi disable
Start-Sleep -Seconds 2
& $adb_cmd -s $deviceId shell am force-stop com.osp.app.signin
Start-Sleep -Seconds 2
& $adb_cmd -s $deviceId shell am force-stop com.termux
Start-Sleep -Seconds 2
& $adb_cmd -s $deviceId shell am start -n com.termux/.app.TermuxActivity
Start-Sleep -Seconds 16
# Type "clear" + Enter first to ensure clean prompt
& $adb_cmd -s $deviceId shell input text "clear"
Start-Sleep -Seconds 1
& $adb_cmd -s $deviceId shell input keyevent 66
Start-Sleep -Seconds 3
# Then type iPerf3 word-by-word...
```

**Why two scripts:** Combining them in one script causes Termux input text commands to fail — the UE is still finalizing RRC setup or a notification steals focus from Termux. Separating ensures a stable cellular connection before Termux opens.

**Timing (MANDATORY):**
- After deploying Script A, wait at least **45 seconds** before proceeding.
- After deploying Script B, wait at least **30 seconds** for it to finish typing.
- Do **NOT** check if iperf is running — just proceed to the next step after waiting.

- **Do NOT** use `adb shell /data/data/com.termux/files/usr/bin/iperf3` — fails
- **Do NOT** use `am broadcast -a android.intent.action.AIRPLANE_MODE` — SecurityException
- **Termux typing (PREFERRED robust method):** Open Termux, wait **16s**, kill sign-in, then **re-issue `am start` + `input tap 540 950`** (tap the terminal body to grab input focus), type `clear` + Enter + wait 3s, kill sign-in again + tap again, THEN type the WHOLE command in ONE `input text` call using `%s` for spaces (e.g. `input text "iperf3%s-c%s10.238.88.6%s-p%s8113%s-t%s240%s-i%s1%s-R"`) + `keyevent 66`. The single-string method cannot drop a flag; the focus tap stops keystrokes landing in the void. `keyevent 62`=Space, `keyevent 66`=Enter.
- **Termux typing (fallback word-by-word):** If typing word-by-word instead, you MUST still do the focus tap first, and add `Start-Sleep -Milliseconds 500` AFTER every `input text` BEFORE the next `keyevent 62` (space), else characters/flags drop. Pattern: `input text "word"` → `Sleep 500ms` → `keyevent 62` → `Sleep 300ms` → next word.
- **CRITICAL: Before opening Termux, ALWAYS force-stop `com.osp.app.signin`** — Samsung sign-in popup steals focus from Termux, causing all `input text` commands to fail silently. Add `& $adb_cmd -s $deviceId shell am force-stop com.osp.app.signin` + `Start-Sleep -Seconds 2` in Script B before opening Termux.

## iPerf Traffic Start Failure Prevention (CRITICAL)

To prevent iPerf traffic from failing to start, Script B MUST follow these rules:
1. **Every `input text` call MUST be followed by `Start-Sleep -Milliseconds 500`** BEFORE the next `keyevent 62` (space). Without this delay, characters are dropped.
2. **Correct pattern per word:**
   ```
   & $adb_cmd -s $deviceId shell input text "word"
   Start-Sleep -Milliseconds 500
   & $adb_cmd -s $deviceId shell input keyevent 62
   Start-Sleep -Milliseconds 300
   ```
3. **`force-stop com.osp.app.signin` and `force-stop com.termux`** BEFORE `am start` Termux.
4. **Wait 16 seconds** after opening Termux before typing anything. Then type `clear` + Enter + wait 3s to ensure a clean prompt.
5. **TRIPLE force-stop `com.osp.app.signin` (MANDATORY):** The Samsung sign-in popup respawns after being killed. A single force-stop before Termux is NOT enough. You MUST kill it THREE times:
   - Once BEFORE opening Termux (existing rule)
   - Once AFTER the 16-second Termux wait (it relaunches during the wait)
   - Once AFTER `clear` + Enter + 3s wait, right BEFORE typing the iPerf command
   Without the triple-kill, the popup steals focus and all `input text` goes to the sign-in window silently.

If these rules are followed correctly, iPerf will start. Do NOT add retry logic — failures are handled by the workflow iteration loop (Coder → Analyzer → RCA), not within the test plan or scripts.

## Do NOT Deploy Separate Airplane-ON Script Before Script A (CRITICAL)

- **Script A already handles airplane toggle (enable → disable).** Do NOT deploy a separate `airplane_on.ps1` before Script A.
- Deploying a separate script creates a scheduled task conflict — the previous task may still be "Running" when Script A is deployed, causing unreliable execution.
- Correct sequence: stop log → start log → wait 2min → deploy Script A (handles full airplane toggle) → wait 45s → deploy Script B → wait → stop log.

## Moshell Node Operations (CRITICAL)

**`lt all` first** on CRGNB or `get` returns 0 MOs. Always include `lt all` as the first command in `.mos` files. Without it, `get` returns "Total: 0 MOs".
LOCK NRSectorCarrier before changing configuredMaxTxPower, then UNLOCK.
Use partial MO names in get/set (e.g., `get NRSectorCarrier=26 configuredMaxTxPower`) — no need for full path with GNBDUFunction prefix.

## Node Info (Reference)

- CRGNB DL105: IP `2001:1b70:4294:fd0a::d31`, gNB ID 1687105, GNBDUFunction=16871053001_5GDU_PLDL05
- Moshell server: 10.107.11.3, user ejaowng
- RDT: 10.111.237.114, user VZ_LB3, device RFCX11BXS9X
- iPerf server: 10.109.0.226, port 9006

## Test Coder Execution Pattern (CRITICAL)

- **Do NOT use subagent for the Test Coder.** Execute all test steps directly in this session, one command at a time.
- **Use `plink.exe` via PowerShell to SSH to the moshell server.** Do not use other SSH methods.
- **STOP after writing each script.** Run it. Get output. Evaluate. Only then write the next script.
- Do NOT pre-generate all scripts at once. Do NOT create a "run_all" master script. Each step is written, executed, and verified independently before proceeding.
- This is a mandatory pause point — generating multiple scripts before executing any is a constraint violation.
- One script per step, transferred to Moshell server via SFTP/SSH, executed remotely.
- After each step: evaluate the result. If it fails, diagnose and fix before moving on.
- For RDT: generate `.ps1`, deploy via `run_on_rdt.py`.

## RDT Script Deployment (Critical)

- **Do NOT re-deploy while a previous task is running.** Check first: `Get-ScheduledTask -TaskName RunPS1Script | Select-Object State`. If "Running", wait or stop it.
- **WiFi must always be disabled.** Add `svc wifi disable` at start of every RDT script, and **immediately** (within 1-2s) after airplane-mode disable. Pattern: `airplane-mode disable` → `Sleep 2` → `svc wifi disable` → `Sleep 15`.
- **Moshell path** on 10.107.11.3: `/usr/moshell/moshell`. Commands require `confb+`/`confb-` for auto-confirm. Use `.mos` file piped: `moshell <node_ip> < file.mos`

## Traffic Generation (Critical)

- **Always use iPerf3** for traffic generation: `iperf3 -c 10.109.0.226 -p 9006 -t 240 -i 1 -R` (reverse mode for DL traffic).
- **If killing a PS1 script mid-execution after airplane-mode enable**, the phone stays in airplane mode! Always check `settings get global airplane_mode_on` and manually disable if stuck at 1.
- **MANDATORY: Use two-script pattern.** Script A = airplane toggle + attach (no Termux). Script B = Termux + iPerf3 traffic. Deploy Script B only AFTER Script A finishes (task state = "Ready"). This is the ONLY reliable approach — single combined scripts fail because Termux loses focus or the UE isn't fully attached yet.

## Output File Organization (MANDATORY)

- **All generated files MUST be saved under `missions/<mission>/results/`.** Create the `results/` folder at the start of execution if it doesn't exist.
- This includes: test-plan.md, rca-report.md, defect-ticket.md, report.pptx, downloaded logs, PS1 scripts, download_log.py, and any other artifacts produced during the workflow.
- When referencing generated files (e.g., Analyzer reading the log, Report Generator reading RCA output), always look in the `results/` folder.
- Do NOT place generated files directly in the mission root directory.

## Skills Location

- `~/workspace/test-automation-team/skills/` — `run_on_rdt.py`, `start_log.py`, `stop_log.py`. Moshell helper: `knowledge/mos_utils.sh` (SLOW).

## RCA Analyzer (CRITICAL — ABSOLUTE RULE)

- **RCA = ONE ATOMIC BLOCK.** All 10 hypothesis rounds MUST execute in a single continuous pass. Start round 1 → run through round 10 → verdict → save report. NO stopping between rounds. NO asking permission. NO early conclusions. NO commentary between rounds.
- **NEVER fragment the 10 rounds.** If you pause/stop mid-RCA, the entire analysis is worthless and must be restarted from scratch. The moment you break the flow, the RCA is dead.
- **NEVER declare "feature defect" or any verdict before completing all 10 rounds.** Even if the cause seems obvious at round 1, you MUST complete rounds 2-10 with real evidence. A 1-round "it's a feature bug" is useless — developers need the full 10-round investigation to understand the issue.
- **Each round = hypothesis + command + output + conclusion.** No round may be skipped or summarized. Each must have an actual command run against the node or log, with actual output shown.
- **The 10 rounds provide value** by: eliminating alternative explanations, gathering detailed evidence (code paths, timestamps, MO states), identifying the exact scope of the issue, and producing enough information for a developer to fix without follow-up questions.
- **Execution pattern:** When RCA agent starts → immediately begin round 1 → continue non-stop through round 10 → write verdict → save rca-report.md. No human interaction needed or allowed between rounds.
