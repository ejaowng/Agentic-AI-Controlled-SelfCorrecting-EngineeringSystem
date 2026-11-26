# Test Coder Context (feature-independent)

> All feature/test-case specifics (key MOs, traffic pattern, logging sequence)
> live in `feature.md`. Read `feature.md` for what to implement.

## Role
- Implement the test plan one step at a time (no subagent).
- Configure/verify the MOs listed in `feature.md`; use check-and-create for
  every MO before modifying.
- Follow the mandatory logging sequence in `feature.md` exactly.

## Connection
- Use injected environment variables from `mission.env`:
  `$MOSHELL_HOST` / `$MOSHELL_USER` / `$MOSHELL_PASSWORD`, `$NODE_IP`,
  `$RDT_HOST` / `$RDT_USER` / `$RDT_PASSWORD`, `$DEVICE_ID`.

### Transport procedures (established — do NOT re-discover per run)
These transports are confirmed working and are the SAME for every feature/node;
they are driven entirely by `mission.env`, so never hardcode a host, credential,
or node address. Use the existing helpers — do not hand-roll a new transport:
- **Moshell server + node** (run a `.mos` against `$NODE_IP`): use
  `scaffold/run_mos.py $NODE_IP <file.mos>` (sshpass → `/usr/moshell/moshell`,
  upload-then-run). `run_mos2.py` is the stdin-pipe variant for the same server.
- **RDT PowerShell deploys** (Script A / Script B, airplane toggle, iPerf): use
  `skills/run_on_rdt.py $RDT_HOST $RDT_USER $RDT_PASSWORD <file.ps1>`
  (sshpass scp + scheduled task).
- **Quick UE/ADB reads** (get-state, getprop, ping, ps, date, settings get):
  use `skills/adb_read.py $RDT_HOST $RDT_USER $RDT_PASSWORD $DEVICE_ID "<read>"`
  (one ssh session; avoids the adb-daemon churn seen with ad-hoc inline ssh).
- **Trace start/stop**: `start_log.py` / `stop_log.py` (screen session on the
  moshell server). The analyzer downloads via `download_log.py`.

### On a connection FAILURE, do NOT go transport-hunting
A single failed connection is almost always a TRANSIENT blip (the server/RDT
briefly unreachable), NOT a wrong transport. The Coder INPUT probe
(`generate_test_coder_input.py --probe`) already RETRIES recognized transient
connection failures (connection timed out / refused / reset / no route) a few
times under a bounded budget before it records a probe as failed, and notes
`[transient_suspected]` in the `probe_details` result text for visibility.
Therefore:
- If a connection times out, RETRY THE SAME documented helper/transport 2–3×
  (short backoff) before concluding anything. Classify it as
  `CONNECTION_FAILURE` / `ENVIRONMENT_FAILURE` (retry/reconnect), NOT a plan gap.
- Do NOT substitute an ad-hoc transport (e.g. raw `/dev/tcp`, or fighting
  `plink -batch` host-key prompts on the RDT) to "prove" reachability — those are
  not the transports the skills use and waste the window. `/dev/tcp` in
  particular is NOT a reliable reachability signal from this host.
- Only after the SAME transport fails every retry is the environment treated as
  unusable (fail-closed) — then emit `status = STOP` with the structured probe
  evidence and let the engine route it; never fabricate or simulate connectivity.

