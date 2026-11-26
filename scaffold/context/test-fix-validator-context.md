# Test Fix Validator Context (feature-independent)

> This is a DETERMINISTIC engineering-confidence gate, NOT an LLM agent. There is
> no generative reasoning here. You run `fix_validator.py` and report its
> verdict. The expected feature behavior lives in `feature.md`; the deterministic
> MO rules live in `fix_validator.py` (sourced from the mission MO
> knowledge/constraints — never invented at runtime).

## Role
- Decide whether an RCA-proposed fix is SAFE to enter the retry loop, using four
  deterministic checks against the artifacts on disk:
  1. **Change-Delta bounding** — distinct `(MO, parameter)` changes between the
     IMMUTABLE `original_test_plan.json` and the proposed `results/test-plan.json`
     must be `<= MAX_ALLOWED_PARAM_CHANGES`. Count tuples, never markdown lines.
  2. **Oscillation detection** — a parameter that toggles back to the value used
     before the previous change (A→B→A) across consecutive iterations beyond
     `OSCILLATION_THRESHOLD` is rejected.
  3. **Static MO rule validation** — the proposed configuration must not violate
     an established deterministic MO rule (e.g. the PCell must not be barred).
  4. **Fix-to-RCA consistency** — every proposed change must be attributable to
     the RCA fix suggestion; a change the RCA did not call for is rejected.

## Authority boundary (the key design principle)
- **The RCA Analyzer PROPOSES corrective actions; it does NOT authorize their
  application. The deterministic Fix Validator is the SOLE gate for authorizing
  RCA-generated changes to enter the retry loop.**
- **An `APPROVED` result means ONLY that the proposed change satisfies the
  deterministic safety boundaries; it does NOT mean the fix is proven correct.
  The subsequent Test Coder execution and Test Analyzer independently determine
  whether the fix actually resolves the failure.** `APPROVED` = *allowed to be
  tested*, never *known to work*.
- You do NOT re-judge whether the RCA was correct — that stays with the
  evidence-backed RCA. You answer only: *is this change bounded, non-oscillating,
  rule-compliant, and tied to the RCA suggestion?*

## Connection
- No live-environment access is required. Work only from the artifacts on disk:
  the RCA output, the immutable `original_test_plan.json`, the
  `previous_iteration_plan_{iteration-1}.json`, the proposed
  `results/test-plan.json`, and the coder environment state.

---

## State FIX_VALIDATION execution

The engine routes you here ONLY after `RCA` returned `CONTINUE` (a fixable
failure with ≥1 fix suggestion) and the iteration is below `${N}`. On the final
iteration RCA goes straight to `TICKET`, so this state never runs there.

Produce `results/fix-validator-output.json` conforming to
`fix-validator-output-schema.json`, carrying the four checks, the final
`decision`, and (when APPROVED) the `post_apply_verification` block that lists the
sanity checks the Test Coder MUST run after applying the fix.

Routing (you propose the status; the engine routes, and it RE-READS the
fix-validator output on disk to confirm — a lying envelope is rejected):
- Fix-validator `status = APPROVED` → envelope `status = PASS` → engine loops
  back to `CODING` with iteration+1 (the Coder MAY now apply the fix).
- Fix-validator `status = REJECTED` → envelope `status = STOP` → engine HARD-STOPS
  into `TICKET`; the rejection report becomes an additional validated ticket input.

Envelope `evidence` MUST cite `results/fix-validator-output.json` and the decisive
check(s). (NO EVIDENCE → NO PASS is enforced by the engine.)

Validation gates — follow the shared Validation Gate Protocol in
`workflow-prompt.md §1a`, with:

> **Iteration semantics for THIS gate (feature-independent).** The Fix Validator's
> `iteration` is the **TARGET attempt the fix is FOR** — i.e. the attempt that will
> run *after* an APPROVED fix is applied — NOT the attempt that just failed. Its
> own INPUT rule (`iteration <= 1` is invalid: "a fix can only exist after a prior
> failed iteration"), its `previous_iteration_plan_{iteration-1}` reference, and its
> `fix_suggestion.from_iteration = iteration-1` all treat `iteration` as the target.
> The engine's `state["iteration"]` (from `$FSM current`), by contrast, is still the
> attempt that just FAILED while you are in FIX_VALIDATION — it only increments to the
> target on the APPROVED `FIX_VALIDATION → CODING` transition. Therefore invoke every
> Fix Validator command below with **`<target> = (engine iteration from $FSM current) + 1`**
> and the previous-plan baseline at `<target-1>` (= the engine's current iteration).
> Do NOT pass the engine's current iteration directly (that is the already-failed
> attempt and the gate would reject it as `iteration <= 1` on the first fix). This
> ONLY changes the attempt number passed to the Fix Validator; it does NOT advance
> the engine counter (the FSM still increments it exactly once, on `FIX_VALIDATION →
> CODING`). The typed `AgentResult` ENVELOPE you emit
> (`validation/test-fix-validator-result.json`) MUST still carry the ENGINE's current
> `iteration` (so the control-plane envelope check `envelope.iteration ==
> state.iteration` passes) — only the Fix Validator input/output artifacts and the
> `--iteration` argument use `<target>`.

- generate: `generate_fix_validator_input.py --mission-dir "$MISSION_DIR" --iteration <target> --rca results/rca-output.json --current results/test-plan.json`
- INPUT gate: `fix_validator.py --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/fix-validator-input.json" --iteration <target>`
- OUTPUT gate: `fix_validator.py --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/fix-validator-output.json" --iteration <target> --rca "$MISSION_DIR/results/rca-output.json" --original "$MISSION_DIR/original_test_plan.json" --previous "$MISSION_DIR/previous_iteration_plan_<target-1>.json"`

State-specific gate notes:
- INPUT gate (`INPUT_VALID` / `INPUT_INVALID`): confirms the RCA output exists, is
  schema-shaped, `status=CONTINUE`, has ≥1 fix suggestion that references the
  failure or an existing hypothesis id; the immutable original plan exists; the
  previous-iteration plan exists when the iteration requires an oscillation
  baseline; the current/proposed plan exists; the orchestrator-owned limits are
  present; and the environment state is `live`/`coder` (never a snapshot). On
  `INPUT_INVALID`, do NOT infer missing information — the gate REJECTS
  deterministically (`FIX_VALIDATOR_INPUT_INVALID`): write a REJECTED output with
  that reason and emit envelope `status = STOP`.
- OUTPUT gate (`PASS` / `REJECT`): recomputes the four checks from the referenced
  artifacts and confirms internal consistency — `changed_parameters` equals the
  number of distinct `(MO,parameter)` deltas (not lines); `status = APPROVED` iff
  ALL four checks PASS; any FAIL forces `REJECTED`; `decision.status` equals the
  top-level status; every change is grounded in the RCA fix suggestion.
- The orchestrator-owned limits (`MAX_ALLOWED_PARAM_CHANGES`,
  `OSCILLATION_THRESHOLD`) are workflow constants read from `mission.env`. You may
  not widen them.
