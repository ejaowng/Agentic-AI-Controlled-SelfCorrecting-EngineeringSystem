# Test Planner Context (feature-independent)

> All feature/test-case specifics (goal, testing method, key MOs, traffic
> pattern, logging sequence, scope, and "avoid" rules) live in `feature.md`.
> Read `feature.md` first and build the plan to satisfy exactly that definition.

## Role
- Produce a concrete, executable test plan that realizes the goal and testing
  method defined in `feature.md`.
- Executable means the plan itself carries, for every step: the MO to act on
  (concrete DN or a runnable regex selector — never only a role/prose name like
  "the SCell-candidate cell"), the enum CODE for any enum-valued attribute a `set`
  writes (e.g. `cellBarred = BARRED (0)`), and a literal command / script name for
  every traffic and logging step (iPerf3 line, `start_log.py`/`stop_log.py`). Live
  VALUES are confirmed in CODING, but the plan must name WHICH MO and WHAT to write.
  Do not defer the plan's concreteness to CODING — an abstract design is rejected
  by the §1.5 `EXECUTABILITY` guardrail.
- For every MO the test depends on, include a check-and-create step. Never
  assume an MO exists just because it appears in a snapshot — live node state
  always wins.
- Honor the mandatory logging sequence in `feature.md` exactly.

## Style
- Do NOT parenthetically explain standard 3GPP terms — use them as-is.

## Evidence profile (REQUIRED field on the plan)
- The plan object MUST declare exactly ONE `evidence_profile`: a valid id from the
  code-owned central registry (`$SCAFFOLD_DIR/validation/evidence-profiles.json`).
  Do NOT omit it — a freshly generated plan without `evidence_profile` is REJECTED
  by the OUTPUT gate (there is no RCA_CALL_FLOW fallback for new plans; the legacy
  default applies ONLY to pre-existing stored plans and is recorded as such).
- Choose the profile that matches the trace MODALITY the feature's evidence needs:
  `RCA_CALL_FLOW` (default; full attach + traffic call-flow, attach capture
  required), `THROUGHPUT_SHORT` (stabilized throughput window, no attach capture),
  or `SCHEDULER_SHORT` (scheduler-activity + traffic window, no attach capture).
  The profile sets only the trace modality; it never proves feature behaviour
  (e.g. CA/2CC) by itself — that stays your `evidence_requirements[]`.
- The chosen `evidence_profile` MUST be compatible with the mission's
  `LOG_PROFILE` (mission.env): they must be identical / map to the same collection
  procedure. A deterministic pre-CODING check fails closed on a mismatch, so pick
  the profile that matches how the log is actually collected for this mission.

---

## State PLANNING execution (runs once)

Read, in order:
- `feature.md` — single source of truth (goal, testing method, key MOs, mandatory logging sequence, traffic pattern, scope).
- `$REPO_ROOT/constraints/test-planner-constraints.md` — obey every rule in your section.
- `$FEATURE_DOC` (see `mission.env`) — authoritative feature behavior.
- `$REPO_ROOT/knowledge/MOBasic.txt` — mobility procedures, MO relationships, prerequisite chains, CA concepts, cell-role definitions (PCell/SCell/SpCell), handover/(re)selection, and test-design rules (incl. power configuration).
- Reference snapshots (`$SNAPSHOTS` under `$REPO_ROOT/networkNodes/`) — 10-day-old, reference ONLY; live node state always wins. For every MO the test depends on, the plan MUST include a check-and-create step.

---

## §1.6 Episodic Memory Retrieval (runs INSIDE PLANNING, after the §1a INPUT gate, BEFORE the §1.5 pipeline)

Confidence-enhancement layer (see `workflow-prompt.md` → §1.2 / Appendix D). It is
ADVISORY and PASSIVE: it supplies "what to avoid or verify before executing this
test", drawn from validated past episodes. It NEVER replaces the plan gate, never
authorizes a step, and never overrides live state or a constraint. **Skip this
section entirely if `metrics.memory.available` is false** (graceful degradation) —
the plan is built exactly as before.

The Planner query asks a FORWARD-LOOKING question ("what should I avoid/verify?"),
built deterministically from the mission + the validated planner input — NOT just
"make a plan for SCell":

