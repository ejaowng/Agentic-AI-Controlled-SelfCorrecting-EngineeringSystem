# Workflow (Control-Plane Driven)

> **Reliability principle:** The LLM decides *within* a state; the deterministic
> control plane (`workflow/fsm.py`) decides *what happens next*. You never choose
> the next agent, when to loop, or PASS/FAIL routing — the engine owns all of it.
> Your job: do excellent work inside the single state the engine hands you, emit a
> typed result, and ask the engine for the next state.

All required documents are under the active mission directory (injected by hook).
Work within this directory.

---

## Path Anchors (shared-scaffold layout)

This prompt and the engine are **feature-independent scaffolding** in a shared
location, not inside the mission. The driver (`run.sh`) exports three anchors:

- **`$MISSION_DIR`** — active mission. Per-run/feature files: `mission.env`,
  `feature.md`, the feature doc, `results/`, `state/`, and the per-run
  `validation/<agent>-result.json` envelopes.
- **`$SCAFFOLD_DIR`** — shared scaffolding: the engine (`workflow/fsm.py`), this
  prompt, per-agent context (`context/*.md`), `constraints.md`, and the
  `validation/` framework (schemas, examples, validators).
- **`$REPO_ROOT`** — repo top level. Repo-shared inputs: `constraints/*.md`,
  `knowledge/*`, `networkNodes/*`.

Resolve every path against the correct anchor. When in doubt: artifacts you
**produce** / run-specific inputs → `$MISSION_DIR`; generic role/engine files →
`$SCAFFOLD_DIR`; repo-wide constraints/knowledge/snapshots → `$REPO_ROOT`.

Invoke the engine (used throughout; abbreviated `FSM` below):

```bash
FSM="python3 $SCAFFOLD_DIR/workflow/fsm.py --mission-dir $MISSION_DIR"
```

---

## (0) Traceability

For every state, print: the input provided, each intermediate processing step,
and the output (artifacts + the typed `AgentResult` envelope).

---

## (1) Control Plane — how the loop runs

The workflow is a finite-state machine. The ONLY legal transitions:

```
PLANNING -> CODING -> ANALYZING -> VERIFYING -> SEMANTIC_EVALUATION -> ACCEPT_PASS -> REPORTING -> TICKET -> DONE
                                            │                      ├-> SEMANTIC_REVIEW/CONTINUE -> CODING (retry, iteration+1) or RCA (iterations spent)
                                            │                      └-> SEMANTIC_REJECT / RCA     -> RCA
                                            └-> CONTINUE (FAIL+RELIABLE / UNRELIABLE / INCONCLUSIVE) -> RCA
RCA -> CONTINUE (fixable, not Nth) -> FIX_VALIDATION -> APPROVED -> CODING (next iteration, iteration+1)
    └-> STOP / Nth attempt         -> TICKET -> DONE                └-> REJECTED -> TICKET -> DONE (HARD STOP)
```

Three deterministic engineering-confidence gates sit in this graph; the engine
routes on their machine-checkable verdict (re-read from disk), never on an LLM
claim:

- **VERIFYING** gates the Analyzer. The Analyzer (LLM) interprets evidence and
  forms a conclusion; the Verifier (deterministic) checks only whether that
  conclusion is sufficiently supported by the contract + cited evidence. Routing:
  analyzer `PASS` confirmed `RELIABLE` → SEMANTIC_EVALUATION (the independent
  semantic challenge); everything else (FAIL+RELIABLE, any UNRELIABLE,
  INCONCLUSIVE) → RCA.
- **SEMANTIC_EVALUATION** (V5.0) is a SECOND, independent gate that runs ONLY on a
  PASS the Verifier already found RELIABLE. It adds the orthogonal question:
  *"even if the Analyzer output is structurally valid and passed the deterministic
  reliability check, does its reasoning actually connect the observed evidence to
  the conclusion?"*. The Semantic Evaluator (LLM, `semantic_evaluator.py`) scores
  reasoning against a versioned rubric; `validate_semantic_evaluator.py`
  (deterministic) enforces its hard invariants; and the
  **Confidence/Evidence/Semantic Gate** (`confidence_evidence_semantic_gate.py`,
  deterministic) combines analyzer verdict + verifier reliability + evidence
  completeness + confidence + semantic result into ONE route written to
  `results/gate-decision.json`. Routing (engine re-reads the gate route):
  `ACCEPT_PASS` → REPORTING; `SEMANTIC_REVIEW`/`CONTINUE` → CODING (retry,
  iteration+1) while iterations remain, else RCA; `RCA` (semantic reject, or
  evaluator UNAVAILABLE once attempts are spent) → RCA. The Semantic Evaluator may
  REDUCE trust in a PASS (block REPORTING) but NEVER creates a PASS or flips a FAIL
  — `feature_verdict` is the analyzer verdict copied through unchanged. An
  evaluator failure is a well-formed `status=UNAVAILABLE` and is NEVER
  auto-trusted (deterministic fallback: CONTINUE while retries remain, RCA once
  exhausted). See `$SCAFFOLD_DIR/validation/README.md → "Semantic Evaluation Layer
  (V5.0)"` (read-once invariant) and `context/test-semantic-evaluator-context.md`.