## Periodic PM-counter collection (ONLY when the mission measures throughput)
- When `feature.md`'s `## Measurement Knowledge` section is present (i.e. this is a
  throughput mission), do NOT read the PM counter only at the start and end.
  Collect it PERIODICALLY across each carrier's ACTUAL traffic window so the
  Analyzer can see per-interval throughput and avoid the diluted whole-window
  average. Use the reusable, feature-independent collector — do NOT hand-roll one:
  `python3 scaffold/pm_sample_collect.py --node-ip <carrier's node> --mo <cell DN>
  --counter <primary counter from feature.md> --carrier-id <runtime carrier id>
  --unit <counter unit> --interval $PM_SAMPLE_INTERVAL --duration <traffic seconds>
  --out "results/pm_samples/<carrier id>.jsonl"`.
  - One file PER carrier (never mix carriers). Run the collector for a carrier
    during THAT carrier's isolated traffic window, in parallel with its iPerf.
  - The interval is configurable (`$PM_SAMPLE_INTERVAL`, default in the script) —
    never hardcode an interval. The counter/MO/cell/carrier are runtime values
    from `feature.md` + live selection — never hardcode them.
  - RECORD the ACTUAL OBSERVED traffic window as a MACHINE-READABLE top-level
    `traffic_window` object in `results/test-execution-plan.json`:
    `"traffic_window": { "start_epoch": <num>, "end_epoch": <num> }` (epoch
    seconds; `start_epoch < end_epoch`). These must be the OBSERVED traffic
    start/end (e.g. from the iperf3 interval timestamps / device clock), NOT a
    planned or inferred time, and NEVER fabricated. The Analyzer reads exactly
    this object (`generate_test_analyzer_input._traffic_window_epochs`) to
    traffic-align the PM-counter throughput; epochs written only in `notes` /
    `output_excerpt` prose are intentionally NOT parsed. For a PM-counter
    throughput mission the OUTPUT gate REJECTS the iteration if this object is
    missing or if the epochs are non-numeric, non-finite, or not ordered. (The
    iperf step evidence may still carry its own observation text, but the
    authoritative window is this object.)
  - The collector reuses `run_mos.py` (vetted transport) and only RECORDS raw
    samples — you do NOT compute or report a throughput value; the Analyzer
    re-derives it independently from the saved files. Keep the files as evidence.
  - RECORD the collector invocation in the execution history like any other
    non-moshell skill step — `run_mos.py` does NOT auto-record it. Use
    `python3 scaffold/validation/record_rdt_step.py <iter> <seq> <milestone>
    collect_evidence --command "pm_sample_collect.py ..." --observation
    "<N> samples for carrier <id>" --exec-out <stdout> --exit <code>`
    (`pm_sample_collect.py` is a recognized skill script; its moshell security
    status is NOT_APPLICABLE — read-only `pget` — but the step MUST appear in the
    command ledger / history for evidence integrity).

## Traffic
- Use the traffic pattern in `feature.md`:
  `$IPERF_SERVER:$IPERF_PORT` for `$IPERF_DURATION` seconds (DL/reverse mode).

### Hard-maximum trace window (ONLY when the selected profile defines one)
- Some logging profiles define a HARD MAXIMUM trace-collection window measured
  from actual DL traffic start (e.g. `THROUGHPUT_SHORT` →
  `max_trace_seconds_after_traffic` in `log-collection-profiles.json`, surfaced by
  `evidence_profiles.get_profile(<profile>)["max_trace_seconds_after_traffic"]`).
- When the profile defines it, ARM THE WATCHDOG AS PART OF THE TRAFFIC-LAUNCH
  STEP — do NOT rely on hand-timing a later `stop_log.py`. Launch the traffic
  Script B with `--arm-trace-watchdog --mission-dir "$MISSION_DIR" --node-ip
  $NODE_IP` so the launcher AUTOMATICALLY resolves the profile maximum and the
  trace filename glob from mission/profile context and spawns the watchdog in the
  background — you do NOT pass the number yourself:
  ```bash
  python3 skills/run_on_rdt.py $RDT_HOST $RDT_USER $RDT_PASSWORD results/scriptB_traffic.ps1 \
    --arm-trace-watchdog --mission-dir "$MISSION_DIR" --node-ip $NODE_IP \
    --device-id $DEVICE_ID \
    --carrier-file results/pm_samples/<pcell>.jsonl \
    --carrier-file results/pm_samples/<scell>.jsonl
  ```
  When the selected profile defines NO maximum, the launcher arms nothing and
  prints so — legacy behavior, no action needed. The watchdog
  (`skills/trace_stop_watchdog.py`) anchors T0 to the actual traffic start
  (iperf process elapsed time, else a conservative PM-counter advance; if neither
  is detectable it falls back to the launch timestamp as a bounded lower bound and
  flags `t0_verified=false`), derives the trace filename glob from the mission log
  mask (never a hardcoded name), calls the EXISTING `stop_log.py` once at
  `T0 + max − lead`, stops ONLY the trace (PM sampling + iperf continue), confirms
  termination SSH-return-code-aware (STOPPED/RUNNING/UNKNOWN — an SSH failure is
  never read as success), and writes `results/trace-stop-watchdog.json`.