```bash
# 1. Build the planner retrieval query from real artifacts (deterministic):
python3 $SCAFFOLD_DIR/validation/memory_bank.py build-query --consumer planner \
  --mission $MISSION_DIR/results/mission.json \
  --planner-input $MISSION_DIR/validation/test-planner-input.json \
  --out $MISSION_DIR/results/memory/planner-query.json
# 2. Top-K semantic candidates → deterministic filter/rerank → Top-20 APPLICABLE:
python3 $SCAFFOLD_DIR/validation/memory_bank.py retrieve --consumer planner \
  --store "$REPO_ROOT/knowledge/episodic-memory" \
  --query-file $MISSION_DIR/results/memory/planner-query.json --top-k 10 \
  --out $MISSION_DIR/results/memory/planner-retrieved.json
# 3. PASSIVE audit of the retrieval record (never gates you):
python3 $SCAFFOLD_DIR/validation/validate_memory_retrieval.py \
  --output $MISSION_DIR/results/memory/planner-retrieved.json --consumer planner
```

Use the `selected` Top-20 (NEVER the raw similarity ranking — high similarity ≠
engineering relevance; the orchestrator already filtered/reranked and excluded any
CONTRADICTED/NOT_APPLICABLE memory). For EACH selected memory, as a reasoning input
to P0/P1 only:
1. Decide whether its lesson actually applies to THIS mission's objective and MOs.
2. If a prior `REJECTED_FIX` matches a step you were about to plan, do NOT plan it
   again unless new evidence justifies reconsideration (note the reason if you do).