- **FIX_VALIDATION** gates the RCA Analyzer. RCA (LLM) says *why* it failed and
  PROPOSES a fix but may NOT apply it. The Fix Validator (deterministic) decides
  whether the change is SAFE to retry via four checks — change-delta bounding,
  oscillation detection, static MO rules, fix-to-RCA consistency. Routing:
  `APPROVED` → CODING (apply + iteration+1); `REJECTED` → TICKET (hard stop; the
  rejection report becomes a ticket input). `APPROVED` = *allowed to be tested*,
  not *proven correct* — the next Coder+Analyzer independently decide if it worked.

You MUST NOT reproduce this routing from memory. Drive it with the engine.

### Execution-layer enhancement — the Command Execution Sub-Loop (inside CODING)

The FSM above is unchanged; this lives entirely *within* CODING. The Coder is
adaptive (each command depends on the previous node response), so validation is at
**command** granularity. For every command, three per-command gates fire in a fixed
order *before* execution — an execution-layer addition beneath the state machine,
not a new top-level state:

```
PLANNING  →  allowed_mos.json (security scope) + milestone_state.json (progress)
   │
CODING ──┐  (one cycle PER COMMAND, repeated until the plan is executed)
         │   Command Contract
         │        ↓
         │   C1 Command Schema Validator   — BLOCKING (malformed ⇒ fix, no exec)
         │        ↓
         │   C2 Command Security Validator  — BLOCKING ("safe & authorized?")
         │        ├── REJECTED ⇒ NO EXECUTION, record block, sub-loop stops
         │        ↓ APPROVED
         │   C3 Command Integrity Auditor   — PASSIVE  ("implements the step?")
         │        │  quality_score + alignment; NEVER blocks (even CRITICAL)
         │        ↓
         │   Executor runs EXACTLY ONE command → stdout/stderr/exit_code
         │        ↓
         │   command_history_attempt_<it>.jsonl  +  metrics.command_loop
         │        ↓
         └── orchestrator inspects response, advances milestone_state on
             execution evidence, Coder generates the next command
```

Invariants (do not relax): **(1)** Security is the ONLY blocker —
`SECURITY_REJECTED → NO EXECUTION` (never reject-then-run); it ends the sub-loop and
routes to TICKET. **(2)** Integrity is PASSIVE — records `quality_score`/alignment,
never stops a command, never judges whether the feature worked. **(3)** The
orchestrator (not the Auditor) advances `milestone_state.json`, on real execution
evidence. **(4)** `allowed_mos.json` + `milestone_state.json` are PLANNING-authored
and IMMUTABLE during CODING.

Driver: `$SCAFFOLD_DIR/validation/subloop_driver.py` (C1→C2→C3 gate, then
driver-owned execution of the approved command + audit trail; no caller-supplied
`--exec-out`/`--exit`). The **CODING context file** has the exact per-command invocation.

### Execution-layer enhancement — the Controlled Plan Deviation Sub-Path (inside CODING)

The FSM graph is UNCHANGED; this lives *within* CODING, beneath the command
sub-loop. It is the intra-attempt, self-healing (ReAct) path: on a command failure
the Coder may adapt the plan — but only as *controlled plan mutation*, never free
replanning. Governing rule:

> **Dynamic planning is controlled plan mutation, not unrestricted replanning.**
> The Coder may PROPOSE a deviation only when supported by execution evidence;
> deterministic validators decide whether it is permitted. The test objective,
> mandatory evidence, security constraints, and pass/fail criteria CANNOT be
> changed through a local deviation — any such change returns to the Planner.

Three plan states form the audit trail: `original_test_plan.json` (immutable
intent) → `active_plan.json` (currently authorized; mutable ONLY here,
revision-tracked) → `results/deviation_history.jsonl` (append-only). On a captured
failure the driver `$SCAFFOLD_DIR/validation/deviation_driver.py` runs D1→D6:

```
command fails → collect evidence → classify failure
   │  (only PLAN_GAP / PARAMETER_APPLICATION_FAILURE are deviation-eligible)
   ▼
Coder emits ONE request_plan_deviation (proposes; never commits)
   ▼
§C4 Deviation Validator (6 deterministic checks: eligibility · evidence ·
     objective-preservation · scope[LOCAL/STEP only] · mutation-limits · oscillation)
   ├── REJECT → NO mutation, NO execution → route PLANNER | RCA | COLLECT_EVIDENCE | NORMAL
   ▼ APPROVE
orchestrator commits active_plan revision+1  →  §C5 Plan Integrity + §C6 Impact
   ├── REJECT → discard revision (revert) → RCA
   ▼ PASS
re-enter the command gates on the new action: C1 → C2 SECURITY → C3 → Executor
```

Invariants (do not relax): **(1)** Security is still the ONLY command blocker — an
APPROVE never bypasses C2; the approved action re-runs the full C1→C2→C3 sub-loop.
**(2)** The Coder PROPOSES; only the driver/orchestrator commits an `active_plan`
revision (same ownership model as the Fix Gate). **(3)** A deviation NEVER
increments the engineering iteration (N); it is bounded by the `mission.env` caps
(`MAX_DEVIATIONS_PER_ATTEMPT/_PER_STEP`, `MAX_PARAMETER_CHANGES_PER_DEVIATION`,
`MAX_STEPS_AFFECTED_PER_DEVIATION`, `OSCILLATION_THRESHOLD`) the AI may not widen —
bounded ReAct, one proposal per failure. **(4)** Objective/scope/criteria/required-
evidence changes, or MILESTONE/GLOBAL scope, are NOT deviations → REJECTED → Planner.
**(5)** Recovery is not hiding failure — the original failure + deviation stay in the
record (`RECOVERED_BY_DEVIATION`, not a silent PASS); ANALYZING independently judges
whether the original objective is still answered.

The **CODING context file** has the exact proposal shape and driver invocation.

### Reasoning-layer enhancement — the Planner & RCA Quality Pipelines

Like the command sub-loop, these are enhancements *inside* existing states, not new
states; the FSM graph is unchanged. Two LLM-heavy agents — the **Test Planner**
(PLANNING) and **Test RCA Analyzer** (RCA) — run an internal "multi-perspective
sampling + Critic reflection" pipeline between their own §1a INPUT and OUTPUT gates:
generate several candidates, filter with deterministic semantic guardrails, score +
select the best *eligible* one, Critic review, exactly one bounded refinement, then
the normal OUTPUT gate.

```
PLANNING: input gate → [P0 context → P1 sample×3 → P2 guardrails → P3 score →
          P4 critic → P5 one refinement → P6 quality gate] → §1.9 plan OUTPUT gate → baseline
RCA:      input gate → [R0 evidence pkg → R1 sample×3 → R2 evidence guardrails →
          R3 score → R4 critic → R5 one refinement → R6 quality gate] → RCA OUTPUT gate → routing
```

Invariants (do not relax): **(1)** The pipeline NEVER replaces the authoritative
gates — `results/test-plan.json` is still gated by `validate_test_planner.py`,
`results/rca-output.json` by `validate_test_rca_analyzer.py`, and the Fix Validator
remains the SOLE fix authorizer; the quality gate only checks the pipeline's own
bookkeeping. **(2)** The score never overrides a hard (`ERROR`) guardrail — such a
candidate is INELIGIBLE regardless of score. **(3)** Exactly one refinement pass.
**(4)** The immutable baseline is built only AFTER the final plan passes the §1.9
OUTPUT gate. **(5)** Sampling is reasoning-only (never fans out node execution or
shared state). **(6)** Fallback runs the SAME mandatory guardrails; a blocking
failure → `status=STOP`.

```bash
# PLANNING, P6 (before the §1.9 plan output gate)
python3 $SCAFFOLD_DIR/validation/validate_planner_quality.py \
  --output $MISSION_DIR/results/planner-quality/planner-final-quality.json
# RCA, R6 (before the RCA output gate)
python3 $SCAFFOLD_DIR/validation/validate_rca_quality.py \
  --output $MISSION_DIR/results/rca-quality/rca-final-quality.json
```
Each state's context file (and `validation/README.md` “Quality Pipelines”) has the
stage-by-stage detail. The engine still routes only on the authoritative OUTPUT
gates and the Fix Validator — a passing quality gate is a precondition, not a route.

### Bootstrap (once, at the start)

```bash
$FSM init --max-iterations ${N} --workflow-id ${WORKFLOW_ID}
```

(`${WORKFLOW_ID}` comes from `mission.env`.) Creates `state/workflow-state.json`
(the single source of truth for where the workflow is) and prints the first state.