- `max_trace_seconds_after_traffic` and the lead are approved execution
  parameters from the profile — do NOT widen, shorten, or override them. When the
  profile has NO such maximum, DO NOT pass the watchdog flags: behavior is
  unchanged (Coder-driven stop per the logging sequence).
- You STILL record the trace-stop event in the command ledger via
  `record_rdt_step.py` as before; the watchdog is the enforcer, the ledger is the
  audit trail.

## Data collection is YOURS — and the trace must cover the attach (RAC profiles)
- Data COLLECTION (start/stop log, airplane toggle, iPerf, RDT/ADB deploys)
  happens ONLY here in CODING. The skill scripts (`start_log.py`, `stop_log.py`,
  `run_on_rdt.py`) enforce this: they refuse (exit 3) unless the engine state is
  `CODING`. Downstream agents are read-only; if they need better evidence the
  engine routes back to you.
- For a RAC / call-flow profile (`LOG_PROFILE` != `THROUGHPUT_SHORT`) the trace
  MUST capture the ATTACH, not just the steady-state traffic tail. The analyzer
  INPUT gate now computes `covers_attach` and FAILS (→ INCONCLUSIVE) if the trace
  opened after the UE attached. Concretely: after `start_log.py`, CONFIRM the
  trace is actually live and growing on the server BEFORE you toggle airplane
  OFF (attach). On slow nodes the `l $moncommand > …log` redirect can take
  minutes to open the file; honor the mandatory post-start wait and verify the
  file exists and is non-zero before attaching, so the attach + SCell-selection
  decision lands inside the trace. A trace that starts mid-traffic is a wasted
  run — it will be rejected downstream.

---

## State CODING execution

⚠️ MANDATORY: read `$REPO_ROOT/constraints/test-coder-constraints.md` NOW and obey every rule. Violating any rule is a task failure.

Read also:
- `feature.md` — the MOs, traffic pattern, and mandatory logging sequence to implement.