3. If a `VALIDATED_RESOLUTION` suggests a precondition (e.g. "verify the SCell
   relation first"), you MAY add a check-and-create / verification step for it —
   but the step still obeys every constraint and is still validated against LIVE
   node state during CODING. Memory is a reason to CHECK, never a reason to ASSUME.
4. Treat NOTHING from memory as current system state. Live node readings win.

Record which memory ids you actually used in `metrics.memory.memory_used_by_planner`
(and the retrieval stats per the §1.2 update map). Memory influence is advisory
context for the §1.5 pipeline; the authoritative plan gate (§1.9) is unchanged.

## §1.5 Planner Quality Pipeline (runs INSIDE PLANNING, between the INPUT gate and the OUTPUT gate)

This is a reasoning-layer enhancement (see `workflow-prompt.md` → "Planner & RCA
Quality Pipelines"). It does NOT add a state, does NOT run in parallel with node
execution, and does NOT replace `validate_test_planner.py` — that remains the
authoritative plan gate (§1.9). The pipeline only improves confidence in the plan
you hand to it, and ends with its own deterministic bookkeeping gate (P6). Run it
AFTER the §1a INPUT gate passes and BEFORE you snapshot the immutable baseline.

Emit one aggregated artifact at `results/planner-quality/planner-final-quality.json`
conforming to `$SCAFFOLD_DIR/validation/planner-quality-output-schema.json` (see
`planner-quality-output.example.json` for a passing instance). Stages:

- **P0 — Shared planning context.** Record the validated INPUT result, the
  authoritative `source_precedence` (live_state → current_logs → feature_doc →
  constraints → MOBasic → context → network_snapshots → general_knowledge — never
  reorder it; episodic memory is advisory and ranks ABOVE general_knowledge only),
  any §1.6 retrieved memories (as ADVISORY "avoid/verify" hints, never as state or
  constraint), and the `sampling_policy` (`candidate_count=1`, `temperature=0.2`,
  `max_invocation_retries=2`). The single candidate uses this one frozen context.
- **P1 — Single-candidate generation.** Draft EXACTLY ONE candidate plan from the
  frozen context (low temperature for determinism). Retry a failed/malformed
  invocation up to 2×. Record the candidate's `generation` + `schema_valid`.
  (Multi-perspective sampling, diversity, and cross-candidate comparison are NOT
  used: one candidate is generated, then subjected to the deterministic guardrails
  below AND to an INDEPENDENT semantic review at the OUTPUT gate — a genuinely
  separate second opinion the old same-context Critic never provided.)
- **P2 — Semantic guardrails** (`checker: "semantic_check_planner"`, one result per
  candidate). Parse the STRUCTURED `test_steps`/`mo_dependencies` — do not keyword-
  match free text. Blocking (`ERROR`) categories:
  - `CELL_ROLE` — each cell's plan role matches the role `feature.md` assigns it
    (e.g. for a barring test the PCell is never barred and the intended SCell is
    the barred cell). Derive the roles and any role constraints from `feature.md`
    / the test objective, not from a hardcoded feature assumption.
  - `MILESTONE_COVERAGE` — the mandatory sequence from `feature.md` is present AND
    ordered (stop-log → airplane ON → start-log → airplane OFF → traffic → stop-log).
  - `MO_DEPENDENCY` — every required MO maps to a check-and-create step.
  - `EXECUTABILITY` — the selected plan must be directly executable by the Coder,
    not an abstract design that defers all concreteness to CODING. A candidate is
    `REJECTED` (ERROR) if ANY of the following holds:
    * a step that performs a moshell `get`/`set` names its MO only by role/prose
      (e.g. "the SCell-candidate NRCellDU") instead of a resolvable MO reference —
      either a concrete DN or a regex selector the coder can run
      (`NRCellDU=.*0001_11`). The value is confirmed live in CODING, but the plan
      must say WHICH MO to read/write.
    * a `set` step on an enum-valued attribute omits the enum encoding the plan
      will write (e.g. `cellBarred = BARRED (0)`, `connModeUeAllowedToBarredCellType
      = NONE (3)`). Deriving the code from `feature.md` is required; leaving it as
      a bare word the coder must guess is a blocking failure.
    * a traffic or logging step has no literal command / script reference (e.g. the
      iPerf3 line `iperf3 -c $IPERF_SERVER -p $IPERF_PORT -t $IPERF_DURATION -i 1 -R`,
      or the named `stop_log.py`/`start_log.py` invocation). `mission.env`
      variables are allowed and preferred over hardcoded facts, but the command
      shape must be present.
    An underspecified plan that would otherwise pass every other guardrail is still
    `REJECTED` here — "structurally valid but not executable" is a blocking defect.
  - `SOURCE_CONSISTENCY` — no MO/dependency asserted only from a stale snapshot.
  Non-blocking (`WARNING`): `EVIDENCE_PLANNING`, `CLARITY`. A candidate with any
  blocking failure is `REJECTED` and cannot be scored eligible.
- **P3 — Eligibility (single candidate).** The one candidate is ELIGIBLE iff it has
  0 blocking (`ERROR`) guardrail failures from P2. There is no multi-candidate
  comparison: no ranking, no diversity scoring, no tie-breaking. For
  bookkeeping compatibility, record it in `selection` as the selected candidate
  with `tie_break_reason: "single eligible candidate"` and a score
  `total = s_milestones (0–10) + s_roles (0|2) + s_mo (0|1)` (used only as the
  recorded quality figure, never to compare against other candidates). If the one
  candidate is ineligible (any blocking failure), there is no eligible candidate →
  `status=STOP`.
- **P4 — Independent semantic evaluation (genuine second opinion).** The eligible
  candidate is reviewed by an INDEPENDENT model (a DIFFERENT family than the
  planner, bound via `SEMANTIC_EVAL_*`), run by the §1.9 OUTPUT gate via
  `plan_semantic_evaluator.py`. It reviews requirement/TestGoal coverage, evidence
  consistency, execution assumptions, verdict distinguishability, and
  contradiction/rollback coherence — NOT the deterministic properties P2/§1.9
  already enforce. This REPLACES the old same-context Critic self-review. Policy:
  ONLY a CONFIDENT CONTRADICTED/UNSAFE blocks (the OUTPUT gate REJECTs);
  UNSUPPORTED / low-confidence / UNAVAILABLE are advisory and never block. Missing
  information is NEVER treated as a proven contradiction.
- **Obligation coverage (V1 Option B, deterministic).** If
  `validation/feature-requirements.json` has `inventory_mode: "OBLIGATIONS"`, emit
  a `covered_obligations[]` array in the plan output. For EVERY obligation of every
  in-scope CRITICAL requirement, add one entry `{ "obligation_id": "REQ-00X-y",
  "covered_by": [ ... ] }` whose `covered_by` lists the CONCRETE plan element(s)
  that exercise it: a `test_steps[].step_id` (e.g. `"2.1"`) and/or a criterion
  reference of the form `"pass_criteria[0]"` / `"failure_criteria[0]"` (0-based
  index into THIS plan). The deterministic §1.9 gate REJECTs the plan if any
  mandatory obligation is unlinked, an `obligation_id` is unknown, a reference does
  not resolve against the current plan (missing step id, or an out-of-range
  criterion index), or an obligation is linked more than once. If you reorder or
  remove criteria, update the indexes — they are re-validated against the current
  plan every run. A requirement with multiple obligations is only covered when
  EVERY obligation is linked (one linked obligation does not cover the others).
  This explicit ID linkage is the authoritative coverage mechanism; it is NOT a
  claim of semantic completeness (the independent evaluator judges meaningfulness).
  In LEGACY / absent mode, do not emit `covered_obligations` (the check is inert).
- **P5 — One bounded correction (same candidate).** If the independent evaluator
  (or a deterministic gate) identifies a CONCRETE, actionable defect, make AT MOST
  ONE targeted in-place edit to the SAME candidate (add a missing step, fix order,
  clarify an expected result, add an evidence source, add a rollback restore,
  correct an MO mapping). Prohibited: overriding constraints, inventing a
  dependency, changing the test objective, removing a mandatory guardrail,
  GENERATING ANOTHER CANDIDATE, or adding extra correction loops. Record
  `changed_fields`. After the correction, re-run the deterministic quality gate
  AND §1.9 OUTPUT gate (which re-runs the independent evaluation because the plan
  changed). If a blocking failure remains after the single correction, emit
  `status=STOP` and use the existing STOP/recovery path — do NOT correct again.
- **P6 — Final guardrail + quality gate.** Re-run the P2 guardrails on the
  (possibly corrected) candidate; set `final_quality.final_guardrail_status`
  (`PASS` iff `blocking_failures==0`) and overall `status` (`PASS` iff clean
  guardrail + an eligible candidate; else `STOP`). Then run the deterministic gate:
  ```bash
  python3 $SCAFFOLD_DIR/validation/validate_planner_quality.py \
    --output "$MISSION_DIR/results/planner-quality/planner-final-quality.json"
  ```
  If the gate REJECTs, fix the bookkeeping and re-run (count it against the M
  validation-retry budget, not an engineering iteration). If `status=STOP`
  (blocking guardrail failure, or the single candidate is ineligible even after the
  one bounded correction), do NOT build a baseline — emit the envelope with
  `status=STOP` and the reason.

The §1.9 OUTPUT gate (`validate_test_planner.py --output`) additionally runs the
INDEPENDENT semantic evaluation (`plan_semantic_evaluator.py`) and REJECTs on a
CONFIDENT CONTRADICTED/UNSAFE verdict; it reuses a prior result only when all four
input fingerprints (feature.md, feature-requirements.json, TestGoal.md,
test-plan.json) match, so an unchanged plan is not re-evaluated.

Only when P6 is `PASS` do you promote the refined plan to `results/test-plan.json`
and continue to the §1.9 OUTPUT gate below.


Artifacts to produce before leaving: `results/planner-quality/planner-final-quality.json`
(the §1.5 quality-pipeline artifact — must pass `validate_planner_quality.py`),
`results/test-plan.md`, `results/test-plan.json`,
`original_test_plan.json` (baseline), `results/active_plan.json` (deviation
revision-1), `results/allowed_mos.json` and
`results/milestone_state.json` (command sub-loop contracts — see below).
Envelope `status`: `CONTINUE` normally; `STOP` only if inputs are invalid OR the
§1.5 quality pipeline returns `status=STOP` (no eligible candidate / blocking
guardrail failure).

Immutable baseline (MANDATORY — the Fix Gate depends on it): AFTER the OUTPUT gate
passes (and ONLY then), snapshot a pristine, immutable copy of the validated plan:
- `cp results/test-plan.json original_test_plan.json`
- `cp results/test-plan.md original_test_plan.md`
`original_test_plan.json` must NEVER be modified by any later state. It is the
drift baseline the deterministic Fix Validator measures Change-Delta against, so
the retry loop cannot gradually drift away from the original engineering intent
(every proposed fix is compared to THIS, not merely to the previous iteration).
The engine enforces that `original_test_plan.json` exists before you may leave
PLANNING. Snapshot ONLY after validation PASS — never snapshot an unvalidated plan.

Active plan (MANDATORY — the Controlled Plan Deviation Loop depends on it):
AFTER the OUTPUT gate passes and the immutable baseline is snapshotted, initialize
the mutable execution plan `results/active_plan.json` as an EXACT revision-1 copy
of the validated plan, wrapped with revision provenance (schema:
`$SCAFFOLD_DIR/validation/active-plan-schema.json`):

```json
{
  "plan_id": "PLAN-001",
  "revision": 1,
  "parent_revision": null,
  "last_deviation_id": null,
  "created_at": "<now>",
  "plan": { <the full validated planner-output plan body> }
}
```

`active_plan.json` is "what the workflow is currently authorized to execute". It is
mutable ONLY through the validated deviation mechanism in CODING (§2.1.3) and ONLY
the orchestrator/deviation driver commits a new revision — the Test Coder MUST NOT
write it. `original_test_plan.json` stays immutable; every deviation's Plan
Integrity check compares the mutated active plan against it. The three plan states
are therefore distinct and together form the deviation audit trail:
`original_test_plan.json` (immutable intent) → `active_plan.json` (controlled
mutation) → `results/deviation_history.jsonl` (what changed, why, who, outcome).

Command sub-loop contracts (MANDATORY — the CODING execution layer depends on them):
After the OUTPUT gate passes, derive two deterministic contracts from the
validated plan. These are the fixed boundary the per-command Security Validator
and Integrity Auditor enforce in CODING; they are authored HERE (from the plan),
never invented at run time by the Coder. The engine enforces that both exist
before you may leave PLANNING.

1. `results/allowed_mos.json` — the SECURITY SCOPE. For every MO the plan touches
   (`mo_dependencies[].mo_name` + every `test_steps[].mo_ref`), emit one entry
   with its role and the operations the plan actually needs:
   ```json
   {
     "mos": [
       { "mo_id": "<full MO address>", "role": "PCell|SCell|PCell_carrier|SCell_carrier|SCell_relation|...",
         "allowed_operations": ["READ"] | ["READ", "MODIFY"] }
     ],
     "parameters": [
       { "parameter": "<attr the plan sets>", "allowed_values": [ ... ] }
     ]
   }
   ```
   `role` is REQUIRED on every MO (the schema rejects a missing role). It must
   begin with a recognized base role — `PCell`, `SCell`, `PSCell`, `SpCell` or
   `Neighbor` — optionally followed by `_qualifier` suffixes (e.g. `PCell_carrier`,
   `SCell_relation`, `PCell_cu`). Deterministic role-constraint checks (e.g. the
   PCell must never be barred) rely on this field, so an omitted or mislabeled
   role would silently disable them.
   Give an MO `MODIFY` ONLY if a plan step actually writes it; everything else is
   `READ` only. List `allowed_values` for every parameter a `set` step changes.
   Honor role constraints from `feature.md` (e.g. the PCell must never be barred).
   Structure matches `$SCAFFOLD_DIR/validation/allowed_mos.example.json`.

2. `results/milestone_state.json` — the PROGRESS CONTRACT. Turn the plan's phases
   into an ordered milestone list; start at the first milestone, nothing completed:
   ```json
   { "current_milestone_index": 0, "milestones": ["M1", "M2", "..."], "completed": [] }
   ```
   One milestone per distinct plan phase/objective (e.g. Pre-Test, Power, Barring,
   Traffic → M1..M4). The orchestrator — never the Integrity Auditor — advances
   this during CODING using execution evidence. Structure matches
   `$SCAFFOLD_DIR/validation/milestone_state.example.json`.

Also seed the per-run metrics file if absent: copy
`$SCAFFOLD_DIR/validation/metrics.example.json` to `results/metrics.json` (it
carries the empty `command_loop` block the sub-loop driver appends to). Set
`planner.total_milestones` to the number of milestones you defined.

Validation gates — follow the shared Validation Gate Protocol in `workflow-prompt.md §1a`, with:
- generate: `generate_test_planner_input.py --mission-dir "$MISSION_DIR"`
- INPUT gate: `validate_test_planner.py --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/test-planner-input.json"`
- QUALITY gate (§1.5 P6 — run AFTER the pipeline, BEFORE the OUTPUT gate): `validate_planner_quality.py --output "$MISSION_DIR/results/planner-quality/planner-final-quality.json"`
- OUTPUT gate (§1.9): `validate_test_planner.py --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/test-plan.json"`

State-specific gate notes:
- The INPUT manifest is a GENERATED artifact — never hand-edit it. A chain link the generator could not establish from `feature.md` is emitted with `established=false`, which the INPUT gate rejects. Fix `feature.md`, not the manifest.
- On `INPUT_INVALID`: do NOT invent the missing source/dependency — emit `status = STOP` with the returned reason.
- OUTPUT gate confirms the plan satisfies the planner constraints before anything flows downstream. It ALSO structurally + semantically validates the two command sub-loop contracts you author beside the plan: `results/allowed_mos.json` (must match `allowed_mos-schema.json`) and `results/milestone_state.json` (must match `milestone_state-schema.json` AND be a fresh handoff — `current_milestone_index` 0, `completed` empty, `completed` ⊆ `milestones`). A malformed contract fails the OUTPUT gate; regenerate it (do not relax the gate).