#### Step 1.3 — Initialize Workflow Metrics (before Agent 1 / the retry loop)

Immediately after `init`, ensure the authoritative structured observability
record `results/metrics.json` exists (its initial shape is
`$SCAFFOLD_DIR/validation/metrics.example.json`), then set
`workflow.workflow_id = ${WORKFLOW_ID}`, `workflow.max_attempts = ${N}`,
`workflow.started_at = <now>`, and `planner.total_milestones = 10` (Appendix A).

**Non-clobbering (MANDATORY):** `cmd_init` has ALREADY seeded `results/metrics.json`
from the example AND run the live memory health `--sync-metrics` bootstrap (§1.2),
so `metrics.memory.available` / `metrics.memory.computed_at` are ALREADY populated
from the live probe at this point. Do NOT re-copy the example over an existing
metrics file — that would reset `memory.available` to the example's pessimistic
`false` and wipe the init-synced `computed_at`, making the Planner read a stale
`available=false` and skip retrieval. Copy the example ONLY when the file is ABSENT
(mirroring `cmd_init`'s own `[[ ! -f ]]` guard); when it already exists, PRESERVE it
and edit ONLY the four initialization fields above in place. Never touch the
`memory.*` block here — it is owned by the §1.2 bootstrap.

```bash
# Copy the example ONLY if metrics.json does not already exist (cmd_init normally
# created+synced it). Never overwrite the init-synced memory.* block.
[[ -f $MISSION_DIR/results/metrics.json ]] \
  || cp $SCAFFOLD_DIR/validation/metrics.example.json $MISSION_DIR/results/metrics.json
# Then set ONLY the workflow init fields in place (leave memory.* untouched):
#   workflow.workflow_id, workflow.max_attempts, workflow.started_at,
#   planner.total_milestones
python3 $SCAFFOLD_DIR/validation/validate_metrics.py --validate \
  --metrics $MISSION_DIR/results/metrics.json          # PASSIVE: OBSERVED, exit 0
```

`metrics.json` is the structured AUDIT RECORD; the DERIVED SUMMARY
`results/health_score.json` is written once, deterministically, only at termination
(§4b) — keep them separate. This layer is **PASSIVE**: it sits on top of §0
traceability and NEVER blocks or routes (`validate_metrics.py` always exits 0);
routing stays with the BLOCKING gates, the Verifier, and the engine.

**Update discipline (MANDATORY):** write every metric IMMEDIATELY after the event
that produces it — never reconstruct at the end. A value is FROZEN once its event
occurs (Appendix B.C): a later success is NEW data, never an overwrite. A
missing/malformed component gets its PESSIMISTIC default (0 / false) and is recorded
in `workflow.missing_metrics[]` — missing never becomes "good" (Appendix B.E).

Per-event update map (the owning state updates `metrics.json` right after its event;
full ownership/timing in Appendix B.A/B.B):

| Event | metrics.json field | When |
|---|---|---|
| Planner baseline accepted (§1.9) | `planner.coverage_score` + `covered_milestones` + `milestone_evidence[]` (deterministic, Appendix A; `coverage_score = min(covered/total×100, 100)`) | end of PLANNING |
| Each command finished (sub-loop step 7b) | append to `command_loop.attempts[].commands[]`; recompute `total_commands`, `successful_commands`, and `execution_success_rate = successful/total` (aggregate, NOT an average of attempt rates) | each CODING command |
| Analyzer finished (§3.10) | `analyzer.suggested_verdict` + `confidence_score` + `confidence_justification` + `evidence_complete` + `evidence{ER0..ERn-1}` — the per-ER map, the boolean, AND the numeric `confidence_score` (0-1) + `confidence_justification` are DERIVED DETERMINISTICALLY by `populate_analyzer_evidence.py --metrics results/metrics.json --results results/results.json --plan results/test-plan.json`, run ONLY AFTER the Analyzer OUTPUT gate PASSES. The numeric confidence is the VALIDATED evidence-coverage quality (fraction of required ERs satisfied over valid windows), NOT the qualitative `confidence.level` and NOT a hardcoded value; it is written ONLY when derivable (legacy / no-requirements / INCONCLUSIVE leave it absent so the gate keeps failing closed). The Analyzer emits `results.json.evidence_coverage` keyed to the promoted plan's `evidence_requirements[]`; the orchestrator NEVER hand-sets `evidence`/`evidence_complete`/`confidence_score` | end of ANALYZING |
| Semantic evaluation + gate decided | `semantic_eval.{status,semantic_verdict,consistency_score,hallucination_risk,raw_confidence,semantic_adjusted_confidence,unsupported_claim_count,missing_evidence,evaluator_available,failure_type,evaluator_version,gate_decision}` (copied VERBATIM from `results/semantic-evaluation.json` + `results/gate-decision.json`; the LLM computes none of it; UNAVAILABLE/missing → pessimistic, recorded in `workflow.missing_metrics[]`) | end of SEMANTIC_EVALUATION |
| Log-download record written (§3.D) | `analyzer.log_download_success` (from the per-attempt record; pessimistic default on any failure) | after download |
| Memory retrieved for Planner/RCA (§1.4 / §RCA.-1) | `memory.{retrieval_attempted,retrieval_success,retrieval_latency_ms,candidate_count,selected_count,retrieval_ids,similarity_scores,applicability,contradictions,memory_used_by_planner\|memory_used_by_rca}` (copied verbatim from the retrieval record; the LLM computes none of it) | end of PLANNING / start of RCA |
| Episode stored (§(6)) | `memory.{memory_stored,memory_store_id}` (false on skip/failure — graceful degradation) | end of run, after TICKET/REPORTING |

Re-run `validate_metrics.py --validate --metrics results/metrics.json --iteration <n>`
after any metric-producing event (PASSIVE consistency check; it reports findings but
always exits 0). **Command success ≠ feature success**: `exit_code=0` is execution
health only; the feature verdict is owned by ANALYZING/VERIFYING (Appendix B.D).

#### Step 1.2 — Bootstrap the Episodic Memory Layer (PASSIVE, advisory, never a gate)

Immediately after metrics init (and before the execution loop), probe the shared
**Episodic Memory Bank** once. It wraps AROUND the Planner → Coder →
Analyzer/Verifier → RCA → Fix-Validator loop. Governing rule (reused below):

> **Episodic memory is advisory historical evidence, NOT authoritative system
> state.** Retrieved memories may *inform* the Planner and RCA only after
> relevance/applicability checks, and every memory-derived assumption is validated
> against current live state, current logs, feature constraints, and the
> deterministic validators. **Live state always overrides episodic memory.** Memory
> informs agents; memory never determines a verdict, authorizes a fix, advances a
> milestone, or bypasses a gate.

Source precedence:
`live_node_state > current_logs > feature_doc/constraints > episodic_memory > general_knowledge`.
The bank lives OUTSIDE the mission so episodes are reused across missions:
`$REPO_ROOT/knowledge/episodic-memory/` (`MEM="$REPO_ROOT/knowledge/episodic-memory"`).

```bash
python3 $SCAFFOLD_DIR/validation/memory_bank.py health --store "$MEM" \
  --out $MISSION_DIR/results/memory/health.json \
  --sync-metrics $MISSION_DIR/results/metrics.json     # PASSIVE: always exit 0;
                                                        # also seeds metrics.json.memory
python3 $SCAFFOLD_DIR/validation/validate_memory_episode.py \
  --health $MISSION_DIR/results/memory/health.json       # OBSERVED, exit 0
```

The `--sync-metrics` flag seeds `metrics.json.memory` DETERMINISTICALLY from the
health record (`available` true only when store AND embedding both responded,
plus `bootstrap_error`, `computed_at`) — so downstream consumers never read a
stale availability flag from `metrics.example.json`. It touches ONLY those
bootstrap-owned fields and leaves all retrieval/storage fields intact; if the
metrics file is missing it skips quietly (non-fatal). Do NOT hand-edit
`metrics.json.memory.available` — the flag MUST come from this live probe.
**Graceful degradation (Appendix D):** `available=false` is a normal, non-fatal
outcome — skip Planner retrieval (§1.4), RCA retrieval (§RCA.-1), and §(6) episode
storage, and proceed. `memory.*` is PURELY ADDITIVE and PASSIVE: it NEVER
contributes to `workflow_health_score`, the feature verdict, reliability, or
routing, and an unavailable/missing memory layer is never a favourable default.

### Execution loop (follow literally until `"terminated": true`)

1. **Ask the engine for the current state and its needs:** `$FSM current`
   — returns `current_state`, the `agent` to embody, `iteration`,
   `required_artifacts_to_leave`, and the exact `result_envelope_path` to write.
2. **Reason ONLY as that one agent, for that one state.** Load that state's
   context (see §2) and do the work, producing the state's artifacts.
3. **Emit the typed `AgentResult` envelope** to the `result_envelope_path`,
   conforming to `$SCAFFOLD_DIR/workflow/agent-result-schema.json`:
   ```json
   {
     "agent": "<agent for this state>",
     "state": "<current_state from the engine>",
     "status": "PASS | CONTINUE | STOP | COMPLETE",
     "iteration": <iteration from the engine>,
     "artifacts": ["results/..."],
     "evidence": [{"source": "...", "detail": "..."}]
   }
   ```
   `status` is your *reasoning output* — you propose it, you do NOT act on it. A
   `PASS` with empty `evidence` is rejected (NO EVIDENCE → NO PASS).
4. **Hand back to the engine:** `$FSM advance --from <current_state> --result <result_envelope_path>`
   — it validates the envelope, enforces required artifacts, computes the next
   state, rejects any illegal move, persists state, checkpoints, and prints next.
5. Repeat from 1.

### Hard rules (enforced by the engine, not by trust)

- `advance --from` must match the engine's current state, or it is rejected. You
  cannot skip, reorder, or jump states.
- Missing/empty required artifacts → leaving the state is rejected.
- Iteration counting is the engine's. A new attempt begins only when the engine
  routes `FIX_VALIDATION -> CODING` (an APPROVED fix). You never increment it.
- `${N}` is enforced by the engine: on the Nth failed attempt it routes
  `RCA -> TICKET` instead of looping.

### Resume after interruption

Do NOT restart. Run `$FSM resume` — it reads `state/workflow-state.json` + the
last checkpoint and tells you the exact state to continue from. Immutable
artifacts in `results/` are your record of what already happened.

---

## Test Parameters

| Parameter | Value | Description |
|-----------|------:|-------------|
| N | 3 | Max retry iterations (passed to `fsm.py init --max-iterations`). |
| MAX_ALLOWED_PARAM_CHANGES | 3 | Fix Gate: max distinct `(MO, parameter)` changes allowed between `original_test_plan.json` and the proposed plan. |
| OSCILLATION_THRESHOLD | 1 | Fix Gate: max A→B→A toggle count for one parameter across consecutive iterations before rejection. |

Substitute the table value wherever `${Parameter}` appears. The two Fix-Gate
limits are orchestrator-owned constants read from `mission.env` by
`fix_validator.py`; they are never AI-generated and the AI may not widen them.

---

## (1a) Validation Gate Protocol (shared — applies to EVERY state)

Every state runs the SAME gate pattern, defined ONCE here; the per-state context
file supplies only the three script invocations and that state's acceptance
criteria. All validators live in `$SCAFFOLD_DIR/validation/` (run with `python3`).
`--iteration <attempt>` (where shown) is the `iteration` from `$FSM current`.

1. **Regenerate the INPUT manifest FIRST** via the state's `generate_*_input.py`
   (it is GENERATED — never hand-edit it).
2. **INPUT gate (BEFORE the work):** run `validate_* --input`. Do not start until
   it passes. On `INPUT_INVALID`, do NOT proceed — emit the envelope with the
   state's fallback status (`STOP`, or for ANALYZING `CONTINUE`/`INCONCLUSIVE`)
   and the returned reason. Change nothing in the live environment.
3. **Do the work** and emit the artifacts + typed `AgentResult` envelope.
4. **OUTPUT gate (AFTER the output artifact):** run `validate_* --output`. Accept
   the output only when it passes.
5. **On `REJECT`:** regenerate the output with the violations appended, re-run the
   OUTPUT gate, and record each failure against the M (validation-retry) budget
   via `validation_retry_policy.py --failure-class INPUT_VALIDATION_FAILED | OUTPUT_VALIDATION_FAILED`.
   A validation retry NEVER consumes an engineering iteration (N). After M
   failures, fall back to `status = STOP` rather than passing a bad artifact on.

---

## (2) Per-state instructions (externalized)

Execute a state ONLY when the engine routes you to it. Do NOT pre-read other
states. When `$FSM current` hands you a state, load that state's context file and
nothing else — it has the files to read, artifacts to produce, envelope status,
and the state's concrete gate commands + criteria (applied via §1a).

| Engine state | Agent | Context file (under `$SCAFFOLD_DIR/context/`) |
|---|---|---|
| PLANNING | `test-planner` | `test-planner-context.md` |
| CODING | `test-coder` | `test-coder-context.md` |
| ANALYZING | `test-analyzer` | `test-analyzer-context.md` |
| VERIFYING | `test-verifier` | `test-verifier-context.md` |
| SEMANTIC_EVALUATION | `test-semantic-evaluator` | `test-semantic-evaluator-context.md` |
| REPORTING | `test-report-generator` | `test-report-generator-context.md` |
| RCA | `test-rca-analyzer` | `test-rca-analyzer-context.md` |
| FIX_VALIDATION | `test-fix-validator` | `test-fix-validator-context.md` |
| TICKET | `test-ticket-generator` | `test-ticket-generator-context.md` |

Each context file names the role's constraints file under `$REPO_ROOT/constraints/`
that you MUST obey. (FIX_VALIDATION is a DETERMINISTIC gate — no LLM constraints
file; its rules live in `fix_validator.py` + the §1a protocol.) SEMANTIC_EVALUATION
is a hybrid: the Semantic Evaluator is an LLM step (`semantic_evaluator.py` + the
versioned rubric/prompt), but its routing is owned by the DETERMINISTIC
Confidence/Evidence/Semantic Gate (`confidence_evidence_semantic_gate.py`) whose
`route` the engine re-reads from `results/gate-decision.json` — never an LLM claim.

---

## (3) Reliability gate (end of run)

After `"terminated": true`, run `$FSM gate`. Overall reliability is a **gate, not
an average**: PASS only when `workflow_integrity`, `execution_integrity`,
`evidence_completeness`, `analysis_reliability`, and `contract_verification` are
ALL PASS. Report the engine's final `verdict` (from `state/workflow-state.json`)
together with the gate result.

### (4b) Finalize Workflow Metrics + Health Score (once, at termination)

Also after `"terminated": true`, finalize the engineering-confidence layer. This is
the ONLY place `health_score.json` is written, and it is written DETERMINISTICALLY
from the already-populated `metrics.json` — never re-derived or hand-authored by an
LLM. Order (Appendix B.F): update `final_status` → consistency-validate → compute +
write.

```bash
# 1. record the terminal outcome (verdict is the engine's, from workflow-state.json)
#    set metrics.final_status.{test_verdict, workflow_status, completed_attempt, computed_at}
# 2. PASSIVE consistency validation (schema + engineering-sense) before scoring
python3 $SCAFFOLD_DIR/validation/validate_metrics.py --validate \
  --metrics $MISSION_DIR/results/metrics.json
# 3. deterministic health calc + write BOTH metrics.workflow_health_score and health_score.json
#    V5 formula (semantic evaluation is now a first-class gate). The V5 formula adds an
#    INDEPENDENT semantic_consistency dimension and an evidence-adjusted confidence term; it does
#    NOT double-count (semantic consistency is NOT multiplied back into the confidence term here).
#    If the semantic evaluator was UNAVAILABLE for the run, semantic_consistency takes its
#    PESSIMISTIC default (0) and is recorded in missing_metrics — never a favourable default.
python3 $SCAFFOLD_DIR/validation/validate_metrics.py --finalize \
  --metrics $MISSION_DIR/results/metrics.json \
  --health  $MISSION_DIR/results/health_score.json --formula v5
```

```
coverage                     = planner.coverage_score                      (0-100)
execution_rate               = execution_success_rate × 100                (0-100)
log_ok                       = 100 if log_download_success else 0          (0 or 100)
semantic_consistency         = semantic_eval.consistency_score             (0-100; pessimistic 0 if UNAVAILABLE/missing)
evidence_adjusted_confidence = semantic_adjusted_confidence × 100          (0-100; falls back to raw confidence when no semantic adjust)
score = 0.20×coverage + 0.25×execution_rate + 0.10×log_ok
      + 0.25×semantic_consistency + 0.20×evidence_adjusted_confidence
```

The V5 weighting avoids double-counting: `semantic_consistency` is an INDEPENDENT
dimension and `evidence_adjusted_confidence` is the confidence term (semantic
consistency is NOT multiplied back into it). `semantic_adjusted_confidence`
(= immutable `raw_confidence` × `consistency_score`/100) is an OPERATIONAL
adjustment, NOT empirical calibration — true calibration (ECE/Brier) is measured
OFFLINE by the Correlation Auditor, never during a live run.

**Health is a WORKFLOW-QUALITY indicator, NOT the feature verdict** (Appendix B.G):
a `FAIL` with reliable execution + strong evidence can score HIGH, and a `PASS` with
poor execution/evidence can score LOW. It answers *"can we trust the result, and
why?"* — a different question from PASS/FAIL. The Ticket Generator (§T) must report
the feature result and the health score as SEPARATE lines, never implying a high
score means the feature passed.

> **Appendix B — Engineering-Confidence Measurement Contract** (metric ownership
> B.A, timing B.B, immutability B.C, command-vs-test-success B.D, missing-metric
> pessimistic defaults B.E, consistency-before-scoring B.F, health≠verdict B.G) is
> the formal orchestrator contract for this layer. It lives in
> `$SCAFFOLD_DIR/validation/README.md → "Appendix B"` (read once, apply throughout).

### Appendix A — The 10 coverage milestones (deterministic coverage)

Coverage is computed deterministically, not self-assigned by the LLM:
`coverage_score = min( covered_milestones / total_applicable_milestones × 100, 100 )`,
and every covered milestone MUST cite its evidence (the plan step / artifact that
covers it); an uncovered milestone has `evidence = null`. The `min(...,100)` cap
keeps any optional "both required MOs explicitly checked/configured" bonus from
exceeding 100.

| ID | Milestone |
|----|-----------|
| M1 | Preconditions (node/UE/server reachable, cells present) |
| M2 | Network configuration (cell topology per `feature.md`, e.g. a CA pair on different ssbFrequency) |
| M3 | Required MO validation (every `mo_dependencies` entry checked) |
| M4 | Cell configuration (feature preconditions from `feature.md` applied, e.g. PCell/SCell power delta + barring) |
| M5 | UE preparation (detach / airplane prep) |
| M6 | Logging (trace started BEFORE attach) |
| M7 | UE attachment (UE on PCell over 5G) |
| M8 | Traffic (DL iPerf3 flowed, real bitrate captured) |
| M9 | Feature-specific verification (the pass/fail check defined in `feature.md`'s Verification Criteria, e.g. barred cell excluded as SCell) |
| M10 | Evidence collection (log downloaded + decompressed + read) |

### (6) Episode Builder — extract a reusable episode (once, at termination; PASSIVE)

After §4b, and ONLY when `metrics.memory.available` is true, extract AT MOST ONE
reusable episode from the completed mission and offer it to the shared bank. This
is how the system "remembers across missions". It is PASSIVE: a storage failure is
non-fatal and never changes the run outcome.

**Do NOT store every PASS.** Store an episode ONLY when there is something reusable:
a feature failure with a validated root cause (`FAILURE_EPISODE`), a Fix-Validator
or deviation/plan-integrity **rejection** (`REJECTED_FIX` — often more valuable than
a success, because it tells a future Planner "we tried this; don't repeat it"), or a
resolution a later test actually **validated** (`VALIDATED_RESOLUTION`). A clean PASS
with no failure, no rejected fix, and no validated resolution is NOT store-worthy —
skip it (the store gate enforces this).

The episode keeps three things DISTINCT so an inference is never recorded as a fact:
`observed_evidence` (what the log/MO showed) · `root_cause` (the inference, with its
own `confidence` + `category`) · `resolution` (what a later VALIDATED test/gate
proved). Do NOT store directly from LLM output — build a candidate, then let the
deterministic gates authorize storage.

```bash
# 1. Build a candidate from the run's VALIDATED artifacts (analyzer/RCA/fix-validator
#    outputs, deviation history). Write episode-candidate.json conforming to
#    episodic-memory-schema.json (see validation/episodic-memory.example.json).
# 2. INPUT gate — schema + fact/inference/validated distinction + store-worthiness:
python3 $SCAFFOLD_DIR/validation/validate_memory_episode.py \
  --input $MISSION_DIR/results/memory/episode-candidate.json --store-worthiness
# 3. STORE gate — re-check, validate evidence + resolution, assign trust, then append:
python3 $SCAFFOLD_DIR/validation/validate_memory_episode.py \
  --output $MISSION_DIR/results/memory/episode-candidate.json \
  --validate-evidence --validate-resolution --store "$REPO_ROOT/knowledge/episodic-memory"
```

Only a candidate that PASSES both gates is written. Trust starts at `VALIDATED` only
when BOTH evidence and resolution validated; otherwise `CANDIDATE`. Record
`memory.{memory_stored, memory_store_id}` in `metrics.json` (false on skip/failure).

### Appendix D — Episodic Memory graceful degradation (MANDATORY — never a single point of failure)

The memory layer is an ENHANCEMENT to engineering confidence, never a dependency of
the workflow. Each failure mode degrades silently and the run continues:

```
memory store/embedding unavailable (§1.2)  → metrics.memory.available=false
                                            → skip retrieval (§1.4/§RCA.-1) + storage (§6)
                                            → continue the normal workflow
retrieval error / empty bank                → selected=[]; agent runs on its ordinary context
retrieved memory contradicts live state     → candidate CONTRADICTED, excluded from Top-20
                                              (live_state ALWAYS overrides episodic memory)
episode storage error                        → metrics.memory.memory_stored=false; mission still completes
```

Invariants: memory NEVER contributes to `workflow_health_score`, the feature
verdict, reliability, or routing; an unavailable/missing memory layer is NEVER a
favourable default; the LLM NEVER computes similarity, applicability, contradiction,
or any memory score — those are deterministic and orchestrator-owned
(`memory_bank.py`). Every memory tool exits 0 by design.