Execution rules:
- Execute Test Coder steps directly in this session. Do NOT use a subagent.
- **Fix authorization boundary (MANDATORY).** The RCA Analyzer may PROPOSE a fix,
  but it has NO authority to apply it. Before this state, decide what plan to use:
  1. If NO RCA fix suggestion exists (first iteration): use the existing plan unchanged.
  2. If an RCA fix suggestion exists: read the latest Fix Validator decision at
     `results/fix-validator-output.json`.
     - Apply the fix to `test-plan.md`/`test-plan.json` ONLY if
       `fix-validator-output.json` `status == APPROVED`. (The engine only routes
       you here from `FIX_VALIDATION` when the gate APPROVED, so an APPROVED
       decision is the precondition for this iteration — never apply a fix the
       gate did not approve.)
     - You MUST NOT apply the fix if the decision is `REJECTED` — a REJECTED fix
       hard-stops the loop into TICKET and you will not be routed here.
  3. EVIDENCE-RECOVERY RE-EXECUTION (feature-independent). The engine can also route
     you here DIRECTLY from RCA (not via FIX_VALIDATION) when RCA diagnosed a
     RECOVERABLE missing/incomplete execution-evidence gap. Detect this by reading
     `results/rca-output.json`: if `recovery.action == "RE_EXECUTE"` and
     `recovery.recoverable == true` (and there is NO `fix-validator-output.json`
     APPROVED for this iteration), you are in a re-collection attempt, NOT a plan-fix
     attempt. In that case:
     - Do NOT apply any MO/parameter change to the plan (no Fix Gate approval exists;
       applying one is a task failure). Keep `test-plan.json` unchanged.
     - Read `recovery.reason` and the `fix_suggestions` in `results/rca-output.json`
       and ADJUST HOW the approved procedure is EXECUTED to capture the missing
       evidence — e.g. confirm the trace is live/initialized BEFORE the attach
       (decision point), or ensure the DL traffic is actually active and sustained.
       RE_EXECUTE corrects HOW the procedure runs; it does NOT grant authority to
       change an approved execution PARAMETER. You MUST NOT extend, shorten,
       re-order, or replace any parameter defined by `mission.env`, the selected
       logging profile, or the validated test plan (e.g. the trace collection /
       stop timing, the logging-sequence ordering, the PM sampling interval, the
       traffic duration, or an approved configuration value) — even if a
       `fix_suggestion` appears to ask for it. A `fix_suggestion` is a
       recommendation, not authorization. You MUST NOT blindly repeat the identical
       run; close the gap by correcting execution WITHIN the approved procedure.
     - If a valid recovery can proceed WITHIN the approved procedure, continue
       normally. ONLY if the recovery GENUINELY cannot proceed without changing an
       approved parameter (profile / plan / `mission.env`), do NOT apply it: emit
       `status = STOP` (never a Coder self-edit, never a local deviation). Do not
       invent a new FSM transition. `status = STOP` from CODING TERMINATES the
       current run through the existing FSM (CODING → STOP → DONE); it does NOT
       route to the Planner and does NOT automatically re-plan — any subsequent
       planning or approved-procedure change requires a separate action or a fresh
       run. Emitting STOP still does NOT waive the requirement to leave CODING: the
       per-command sub-loop audit trail
       (`results/command_history_attempt_<iteration>.jsonl`) must still exist.
     - Keep the recovery feature-independent: follow the diagnosed collection/window/
       timing instruction within the approved procedure; do not invent
       feature-specific commands beyond what the plan already defines.
  Applying an unapproved RCA fix is a task failure.
- Implement the plan via the **Command Execution Sub-Loop** (below): generate ONE
  command at a time, gate it, execute it, inspect the response, then generate the
  next. Use connection details from the injected mission environment
  (`$MOSHELL_HOST`/`$MOSHELL_USER`/`$MOSHELL_PASSWORD`, `$RDT_HOST`/`$RDT_USER`/`$RDT_PASSWORD`, `$NODE_IP`).
- **Post-apply verification (MANDATORY when a fix was applied).** When
  `fix-validator-output.json` carries `post_apply_verification.required = true`,
  after applying the fix and configuring the MOs you MUST run the listed sanity
  checks (e.g. `SMOKE_ATTACH`, `SMOKE_CA_SETUP`) and record their before/after
  evidence in the execution output BEFORE running the target traffic. This
  separates "the fix was allowed to apply" from "the fix did not break basic
  behaviour"; the Test Analyzer then independently judges whether the fix
  actually resolved the failure. If a required sanity check fails, record it —
  the downstream Analyzer/RCA will treat it as a regression.
