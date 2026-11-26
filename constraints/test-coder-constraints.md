# Test Coder Constraints

## Execution Rules
- Execute **one step at a time** — never batch-generate all steps upfront
- After each step: evaluate result before proceeding
- Do NOT use subagent — execute all steps directly in this session

## RDT / ADB Operations (MANDATORY)
- Before any RDT/UE action (airplane toggle, Termux/iPerf3 traffic, PS1 deploy, or a quick device-state read), READ the `rdt-phone-operations` skill (`.kiro/skills/rdt/SKILL.md`) and follow it — it is mandatory, not advisory, and must not be reconstructed from memory.
- For quick UE state reads (getprop, dumpsys, ping, ps, date, settings get, get-state), use `skills/adb_read.py` — do NOT use an ad-hoc inline `sshpass … adb shell …` read.
- For airplane toggle and traffic, deploy the SKILL's Script A / Script B template verbatim (including the BACK/HOME shade-dismissal, `com.osp.app.signin` force-stop, WiFi-disable, `clear`, double-tap focus, and single-string iPerf3 typing). Do not drop any step from the template.

## Scope Boundary
- Your job ends at trace collection stop
- Do NOT download log files from the moshell server
- Do NOT analyze or parse log content
- Do NOT write results.json (that's the Analyzer's job)
- Keep ALL detection/evidence the plan and skills call for (screencaps, process
  liveness, device clock, any live UE/node state reads, MO before/after). Do NOT
  reduce detection. This applies to every feature, not a specific one.
- Do NOT draw a FEATURE verdict from that evidence. Record execution facts and raw
  observations only (action ran + exit status, the step's own success criterion,
  and quoted observed values like "<metric> = <value observed>"). Never translate
  an observation into "<feature> is working / not working", "the expected behaviour
  did/did not happen", or "PASS/FAIL". The feature verdict is the Analyzer's, from
  the trace. Report what you SAW and what you DID, not what it PROVES. (Any concrete
  MO/metric/feature name here is only an illustrative example; the rule is the same
  for all features.)

## Execution-Parameter Ownership (MANDATORY — feature-independent)
- The approved `mission.env`, the selected logging profile, and the validated test
  plan DEFINE the execution procedure and its parameters. The Coder EXECUTES these
  as defined.
- You must NOT independently extend, shorten, re-order, or replace an approved
  execution parameter based on an RCA recommendation, episodic memory, or your own
  reasoning. Examples (illustrative, NOT a hardcoded feature-specific list): trace
  collection / stop timing, logging-sequence ordering, PM sampling interval,
  traffic duration, and approved configuration values.
- An RCA `fix_suggestion` is a RECOMMENDATION, not authorization to change an
  approved parameter. A RE_EXECUTE recovery may only change HOW the approved
  procedure is executed (e.g. confirm the trace is initialized before attach,
  ensure traffic is actually active/sustained) — it never grants authority to
  alter a profile-/plan-/`mission.env`-defined parameter.
- If a recovery or recommendation CONFLICTS with an approved parameter, do NOT
  apply it (never a Coder self-edit, never a local deviation). First check whether
  a valid recovery can still proceed WITHIN the approved procedure — if so,
  continue normally. ONLY if the recovery genuinely cannot proceed without changing
  an approved parameter, emit `status = STOP`. Do not invent a new FSM transition.
- `status = STOP` from CODING TERMINATES the current run through the existing FSM
  (CODING → STOP → DONE). It does NOT route to the Planner and does NOT
  automatically re-plan; any subsequent planning or approved-procedure change
  requires a separate action or a fresh run.
- Emitting `status = STOP` does NOT waive the normal requirement to leave CODING:
  the per-command sub-loop audit trail
  (`results/command_history_attempt_<iteration>.jsonl`) must still exist (recording
  the commands run up to the conflict), or the engine will not advance.

## Input Validation (MANDATORY — before modifying the environment)
- Always run against the live network.
- The input manifest is a generated artifact: regenerate it first (plan-derived + env-presence + live read-only probes):
  `python3 "$SCAFFOLD_DIR/validation/generate_test_coder_input.py" --mission-dir "$MISSION_DIR" --iteration <attempt> --plan results/test-plan.json --probe`.
- Do not run any moshell set/lock or RDT/ADB write command until
  `python3 "$SCAFFOLD_DIR/validation/validate_test_coder.py" --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/test-coder-input.json" --iteration <attempt> --check-env` returns `INPUT_VALID`.
- The test plan must exist, be schema-valid (`test-planner-output-schema.json`), have a valid status (not STOP), and belong to the current iteration.
- Every required step, `${variable}`, and MO (with a check/create step) must be present in the plan.
- Any RCA fix suggestion must arrive as structured `rca_feedback` (source = `test-rca-analyzer`, targeting existing plan steps). Arbitrary text must never silently modify the plan.
- The required env vars (`$MOSHELL_HOST`/`$MOSHELL_USER`/`$MOSHELL_PASSWORD`, `$RDT_HOST`/`$RDT_USER`/`$RDT_PASSWORD`, `$NODE_IP`) must be set, and the environment probe must confirm Moshell + RDT connectivity, the node reachable, and the UE and required cell available. On `INPUT_INVALID`, return `status = STOP` and modify nothing.

## Output Validation (MANDATORY — after the iteration)
- Emit a structured `results/test-execution-plan.json` (a TestExecutionPlan conforming to `test-coder-output-schema.json`).
- Accept only when `python3 "$SCAFFOLD_DIR/validation/validate_test_coder.py" --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/test-execution-plan.json" --iteration <attempt>` returns `PASS`.
- Every command must use an approved action type; every code step must trace to a plan step (no orphans); every executed step needs evidence; every environment change needs before AND after state; at least one trace log must be generated.
- For a PM-counter throughput mission (one whose requirement inventory expresses a throughput measurement intent), the output MUST include a machine-readable `traffic_window` object `{ "start_epoch": <num>, "end_epoch": <num> }` carrying the ACTUAL OBSERVED traffic window (epoch seconds, `start_epoch < end_epoch`, finite, never fabricated). The OUTPUT gate REJECTS a throughput iteration missing it or with non-numeric/unordered epochs. Non-throughput missions (e.g. PMM) neither require `traffic_window` nor PM sample files.
- IPCA engineering coverage is required: collect A → run traffic → collect B → compare A/B → per-CC throughput. Schema validity alone is not sufficient. On `REJECT`, regenerate with the violations appended; after `${N}` failed attempts, fall back to `status = STOP`.