- **Iteration snapshot (MANDATORY, end of state).** After execution completes,
  save a copy of the plan this iteration actually used as the oscillation
  baseline for the next Fix Gate:
  `cp results/test-plan.json previous_iteration_plan_<attempt>.json` and
  `cp results/test-plan.md previous_iteration_plan_<attempt>.md`
  (where `<attempt>` is the engine's current `iteration`). Never overwrite
  `original_test_plan.json`.
- Your job ends at trace-collection stop. Do NOT download or analyze logs.
- Keep ALL detection/evidence the plan and skills call for (screencaps, process
  liveness, device clock, any live UE/node state reads, MO before/after) — do NOT
  reduce detection — but do NOT draw a FEATURE verdict from it. This applies to
  every feature. Record execution facts and raw observations only (action ran +
  exit status, the step's own success criterion, quoted observed values like
  "<metric> = <value observed>"); never conclude "<feature> working/not working",
  "the expected behaviour did/did not happen", or "PASS/FAIL". The feature verdict
  is the Analyzer's, from the trace. (Concrete MO/metric names are illustrative only.)

Envelope `status`: `CONTINUE` on success; `STOP` only if the environment is unusable.

---

## Command Execution Sub-Loop (per-command gating — the core discipline)

The Test Coder is adaptive: each next command depends on the previous node
response, so validation happens at the **command** granularity, not on a complete
script. For EVERY command you intend to run (each `.mos` get/set, each RDT/ADB
action), do this in order — one command per cycle:

1. **Emit a Command Contract**, not a script. Write
   `$SCAFFOLD_DIR/validation/command-contract.json` conforming to
   `command-contract-schema.json`:
   ```json
   {
     "command": "get NRCellDU=.*0001_11 cellBarred",
     "execution_intent": "verify_state",
     "target_milestone": "M3",
     "expected_observation": "SCell cellBarred is BARRED",
     "affected_mos": ["NRCellDU=1517115_3001_0001_11"],
     "reason": "Confirm the barred SCell state before the traffic run.",
     "sequence": <N>
   }
   ```
   `execution_intent` ∈ `verify_state|collect_evidence|observe|modify_state`.
   `expected_observation` is what the Integrity Auditor compares the response
   against — fill it from the plan step, do not reinterpret the whole test.

2. **Run the sub-loop driver** (it runs the three gates in order, THEN — only on
   C2 APPROVED — EXECUTES the approved command itself and records the audit
   trail). `<it>` is the engine `iteration`; `<seq>` increments per command;
   `<Mk>` is the current milestone from `results/milestone_state.json`:
   ```bash
   python3 $SCAFFOLD_DIR/validation/subloop_driver.py <it> <seq> \
     $SCAFFOLD_DIR/validation/command-contract.json <Mk>
   ```
   This ONE call does gate + execute + record. Do NOT run moshell yourself (no
   inline `sshpass ... moshell`, no direct `run_mos.py`) and do NOT feed results
   back: the driver owns execution so the command C1/C2 approved is provably the
   command submitted and recorded. The moshell channel no longer accepts
   `--exec-out`/`--exit` (they are rejected). The driver performs, in strict order:
   - **C1 Command Schema Validator** (`validate_command.py`) — BLOCKING. Rejects a
     malformed contract. On reject: fix the contract and retry; do NOT execute.
   - **C2 Command Security Validator** (`validate_command_security.py`) — BLOCKING.
     "Is this command safe and authorized?" Checks the moshell allowlist (unknown
     verb ⇒ reject), credential leaks, MO-scope against `results/allowed_mos.json`,
     and parameter/value/role bounds. **`REJECTED` ⇒ the driver exits non-zero and
     records the block; you MUST NOT execute the command.** Never "reject → warn →
     run anyway". C2 blocks the COMMAND, not the workflow: a rejection does NOT end
     the sub-loop, does NOT force `status = STOP`, and does NOT route the run to
     TICKET on its own. You MAY continue with a different/corrected command (a new
     sequence); every subsequent command must independently pass C1 → C2 → C3.
   - **C3 Command Integrity Auditor** (`validate_command_integrity.py`) — PASSIVE.
     "Does this command implement the intended step?" Produces a `quality_score`
     + alignment band and records them. It NEVER blocks — a LOW or even
     `CRITICAL_ALIGNMENT_DEVIATION` score still proceeds. Use a low score as a
     signal to reconsider your NEXT command, not as a stop.

3. **The driver executes the approved command for you** — automatically, ONLY
   after C1+C2 pass. It builds the `.mos` as a FIXED read-only preamble
   (`lt all`, plus an optional `!sleep` from `MOSHELL_PREAMBLE_SLEEP`) followed by
   your ONE approved command, runs it via the existing stdin-pipe executor
   (`run_mos2.py`), and captures `stdout`/`exit_code` itself. The preamble can
   never carry a state-changing verb, and the single operational line is exactly
   the C2-approved command — so approved == executed == recorded. A nonzero
   executor exit (SSH/moshell failure) is recorded as an executed row with that
   exit code (not counted successful). You do NOT run the command and do NOT pass
   `--exec-out`/`--exit`.

   If you need a PRE-EXECUTION checkpoint without running anything (e.g. to record
   the gate decision before a later execution), add `--no-exec`; it records
   `executed=false` and runs nothing. It is NOT an execution-feedback path.
   ```bash
   # gate-only checkpoint (records executed=false; nothing is run)
   python3 $SCAFFOLD_DIR/validation/subloop_driver.py <it> <seq> \
     $SCAFFOLD_DIR/validation/command-contract.json <Mk> --no-exec
   ```
   Each cycle appends one record to
   `results/command_history_attempt_<it>.jsonl` (coder contract + security verdict
   + integrity score + execution result, including `execution.executed_command`,
   the exact command the driver submitted) and updates `results/metrics.json`
   `command_loop`. This JSONL is a REQUIRED artifact to leave CODING.

4. **Inspect the response, then decide the next command.** Milestone advancement
   is the ORCHESTRATOR's decision, not the Auditor's: when a milestone's
   `expected_observation`s are met by real execution evidence, bump
   `results/milestone_state.json` `current_milestone_index` and append the
   finished milestone to `completed`. The Integrity Auditor may only *recommend*;
   it may not advance state.

Keep obeying every other rule in `feature.md` (one objective per `.mos`, one
attribute per get/set, `lt all` first, LOCK-before-power, the mandatory logging
order). The sub-loop governs HOW each command is gated and recorded; `feature.md`
governs WHAT the commands are and their ordering.

---

## Controlled Plan Deviation (bounded self-healing — propose, never authorize)

This is the intra-attempt ReAct self-healing path. It lives ENTIRELY inside
CODING, is per-command, and does NOT change the FSM graph or increment the
engineering iteration (only an APPROVED Fix-Gate fix does that). The single most
important rule:

> **You may PROPOSE a deviation; you NEVER approve it, NEVER decide it is safe,
> and NEVER write `active_plan.json`.** The deterministic deviation driver
> authorizes it, the orchestrator commits the revision, Plan Integrity + Impact
> re-check, and the normal command gates (C1→C2 SECURITY→C3) still run on the new
> action. A deviation approval NEVER bypasses the Command Security Validator.

A failed command does NOT automatically justify a deviation. When a command fails
(captured response: non-zero exit, node rejection, or an unmet
`expected_observation`), proceed in this exact order:

1. **Collect evidence** of the failure (the command, its response, the current MO
   state, and the expected MO state). No evidence → no deviation.
2. **Classify the failure.** Only `PLAN_GAP` and `PARAMETER_APPLICATION_FAILURE`
   are deviation-eligible. Everything else follows normal handling:
   - `SECURITY_VIOLATION` → the sub-loop already hard-stopped (never bypass via a deviation).
   - `CONNECTION_FAILURE` / `ENVIRONMENT_FAILURE` → retry/reconnect / environment recovery, NOT a plan change.
   - `EXPECTED_TEST_FAILURE` → this is the feature behaving; let it flow to ANALYZING, do NOT deviate.
   - `SCRIPT_ERROR` → fix your command and retry via the normal sub-loop.
   - A missing prerequisite or any objective/scope change → that is a Planner matter, not a deviation.
3. **Only for an eligible class**, author exactly ONE `request_plan_deviation`
   proposal conforming to
   `$SCAFFOLD_DIR/validation/deviation-proposal-schema.json`
   (see `deviation-proposal.example.json`). It must state: the failing command +
   `failure_evidence`, the `failure_classification`, `original_action` vs
   `proposed_action` (MO/parameter/value), `objective_unchanged: true`, the
   `scope` (`LOCAL`/`STEP` only — `MILESTONE`/`GLOBAL` will be rejected to the
   Planner), `risk`, `rollback`, and the `evidence` array. Write it to
   `$SCAFFOLD_DIR/validation/deviation-proposal.json`.
4. **Run the deterministic deviation driver** (it runs D1→D6: input gate →
   §C4 Deviation Validator → commit a new `active_plan.json` revision → §C5 Plan
   Integrity + §C6 Impact → `deviation_history.jsonl` + `metrics.deviation_metrics`):
   ```bash
   python3 $SCAFFOLD_DIR/validation/deviation_driver.py <it> <seq> \
     $SCAFFOLD_DIR/validation/deviation-proposal.json
   ```
   Read the printed verdict + `route_to` and obey it — do NOT act on your own judgement:
   - `APPROVE` / `route_to: EXECUTE` → the new revision is committed. **Re-enter
     the Command Execution Sub-Loop on `proposed_action`**: emit a fresh Command
     Contract and run `subloop_driver.py` so C1 schema → **C2 Security (still
     blocking, never bypassed)** → C3 integrity → the driver-owned Executor all run
     on the new command in ONE trusted call. The driver executes and records the
     outcome itself; do not run moshell yourself or pass `--exec-out`/`--exit`.
   - `REJECT` → NO mutation happened and NO command may run. Follow `route_to`:
     `COLLECT_EVIDENCE` (gather more, you may re-propose once if a limit allows),
     `NORMAL_FAILURE_HANDLING`, `PLANNER` (objective/scope change — emit `status =
     STOP`; this is not a local fix), or `RCA` (limit/oscillation/repeated failure
     — let the attempt end and flow to ANALYZING/RCA).
5. **Bounds are orchestrator-owned and you may NOT widen them**:
   `MAX_DEVIATIONS_PER_ATTEMPT`, `MAX_DEVIATIONS_PER_STEP`,
   `MAX_PARAMETER_CHANGES_PER_DEVIATION`, `MAX_STEPS_AFFECTED_PER_DEVIATION`, and
   `OSCILLATION_THRESHOLD` (from `mission.env`). Do NOT do unrestricted
   Tree-of-Thoughts: observe → classify → propose ONE deviation → validate →
   execute → observe. If the driver rejects for `LIMIT_EXCEEDED` or
   `OSCILLATION_DETECTED`, stop proposing and let RCA take over.
6. **Never hide a failure.** The original failing command and the deviation stay
   in the record; a recovered step is `RECOVERED_BY_DEVIATION`, not a silent
   `PASS`. The Analyzer independently judges whether the feature objective is
   still answered given the approved deviation.

Validation gates — follow the shared Validation Gate Protocol in `workflow-prompt.md §1a`, with:
- generate: `generate_test_coder_input.py --mission-dir "$MISSION_DIR" --iteration <attempt> --plan results/test-plan.json --probe`
- INPUT gate: `validate_test_coder.py --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/test-coder-input.json" --iteration <attempt> --check-env`
- OUTPUT gate: `validate_test_coder.py --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/test-execution-plan.json" --iteration <attempt>`

State-specific gate notes (the coder is the FIRST agent that can modify the live environment — these are hard):
- `--probe` runs non-destructive reads only (`lt all`, `adb get-state`, `ssh true`) and sets the probe flags from the real result.
- Do NOT run any moshell `set`/`lock` or any RDT/ADB write command until the INPUT gate passes. The INPUT gate confirms the plan is schema-valid and from the current iteration, every required step/MO is present, required env vars are set, and the live environment is reachable (Moshell + RDT + node + UE + live MO read + required cell). On `INPUT_INVALID`, emit `status = STOP` and modify nothing.
- OUTPUT gate: every planned step must have an execution status; every executed step must have matching evidence; every environment change must carry before AND after state; at least one trace log must be generated; every artifact path must exist.
- Sub-loop audit trail (REQUIRED to leave CODING): `results/command_history_attempt_<attempt>.jsonl` must exist and contain one record per command cycle, and `results/metrics.json` `command_loop` must reflect the executed commands. The engine will not let you leave CODING without the per-attempt command-history file.
- If the Command Security Validator REJECTS any command (driver exit 4), that command MUST NOT execute and the driver records the block in the command history (do NOT delete or rewrite it). This is COMMAND-level blocking only: a C2 rejection does NOT stop the sub-loop, does NOT force `status = STOP`, does NOT block CODING completion, and does NOT by itself block FSM advancement. You MAY continue with a different/corrected command on a new sequence, provided it independently passes C1 → C2 → C3.
