# Agent Validation (Engineering Confidence)

Engineering-confidence guardrails for the agent pipeline. Downstream agents depend on upstream
artifacts, so each agent's **inputs** and **outputs** are machine-validated. This directory
covers the full pipeline: **Agent 1 — Test Planner**, **Agent 2 — Test Coder**,
**Agent 3 — Test Analyzer**, **Agent 4 — Test Report Generator**,
**Agent 5 — Test RCA Analyzer**, and **Agent 6 — Test Ticket Generator**.

Between the Analyzer and the routing branch sits the **Verification Gate (Test Verifier)** — a
deterministic validator step, **not an LLM agent** (no prompt, no constraints/context file, no
generative reasoning), so it is not counted in the agent numbering. The Analyzer explores and
interprets evidence and owns all log parsing and the test conclusion (`analyzer_verdict`); the
Verification Gate then deterministically checks only what the Analyzer output gate cannot: that
`analyzer_verdict` is copied through unchanged, that every referenced claim exists in the analyzer
output, **contract-completeness** (every `pass_criteria[].criterion` in the real test plan maps to a
claim; RELIABLE requires each verified), and the **reliability/routing** decision
(`verification_status` ∈ {RELIABLE, UNRELIABLE, INCONCLUSIVE}). It deliberately does NOT repeat the
analyzer output gate's internal well-formedness checks and does NOT re-parse the trace.
`validate_test_verifier.py` takes `--analyzer <analyzer_output.json>` and `--contract <test-plan.json>`
for the cross-checks.

Between the RCA Analyzer and the next Test Coder iteration sits a second deterministic step, the
**Fix Gate (Fix Validator)** — also **not an LLM agent**. The RCA Analyzer may *propose* a fix but
cannot *apply* it; the Fix Validator deterministically decides whether the proposed change is safe to
enter the retry loop (bounded change-delta, no oscillation, no static MO-rule violation, and
attributable to the RCA suggestion). `fix_validator.py` takes `--rca`, `--original`, and `--previous`
for its cross-checks. See the **Fix Validator (Deterministic Fix Gate)** section below.

## Test Planner Validation

Every downstream agent
depends on the test plan, so both the planner's **inputs** and **outputs** are machine-validated.

## Approach

- **Structured output, strictly schema-checked.** The planner emits a structured object
  (`results/test-plan.json`) in addition to the human-readable `results/test-plan.md`. A strict
  JSON Schema (draft 2020-12, `additionalProperties: false`) defines the contract, and
  `validate_test_planner.py` post-validates it. On failure the controller retries the planner with
  the error list, or falls back to a safe `STOP`. This eliminates a whole class of format
  hallucinations, the same way `strict: true` function-calling / Pydantic / Zod / Instructor /
  Outlines / Guidance would.
- The validator uses `jsonschema` (already available in this environment). No extra install
  needed. `pydantic` is optional and not required.

## Files

| File | Purpose |
|------|---------|
| `test-planner-input-schema.json`  | Contract for planner **input** (files, feature definition, MO structure, dependency chain). |
| `test-planner-input.json`         | Concrete input instance for this mission. |
| `test-planner-output-schema.json` | Strict contract for the planner's **structured output**. |
| `test-planner-output.example.json`| Reference output that passes all checks. |
| `validate_test_planner.py`        | Runs structural + semantic validation for input and/or output. |

## Input validation (before the planner starts)

- **A. Required files** — feature doc, planner constraints, planner context, MOBasic, required node snapshots.
- **B. Readability** — confirmed on disk: exists, readable, non-empty (not just an asserted flag).
- **C. Feature definition** — objective, expected behavior, method, pass/fail criteria all present.
- **D. Constraints** — no contradictory mandatory constraints.
- **E. MO structure** — MO names/relationships syntactically valid; snapshots flagged `reference_only`.
- **F. Dependency chain** — feature → functionality → network objects → MOs → UE config → traffic → evidence.
  Any link not `established` ⇒ `INPUT_INVALID` (the planner must not invent it).

## Output validation (after the plan is drafted)

Structural: required fields, correct types, arrays are arrays, no unexpected fields,
`status ∈ {PASS, CONTINUE, STOP}`.

Semantic:
1. Every test step has an expected result and evidence (Step → Action → Expected Result → Evidence).
2. Every MO dependency references a check-and-create step that actually exists.
3. `reference_only` (snapshot) values must be confirmed by a `live_check` step — snapshots are never live truth.
4. Every pass/fail criterion has an `evidence_source`.

## Usage

```bash
# input gate
python3 validation/validate_test_planner.py --input validation/test-planner-input.json

# output gate
python3 validation/validate_test_planner.py --output results/test-plan.json

# both
python3 validation/validate_test_planner.py \
  --input validation/test-planner-input.json \
  --output results/test-plan.json
```

Exit code `0` = passed, `1` = validation failure (see printed violations), `2` = usage/IO error.

---

## Test Coder Validation

The **Test Coder** (Agent 2) is the first agent that can actually modify the live environment, so
it gets very strong input validation and evidence-based output validation.

### Files

| File | Purpose |
|------|---------|
| `test-coder-input-schema.json`   | Contract for coder **input** (plan present/valid/current-iteration, required steps, required MOs, required env vars, environment reachability). |
| `test-coder-input.example.json`  | Reference input instance that passes all checks. |
| `test-coder-output-schema.json`  | Strict contract for the coder's **structured output** (status, iteration, execution, environment_changes, logs, artifacts, execution_evidence). |
| `test-coder-output.example.json` | Reference output that passes all checks. |
| `validate_test_coder.py`         | Runs structural + semantic (engineering) validation for input and/or output. |

### Input validation (before the coder modifies anything)

- **Validate test plan** — `results/test-plan.json` exists, readable, non-empty, and validates
  against `test-planner-output-schema.json` (`schema_valid`).
- **Current iteration** — the plan's `iteration` must equal the current `{attempt}`.
- **Required steps exist** — each required step id is present in the plan's `test_steps`.
- **Required MOs identified** — each MO is named, syntactically valid, and present in the plan's
  `mo_dependencies`.
- **Required environment variables exist** — `$MOSHELL_HOST`, `$MOSHELL_USER`,
  `$MOSHELL_PASSWORD`, `$RDT_HOST`, `$RDT_USER`, `$RDT_PASSWORD`, `$NODE_IP`. With `--check-env`
  the validator confirms presence in the live environment (never prints secret values).
- **Environment reachable** — Moshell connection, RDT connection, node reachable, UE available,
  live MO state readable, required cell available. Any probe not `true` ⇒ `INPUT_INVALID` and the
  coder must NOT modify the environment.

### Output validation (after execution)

The coder must NOT simply return `status = CONTINUE`. It emits a structured object validated for:

Structural: all required fields present, correct types, arrays are arrays, no unexpected fields,
`status ∈ {CONTINUE, PASS, STOP}`; every planned step has an execution status; every environment
modification has before/after state; a log file was generated; artifact paths exist.

Engineering (execution confidence):
1. **Planned Step → Executed?** — every planned step appears with an `execution_status`, and no
   step is invented (`planned=true`).
2. **Executed → Evidence exists?** — every step with `executed=true` references an
   `execution_evidence[]` entry (command + captured output).
3. **Before/after state** — every `environment_changes[]` entry carries both `before` and `after`
   live values, tied to the step that made the change.
4. **Log generated** — at least one trace log is marked generated and exists on disk.
5. **Artifacts exist** — every artifact path resolves on disk.

### Usage

```bash
# input gate (with live env-var presence probe)
python3 validation/validate_test_coder.py \
  --input validation/test-coder-input.json --iteration 1 --check-env

# output gate
python3 validation/validate_test_coder.py \
  --output results/test-coder-output.json --iteration 1
```

Exit code `0` = passed, `1` = validation failure (`INPUT_INVALID` / `REJECT`), `2` = usage/IO error.

---

## Test Analyzer Validation

The **Test Analyzer** (Agent 3) renders the PASS/FAIL verdict for the whole test, so it carries
the strongest engineering-confidence rule: **No evidence → No PASS.**

### Files

| File | Purpose |
|------|---------|
| `test-analyzer-input-schema.json`   | Contract for analyzer **input** (execution completed, log exists/correct-node/correct-iteration/readable, time window covers traffic, test conditions established, traffic ran). |
| `test-analyzer-input.example.json`  | Reference input instance that passes all checks. |
| `test-analyzer-output-schema.json`  | Strict contract for the analyzer's **evidence-backed verdict** (status, verdict, claims[claim/result/evidence], confidence). |
| `test-analyzer-output.example.json` | Reference verdict that passes all checks. |
| `validate_test_analyzer.py`         | Runs structural + semantic validation for input and/or output. |

### Input validation (before any verdict)

- **Test execution completed** — the coder finished this iteration (`test_execution.completed`).
- **Expected log exists / readable / non-empty** — confirmed on disk.
- **Correct node** — the log's `node_gnb_id` (and filename) match the mission `NODE_GNB_ID`.
- **Correct iteration** — the log's iteration equals the current `{attempt}`.
- **Required time window** — the capture window `covers_traffic`.
- **Test conditions established** — barred SCell, `connModeUeAllowedToBarredCellType=NONE`,
  PCell/SCell power delta, each confirmed with evidence.
- **Traffic actually ran** — a verdict about traffic behavior is meaningless without traffic.

### Output validation — Structural vs Semantic (made explicit)

**Structural validation** answers: *is the output well-formed?* — valid JSON, all fields present,
correct types, enum values valid, arrays are arrays, no unexpected fields.

**Semantic validation** answers: *does the verdict make engineering sense?* This is where LLM
confidence becomes engineering confidence:

1. **No evidence → No PASS** — every claim asserted `result=true` must carry at least one
   `{source, location, observation}` evidence record.
2. A **PASS verdict** requires every mandatory claim satisfied **and** evidenced.
3. `status` ↔ `verdict` consistency (PASS↔PASS, FAIL↔CONTINUE, **INCONCLUSIVE↔CONTINUE**).
4. `HIGH` confidence is rejected if any satisfied claim lacks evidence.
5. **INCONCLUSIVE** (evidence unavailable / analysis impossible, e.g. a log-download failure) is a
   first-class verdict distinct from a feature `FAIL`: it must carry `status=CONTINUE`, an empty
   `claims[]`, a `reason`, and non-`HIGH` confidence. It routes CONTINUE → Verifier (INCONCLUSIVE) →
   RCA and never reaches the Report Generator. An infrastructure/evidence failure must **never** be
   presented as a feature defect.

The canonical example: `{"status": "PASS", "claims": [{"result": true, "evidence": []}]}` passes a
loose JSON check but is **REJECTED** semantically — a PASS verdict requires ≥1 evidence record for
every mandatory pass criterion.

### Usage

```bash
# input gate
python3 validation/validate_test_analyzer.py \
  --input validation/test-analyzer-input.json --iteration 1 --node-gnb-id 1517115

# output gate
python3 validation/validate_test_analyzer.py \
  --output results/test-analyzer-output.json --iteration 1
```

Exit code `0` = passed, `1` = validation failure (`INPUT_INVALID` / `REJECT`), `2` = usage/IO error.

---

## Log Download — Graceful-Failure Boundary (workflow §3.D)

The log download is the first **external-script boundary** the Analyzer depends on. Under the
**Graceful Failure Principle**, a non-zero exit code, exception, timeout, missing/unreadable/empty
file, or malformed script output must become **structured, routable evidence** — never a workflow
crash. The orchestrator persists one per-attempt record at `results/log-download-attempt_{attempt}.json`
and this validator confirms the record is well-formed and internally consistent.

The invariant it protects (three separate judgments, never collapsed):

- `exit_code` = **execution health** (did the process run/crash?)
- `success`   = **business outcome** (did the download achieve its goal?)
- **routing** = a deterministic orchestrator decision from BOTH — never the exit code alone.

### Files

| File | Purpose |
|------|---------|
| `log-download-attempt-schema.json`            | Structural contract for the per-attempt record (chain flags, exit_code/stdout/stderr, error_type taxonomy, timestamps). |
| `log-download-attempt.example.json`           | Reference **success** record. |
| `log-download-attempt.failure.example.json`   | Reference **failure** record (a well-formed FAILED record — it PASSES the validator). |
| `validate_log_download.py`                    | Structural + semantic validation of the record. |

### Semantic rules

1. `status` ↔ `success` consistency (SUCCEEDED↔true, FAILED↔false).
2. `success=true` ⇒ every chain flag true, no `error_type`, and the decompressed `local_file` exists
   + is non-empty on disk.
3. `success=false` ⇒ at least one chain flag false **and** an `error_type` from the taxonomy
   (CONNECTION_FAILURE, AUTHENTICATION_FAILURE, REMOTE_FILE_NOT_FOUND, REMOTE_FILE_EMPTY,
   DOWNLOAD_TIMEOUT, DOWNLOAD_INTERRUPTED, DECOMPRESSION_FAILURE, LOCAL_FILE_MISSING, LOCAL_FILE_EMPTY,
   LOCAL_FILE_UNREADABLE, SCRIPT_EXECUTION_ERROR, INVALID_SCRIPT_OUTPUT).
4. `SCRIPT_EXECUTION_ERROR` is inconsistent with a clean `exit_code=0`.
5. **Pessimistic default** — a `success` that is missing/invalid, or a record that is
   unreadable/unparseable, is treated as a **FAILED download** (`unknown ⇒ not-good`), never a silent
   success.

The gate validates the **record**, not the download: a well-formed FAILED record PASSES, because a
failure captured as structured evidence is exactly the desired behaviour. It never blocks the
workflow — it only decides whether the Analyzer analyzes the log (§3.0) or emits the §3.1
INCONCLUSIVE verdict. This record is append-only/immutable per attempt (a later success writes a NEW
file; it never overwrites a prior `false` with `true`).

### Usage

```bash
python3 validation/validate_log_download.py \
  --output results/log-download-attempt_1.json --iteration 1
```

Exit code `0` = passed, `1` = `REJECT` (malformed/inconsistent ⇒ treat as FAILED), `2` = usage/IO error.

### Generalizing the boundary (every external script, not just log download)

The log-download record is the **reference implementation** of the cross-cutting
**External Script Failure Contract** (orchestrator prompt → *Graceful Failure
Principle*). The same shape applies to every other failure-prone external
boundary this workflow leans on — the RDT PowerShell traffic scripts, iPerf, the
moshell `start_log.py` / `stop_log.py`, and screencap/`adb pull`. For each:

1. The script **catches expected operational exceptions** and never raises an
   unhandled exception to the orchestrator.
2. It emits a **machine-readable result marker** (the log-download analogue is
   `LOG_DOWNLOAD_SUCCESS=True|False`), so the business outcome is explicit and is
   **not** inferred from the exit code.
3. The orchestrator captures `exit_code` + `stdout` + `stderr` + start/end time +
   any exception info into a **structured, per-attempt, immutable** record.
4. The record is **classified** (`failure_classifier.py`) into a `failure_class`
   so routing is deterministic: an external-script/evidence failure →
   `EVIDENCE_UNAVAILABLE` (→ INCONCLUSIVE, N budget, **never** a feature `FAIL`);
   node/RDT/moshell unreachable → `ENVIRONMENT_FAILURE` (recover); security
   rejection → `SECURITY_VIOLATION` (hard stop).
5. **Pessimistic default** everywhere: a missing/invalid/unparseable result is a
   **failure**, never a silent success.

The invariant the whole family protects: `exit_code` (execution health) ≠
operation `success` (business outcome) ≠ routing (deterministic engine decision
from both). A new external script becomes workflow-safe by reusing this contract,
not by adding bespoke try/except handling at the call site.

---

## Fix Validator (Deterministic Fix Gate)

Between the **RCA Analyzer** and the next **Test Coder** iteration sits the **Fix Validator** — a
deterministic gate, **not an LLM agent** (no prompt, no constraints/context file, no generative
reasoning), so it is not counted in the agent numbering. The RCA Analyzer may *propose* a fix but has
no authority to *apply* it; the Fix Validator is the sole gate that authorizes an RCA-generated change
to enter the retry loop.

Core principle: **RCA proposes → Fix Validator authorizes → Coder applies → Analyzer proves it worked.**
An `APPROVED` result means only that the change satisfies the deterministic safety boundaries; it does
NOT mean the fix is proven correct. Whether the fix actually resolves the failure is determined
afterward by the Test Coder execution and the Test Analyzer.

Inside **Agent 2 — Test Coder**, execution runs as a **Command Execution Sub-Loop**: the adaptive
coder generates and executes ONE command at a time, and each command passes three per-command gates
before the executor runs it — the **Command Schema Validator** (`validate_command.py`, BLOCKING,
well-formedness), the **Command Security Validator** (`validate_command_security.py`, BLOCKING,
safety/authorization), and the **Command Integrity Auditor** (`validate_command_integrity.py`,
PASSIVE, plan alignment). None is an LLM turn, so none is counted in the agent numbering. Security is
a hard boundary (`SECURITY_REJECTED → NO EXECUTION`); integrity only observes and records. See the
**Command Execution Sub-Loop Gates** section below.

### Files

| File | Purpose |
|------|---------|
| `fix-validator-input-schema.json`        | Contract for Fix Validator **input** (RCA output with fix suggestions, immutable original plan, previous iteration plan, proposed plan, orchestrator limits, live environment state). |
| `fix-validator-input.example.json`       | Reference input instance that passes all checks. |
| `fix-validator-output-schema.json`       | Strict contract for the Fix Validator **decision** (four checks, decision, post-apply verification). |
| `fix-validator-output.example.json`      | Reference APPROVED decision that passes all checks. |
| `fix-validator-output.rejected.example.json` | Reference REJECTED decision (multiple failed checks). |
| `fix_validator.py`                       | Runs deterministic input + output validation for the Fix Gate. |

### Orchestrator-owned safety limits

These are workflow constants set by the orchestrator, **never** AI-generated:

- `MAX_ALLOWED_PARAM_CHANGES` (default 3) — max distinct `(MO, parameter)` changes vs the immutable original plan.
- `OSCILLATION_THRESHOLD` (default 1) — max back-and-forth toggle count for the same `(MO, parameter)` before rejection.

### Input validation (before the fix is authorized)

- **RCA output** exists on disk, `status=CONTINUE`, ≥1 `fix_suggestions[]`, each referencing the
  failure or an existing hypothesis id.
- **Immutable original plan** (`original_test_plan.json`) exists — the drift baseline for Change-Delta.
- **Previous iteration plan** (`previous_iteration_plan_{n-1}.json`) exists (required once iteration > 2) — the oscillation baseline.
- **Proposed plan** (`results/test-plan.json`) exists.
- **Limits present**; **environment_state** is `live`/`coder` (never `snapshot`).
- On any missing/invalid input ⇒ `INPUT_INVALID` and the gate REJECTS deterministically
  (`FIX_VALIDATOR_INPUT_INVALID`) rather than inferring missing information.

### Output validation — the four deterministic checks

The Fix Validator compares **structured `(MO, parameter, value)` tuples**, never raw markdown lines.

1. **Change-Delta Bounding** — distinct `(MO, parameter)` changes between the immutable original and
   the proposed plan; PASS iff `<= MAX_ALLOWED_PARAM_CHANGES`. With `--original` the delta is recomputed and compared.
2. **Oscillation Detection** — parameters that return to a value used immediately before the previous
   change (A→B→A); PASS iff `oscillation_count <= OSCILLATION_THRESHOLD`. With `--previous` the toggle is recomputed.
3. **Static MO Rule Validation** — deterministic MO rules from the mission MO knowledge/constraints
   (e.g. the PCell must not be barred), not invented by the gate; PASS iff no violations. Recomputed on the proposed plan.
4. **Fix-to-RCA Consistency** — every plan change is attributable to the RCA fix suggestion; PASS iff
   no unmatched changes. With `--rca` the referenced MO/parameter set is recomputed.

`status = APPROVED` **iff all four checks PASS**; any FAIL forces `REJECTED`, and `status` must equal
`decision.status`. When APPROVED, `post_apply_verification` declares the sanity checks (e.g.
`SMOKE_ATTACH`, `SMOKE_CA_SETUP`) the Test Coder must run after applying the fix — regression is a
post-apply concern, deliberately kept out of this pre-apply deterministic gate.

### Usage

```bash
# input gate
python3 validation/fix_validator.py \
  --input validation/fix-validator-input.json --iteration 2

# output gate (with cross-checks)
python3 validation/fix_validator.py \
  --output results/fix-validator-output.json --iteration 2 \
  --rca results/test-rca-analyzer-output.json \
  --original original_test_plan.json \
  --previous previous_iteration_plan_1.json
```

Exit code `0` = passed, `1` = validation failure (`INPUT_INVALID` / `REJECT`), `2` = usage/IO error.

---

## Test Report Generator Validation

The **Test Report Generator** (Agent 4) runs only when the Analyzer returned PASS. The risk is a
report that invents a successful result, so its output is **cross-checked against the analyzer**.
Gate order: `Analyzer PASS → Analyzer Output Validator → Report Generator Input Validator →
Report Generator → Report Output Validator`.

### Files

| File | Purpose |
|------|---------|
| `test-report-generator-input-schema.json`   | Contract for report **input** (analyzer verdict=PASS, pass criteria satisfied, template/plan/execution exist). |
| `test-report-generator-input.example.json`  | Reference input instance that passes all checks. |
| `test-report-generator-output-schema.json`  | Strict contract for the report **output** (all report sections + evidence + source references). |
| `test-report-generator-output.example.json` | Reference output that passes all checks. |
| `validate_test_report_generator.py`         | Runs structural + semantic (cross-check) validation for input and/or output. |

### Input validation (before report generation)

- **Analyzer verdict = PASS** — re-read from `results/test-analyzer-output.json` on disk (not just asserted).
- **All required evidence exists** — every mandatory analyzer claim is satisfied AND evidenced.
- **All pass criteria satisfied** — each maps to a real analyzer claim (no invented criteria).
- **Report template exists** — `knowledge/template.pptx`.
- **Test plan exists** — `results/test-plan.json`.
- **Test execution information exists** — `results/test-coder-output.json`.

### Output validation (after report generation)

**Structural** — valid JSON; every mandatory report section present: Test Case ID, Test Objective,
Environment, Configuration, Procedure, Expected Result, Actual Result, PASS/FAIL, Evidence,
Conclusion; correct types; enums valid; `report.pptx` exists on disk.

**Semantic cross-check** (prevents inventing a successful result — supply `--analyzer`):
1. **Report PASS → Analyzer PASS?** report verdict/status must match the analyzer verdict/status.
2. **Report evidence → same evidence as Analyzer?** every report evidence record (source +
   location) must exist in the analyzer's evidence; the report cannot fabricate evidence.

If `--analyzer` is not supplied, the output gate **REJECTS** (the cross-check cannot be skipped).

### Usage

```bash
# input gate
python3 validation/validate_test_report_generator.py \
  --input validation/test-report-generator-input.json --iteration 1

# output gate (cross-checked against the analyzer)
python3 validation/validate_test_report_generator.py \
  --output results/test-report-generator-output.json \
  --analyzer results/test-analyzer-output.json --iteration 1
```

Exit code `0` = passed, `1` = validation failure (`INPUT_INVALID` / `REJECT`), `2` = usage/IO error.

---

## Test RCA Analyzer Validation

The **Test RCA Analyzer** (Agent 5) is the most hallucination-prone step, so it gets the strictest
evidence discipline. Every evidence record is explicitly categorized:

| Category | Meaning | Example |
|----------|---------|---------|
| `OBSERVED`  | Directly seen in a log/trace            | "SCell was configured during traffic" |
| `INFERRED`  | Deduced, not directly seen              | "the config may have resulted from MO X" |
| `CONFIRMED` | Verified against the node / a change    | "MO X was changed at 10:32:15" |
| `UNKNOWN`   | Explicitly not established              | "whether the SW implementation caused it" |

This is what stops the agent turning an inference into a fact.

### Files

| File | Purpose |
|------|---------|
| `test-rca-analyzer-input-schema.json`   | Contract for RCA **input** (plan + execution + analyzer result + logs + environment state + previous fix suggestions). |
| `test-rca-analyzer-input.example.json`  | Reference input instance that passes all checks. |
| `test-rca-analyzer-output-schema.json`  | Strict contract for the RCA **output** (failure, hypotheses, root_cause, fix_suggestions, categorized evidence). |
| `test-rca-analyzer-output.example.json` | Reference output that passes all checks. |
| `validate_test_rca_analyzer.py`         | Runs structural + semantic (Rules 1–5) validation for input and/or output. |

### Input validation (before any root-cause reasoning)

- **Failure actually occurred / Analyzer said CONTINUE** — analyzer `status=CONTINUE`,
  `verdict=FAIL`, re-read on disk.
- **Evidence exists** — ≥1 readable, non-empty log.
- **Failure belongs to the current iteration** — execution + analyzer iteration match `{attempt}`.
- **Previous fix suggestion, if any, is identifiable** — when iteration > 1, the previous
  suggestion has a path + `from_iteration`.
- Test plan / execution / analyzer files exist; environment state is live/coder-captured (never a snapshot).

### Output validation — semantic rules

1. **Rule 1** — a CONFIRMED / HIGH-confidence root cause must have CONFIRMED/OBSERVED evidence.
2. **Rule 2** — an INFERRED cause cannot be presented as confirmed (a CONFIRMED hypothesis needs
   CONFIRMED/OBSERVED evidence; a HIGH-confidence root cause cannot rest only on INFERRED/UNKNOWN
   and must name a CONFIRMED `confirmed_hypothesis_id`).
3. **Rule 3** — every fix suggestion must reference the failure or an existing hypothesis id.
4. **Rule 4** — a FEATURE_BUG classification requires stronger evidence (≥1 CONFIRMED root-cause
   evidence record; not LOW/UNKNOWN confidence). This is what keeps the agent from independently
   deciding something is a "feature bug".
5. **Rule 5** — `status = STOP` requires a final RCA report OR an explicit `terminal_reason`.

### Usage

```bash
# input gate
python3 validation/validate_test_rca_analyzer.py \
  --input validation/test-rca-analyzer-input.json --iteration 1

# output gate
python3 validation/validate_test_rca_analyzer.py \
  --output results/test-rca-analyzer-output.json --iteration 1
```

Exit code `0` = passed, `1` = validation failure (`INPUT_INVALID` / `REJECT`), `2` = usage/IO error.

---

## Test Ticket Generator Validation

The **Test Ticket Generator** (Agent 6) only operates on a **validated final RCA**, and the ticket
must not introduce information not present in the RCA. Gate order:
`Final RCA → RCA Output Validator → VALID? → Ticket Generator`.

### Files

| File | Purpose |
|------|---------|
| `test-ticket-generator-input-schema.json`   | Contract for ticket **input** (final RCA valid, root cause / evidence / impact / reproduction present, fix suggestion if applicable). |
| `test-ticket-generator-input.example.json`  | Reference input instance that passes all checks. |
| `test-ticket-generator-output-schema.json`  | Strict contract for the ticket **output** (title, description, environment, steps_to_reproduce, expected/actual behavior, root_cause, evidence, attachments, severity, confidence). |
| `test-ticket-generator-output.example.json` | Reference ticket that passes all checks. |
| `validate_test_ticket_generator.py`         | Runs structural + semantic (no-fabrication cross-check) validation for input and/or output. |

> Note: this adds optional `impact`, `reproduction`, and `severity` fields to the RCA output schema
> so the ticket can source them without inventing. They are optional for RCA in general but
> **required to be present** when a defect ticket is generated.

### Input validation (before ticket generation)

- **Final RCA = valid** — `results/test-rca-analyzer-output.json` with `status=STOP` that passed
  the RCA output validator.
- **Root cause present**, **Evidence present**, **Impact present**, **Reproduction present**.
- **Fix suggestion present if applicable** — required for a FIXABLE classification; a confirmed
  FEATURE_BUG may have none.

### Output validation (after ticket generation)

**Structural** — all ticket fields present, correct types, enums valid, attachments exist on disk.

**Semantic — the ticket must NOT introduce information not present in the RCA** (supply `--rca`):
1. Every ticket evidence record (source + location) exists in the RCA evidence.
2. `root_cause` / `actual_behavior` are grounded in the RCA root cause / failure description.
3. `severity` matches the RCA severity when the RCA declares one.
4. `confidence` does not exceed the RCA root-cause confidence.

If `--rca` is not supplied, the output gate **REJECTS** (the cross-check cannot be skipped).

### Usage

```bash
# input gate
python3 validation/validate_test_ticket_generator.py \
  --input validation/test-ticket-generator-input.json

# output gate (cross-checked against the RCA)
python3 validation/validate_test_ticket_generator.py \
  --output results/defect-ticket.json \
  --rca results/test-rca-analyzer-output.json
```

Exit code `0` = passed, `1` = validation failure (`INPUT_INVALID` / `REJECT`), `2` = usage/IO error.

---

## Command Execution Sub-Loop Gates

Because the Test Coder is **adaptive** — the next command depends on the node's response to the
previous one — validation happens per command, not per script. For each command the coder emits a
small **command contract** (`command`, `execution_intent`, `target_milestone`,
`expected_observation`, `affected_mos`) and the orchestrator runs three gates in this fixed order:

```
Test Coder → Schema Validator (BLOCKING) → Security Validator (BLOCKING) → Integrity Auditor (PASSIVE) → Executor
                    │                              │                              │
                 REJECT→regenerate             REJECTED→STOP sub-loop          record score, never block
```

Two planner-generated state files drive the gates and are **immutable / orchestrator-owned** for the
mission (the Test Coder must not write them):

| File | Purpose | Authority |
|------|---------|-----------|
| `allowed_mos.json` | Structured security scope (MO id, role, allowed_operations; allowed parameter values) | Deterministic security boundary — read-only after planner |
| `milestone_state.json` | Current execution progress (`current_milestone_index`, `milestones`, `completed`) | Orchestrator only — the Auditor may *recommend*, never *advance* |
| `command_history_attempt_{n}.jsonl` | Per-command audit trail (coder + security + integrity + execution) | Append-only execution evidence |

### Files

| File | Purpose |
|------|---------|
| `command-contract-schema.json` / `command-contract.example.json` | Contract for a single per-command object the coder emits each turn. |
| `cmd-security-validator-input-schema.json` / `-output-schema.json` | Contracts for the Security Validator input (command + allowed_mos + constraints) and decision (four checks + violations). |
| `cmd-security-validator-input.example.json` / `cmd-security-validator-output.example.json` | Reference instances that pass. |
| `cmd-integrity-auditor-input-schema.json` / `-output-schema.json` | Contracts for the Integrity Auditor input (command + plan + milestone_state + history) and observation (quality_score + alignment + advisory recommendation). |
| `cmd-integrity-auditor-input.example.json` / `cmd-integrity-auditor-output.example.json` | Reference instances that pass. |
| `allowed_mos.example.json` / `milestone_state.example.json` | Reference state-file shapes. |
| `validate_command.py` | Command Schema Validator (BLOCKING well-formedness). |
| `validate_command_security.py` | Command Security Validator (BLOCKING safety/authorization). |
| `validate_command_integrity.py` | Command Integrity Auditor (PASSIVE plan alignment). |
| `_command_subloop_integration_check.py` | End-to-end check that the three gates integrate (safe path + blocking guards + passivity guarantee). |

### 1. Command Schema Validator — `validate_command.py` (BLOCKING)

Answers *"did the coder produce a structurally valid command object?"* — nothing else. Enforces the
command-contract schema plus deterministic sanity rules a JSON-Schema cannot express: exactly ONE
command (no `;`, `&&`, `||`, or newline), non-empty command, and a declared `affected_mos` for any
`modify_state`/`setup`/`teardown` intent so it can be MO-scoped downstream. On `REJECT` the coder
regenerates the command object; the command does not execute.

### 2. Command Security Validator — `validate_command_security.py` (BLOCKING)

Answers *"is this command safe and authorized to execute?"*, independent of plan alignment. Hard
invariant: **`SECURITY_REJECTED → NO EXECUTION`**. Four deterministic checks (any FAIL ⇒ REJECTED):

1. **Dangerous-command / moshell allowlist** — READ verbs (`get`/`lget`/`show`/…) and
   CONTROLLED-MODIFY (`set`) allowed; `delete`/`restart`/`reboot`/`shutdown` and destructive shell
   constructs prohibited; **unknown verb ⇒ reject** (never allow-by-omission).
2. **Credential-leak** — rejects `password=`, `token=`, `secret=`, `$MOSHELL_PASSWORD`, an expanded
   secret value, etc.
3. **MO-scope** — every `affected_mos` must appear in `allowed_mos.json` (and permit MODIFY for a
   `set`); otherwise `MO_NOT_ALLOWED`.
4. **Parameter / value / role** — for `set`: parameter allowed, value in `allowed_values`, and role
   respected (e.g. the PCell `…0001_10` must not be barred).

`status = APPROVED` iff all four PASS; the output gate re-checks status↔checks↔violations
consistency. On the input gate, any failed check ⇒ `INPUT_INVALID` (a deterministic REJECT).

### 3. Command Integrity Auditor — `validate_command_integrity.py` (PASSIVE)

Answers *"does this command faithfully implement the intended plan step?"* — **observational only,
it never blocks execution** (not even on `CRITICAL_ALIGNMENT_DEVIATION`). It is **not** a second Test
Analyzer: it judges whether the command *attempts* the intended step, never whether the feature
worked. It reports a `quality_score` (bands: HIGH ≥0.80, MEDIUM ≥0.60, LOW <0.60) and five alignment
findings (milestone, MO, operation, parameter, execution-intent), plus an optional POST-EXECUTION
`execution_observation` (`expected_observation` vs actual — traceability, not a verdict).

Passivity invariants the output gate enforces (a violation means the *artifact* broke its contract,
not that execution should stop): `status` is always `OBSERVED`; `quality_score` is in `[0,1]` or
`null` with a band-consistent `alignment`; `milestone_recommendation` is advisory only — the
orchestrator alone advances `milestone_state.json` from execution evidence.

### Usage

```bash
# 1. schema gate (well-formedness) — BLOCKING
python3 validation/validate_command.py \
  --input validation/command-contract.json --iteration 1 --sequence 7

# 2. security gate — BLOCKING (SECURITY_REJECTED => NO EXECUTION)
python3 validation/validate_command_security.py \
  --input  validation/cmd-security-validator-input.json \
  --iteration 1 --sequence 7 --allowed-mos allowed_mos.json
python3 validation/validate_command_security.py \
  --output validation/cmd-security-validator-output.json \
  --iteration 1 --sequence 7 --allowed-mos allowed_mos.json

# 3. integrity gate — PASSIVE (records a score; never blocks)
python3 validation/validate_command_integrity.py \
  --input  validation/cmd-integrity-auditor-input.json \
  --iteration 1 --sequence 7 --milestone-state milestone_state.json
python3 validation/validate_command_integrity.py \
  --output validation/cmd-integrity-auditor-output.json --iteration 1 --sequence 7

# end-to-end integration of the three gates
python3 validation/_command_subloop_integration_check.py
```

Exit code `0` = passed, `1` = validation failure (`REJECT` / `INPUT_INVALID` / inconsistent artifact),
`2` = usage/IO error. A LOW/CRITICAL **integrity** score still exits `0` — integrity validates the
artifact's contract, not the command's quality, and never blocks execution.

## Quality Pipelines (Planner §1.5 / RCA §RCA.5)

Two internal quality pipelines add multi-perspective sampling + Critic reflection *inside* the Test
Planner and the Test RCA Analyzer agents. They do NOT add agents, do NOT run in parallel with node
execution, and do NOT bypass any existing gate. Each ends with a deterministic quality gate whose only
job is to check the pipeline's own bookkeeping is self-consistent — the authoritative artifacts remain
`results/test-plan.json` (gated by `validate_test_planner.py`) and `results/test-rca-analyzer-output.json`
(gated by `validate_test_rca_analyzer.py`), and the Fix Validator is still the sole fix authorizer.

| File | Purpose |
|------|---------|
| `planner-quality-output-schema.json` | Strict contract for the aggregated Planner quality artifact (context, candidates, semantic checks, selection, critic, refinement, final quality). |
| `planner-quality-output.example.json` | Reference instance that passes `validate_planner_quality.py`. |
| `validate_planner_quality.py` | Deterministic §1.5 P6 gate. |
| `rca-quality-output-schema.json` | Strict contract for the aggregated RCA quality artifact. |
| `rca-quality-output.example.json` | Reference instance that passes `validate_rca_quality.py`. |
| `validate_rca_quality.py` | Deterministic §RCA.5 R6 gate. |
| `critic-output-schema.json` | Shared Critic output contract (Planner §P4 / RCA §R4). |

Invariants enforced by both quality validators:

1. A candidate marked `REJECTED` must carry ≥1 blocking (`ERROR`) failure; `ACCEPTED` must carry 0, and
   `blocking_failures` must equal the counted `ERROR`-severity `FAIL` checks.
2. Eligibility must agree with blocking failures — a candidate with a hard failure can never be scored
   eligible (the score never overrides a guardrail).
3. `total` must equal the sum of its component sub-scores.
4. The selected candidate must be eligible AND have the maximum total among eligible candidates, and it
   must not carry a blocking role/milestone/MO (planner) or pathway/fix-alignment/evidence (RCA) failure.
5. At most one refinement pass.
6. `final_guardrail_status == PASS` iff `blocking_failures == 0`; `status == PASS` requires a clean final
   guardrail and a non-null selection; `status == STOP` requires no eligible candidate or a failed guardrail.

```bash
# planner quality gate (§1.5 P6)
python3 validation/validate_planner_quality.py --output results/planner-quality/planner-final-quality.json

# rca quality gate (§RCA.5 R6)
python3 validation/validate_rca_quality.py --output results/rca-quality/rca-final-quality.json
```

## Semantic Evaluation Layer (V5.0) — independent semantic evidence check

> This section is the authoritative home of the "V5.0 Semantic Evaluation" read-once invariant that
> `workflow-prompt.md` points to (like Appendix B and the Episodic Memory Layer). Read once, apply
> throughout. It ADDS a dimension to the existing architecture; it does NOT weaken or replace the
> deterministic Test Verifier.

The V4 architecture already separates two questions: the **Test Analyzer** interprets the log and
forms the verdict + confidence + evidence (LLM), and the **Test Verifier** deterministically checks
whether that verdict is contract-complete and supported (reliability). V5.0 adds one more, orthogonal
question answered by a **second, independent** layer:

> "Even if the Analyzer output is structurally valid and passes deterministic checks, does its
> reasoning actually connect the observed evidence to the conclusion?"

```
Test Analyzer -> Analyzer Output Gate -> Test Verifier (RELIABLE?) -> Semantic Evaluator
   -> Semantic Evaluation Validator -> Confidence / Evidence / Semantic Gate
        ACCEPT          -> Report
        SEMANTIC REVIEW -> CONTINUE / collect evidence
        SEMANTIC REJECT -> RCA
        INCONCLUSIVE    -> CONTINUE / RCA
        evaluator UNAVAILABLE -> deterministic fallback
```

### Design principle (MANDATORY — do not weaken)

- The **Semantic Evaluator** independently evaluates whether the reasoning/causal chain is
  evidence-grounded, objective-aligned, and free of unsupported conclusions. It does NOT replace the
  Analyzer, Verifier, Gate, or deterministic routing.
- It may **reduce trust** in an Analyzer PASS, but it **never independently creates a PASS or converts
  a supported FAIL into PASS**. `analyzer_verdict` is copied through unchanged.
- **No evidence → no supported claim → no semantic PASS.** A semantic score is not evidence by itself;
  every score is traceable to claim-level support, the eight rubric dimensions, and the
  evaluator/rubric/prompt/model versions.
- The original Analyzer confidence (`raw_confidence`) is **immutable**. `semantic_adjusted_confidence`
  (= `raw_confidence × consistency_score / 100`) is a **separate derived operational metric** — NOT
  empirical calibration (calibration is measured offline by the Correlation Auditor).
- Historical **Golden Dataset** cases and **Episodic Memory** are advisory only; they never override
  current live state, current logs, or deterministic validation. Historical similarity is not evidence
  of correctness.
- **Guiding principle:** LLM discovers and reasons → deterministic code verifies → independent semantic
  evaluation challenges the reasoning → the workflow trusts only evidence-supported conclusions.

### Two purposes, never collapsed

| Component | Question |
|-----------|----------|
| Test Verifier | Are the claims deterministically SUPPORTED and contract-complete? (reliability) |
| Semantic Evaluator | Is the REASONING a logically supported chain from evidence to conclusion? (semantic quality) |
| Confidence/Evidence/Semantic Gate | Is the evidence quality sufficient to ACCEPT a PASS now? |
| Correlation Auditor (offline) | Do the system's verdicts/confidence match real outcomes? (precision/recall/calibration/drift) |
| Golden Dataset (offline) | Evaluation/calibration reference — never a runtime oracle. |

A single validator is never responsible for two of these judgments. Security/structural gates block;
semantic evaluation influences PASS *acceptance* but not the verdict itself.

### The eight rubric dimensions

The evaluator scores explicit dimensions (`evaluation/rubrics/semantic-evaluation-rubric.json`) instead
of a vague "is this good?": `evidence_grounding` (0–20), `causal_consistency` (0–20),
`objective_alignment` (0–15), `expected_actual_consistency` (0–15), `temporal_consistency` (0–10),
`configuration_consistency` (0–10), `alternative_explanation` (0–5), `unsupported_claim_penalty` (0–5).
`consistency_score = sum(dimensions)`. `evidence_grounding` has a hard floor below which
`hallucination_risk` cannot be LOW and a semantic PASS is blocked. The `logical_chain[]` (per-claim
`support` ∈ SUPPORTED/NOT_SUPPORTED/NOT_PROVEN/CONTRADICTED) is the real audit trail; the score is only
its summary ("why 63?" is answerable per-dimension and per-claim).

### Routing (Confidence / Evidence / Semantic Gate, orchestrator-owned)

| analyzer_verdict | verification_status | semantic | Route |
|------------------|---------------------|----------|-------|
| PASS | RELIABLE | ≥ SEMANTIC_PASS_THRESHOLD (70) | ACCEPT (if evidence complete + confidence ≥ CONFIDENCE_THRESHOLD) → Report |
| PASS | RELIABLE | SEMANTIC_REVIEW_THRESHOLD (70)–69 (empty band when pass=review=70) | SEMANTIC REVIEW → CONTINUE / collect evidence |
| PASS | RELIABLE | < 70 | SEMANTIC REJECT → RCA |
| FAIL | RELIABLE | any | RCA (semantic never flips FAIL→PASS) |
| PASS/FAIL | UNRELIABLE | any | CONTINUE / RCA |
| INCONCLUSIVE | INCONCLUSIVE | any | RCA / evidence collection |
| any | any | evaluator UNAVAILABLE | deterministic fallback (a RELIABLE PASS is NOT auto-trusted; CONTINUE/retry; if exhausted → INCONCLUSIVE/RCA) |

`SEMANTIC_PASS_THRESHOLD` (80) and `SEMANTIC_REVIEW_THRESHOLD` (70) are **orchestrator-owned initial
engineering thresholds**, to be calibrated offline against the golden dataset — not scientifically
established constants.

This routing table is codified deterministically in `confidence_evidence_semantic_gate.py` (schemas
`confidence-evidence-semantic-gate-{input,output}-schema.json`), so the route is a reproducible,
schema-checked decision rather than an LLM judgement. The Gate reads the real analyzer / verifier /
semantic-evaluation / metrics artifacts, copies `analyzer_verdict` through unchanged as
`feature_verdict`, and only emits `ACCEPT_PASS` when **all** acceptance preconditions hold
(PASS + RELIABLE + semantic-PASS + `consistency_score ≥ SEMANTIC_PASS_THRESHOLD` + `evidence_complete`
+ `confidence_score ≥ CONFIDENCE_THRESHOLD`). A `CONFIDENCE_THRESHOLD` (default 0.70) is an
orchestrator-owned operational threshold in the same spirit. An `UNAVAILABLE` semantic evaluation is
never auto-trusted: a RELIABLE PASS routes to `CONTINUE` while retries remain and `RCA` once
`attempts_exhausted`. Missing/malformed `confidence_score` or `evidence_complete` apply their
pessimistic default and are recorded in `missing_metrics` — they can only make the route more
conservative, never accept.

### Graceful failure (evaluator UNAVAILABLE)

Any evaluator failure (LLM unavailable, timeout, malformed response, token limit, API error, schema
failure, model unavailable) produces a well-formed `status=UNAVAILABLE` artifact: `consistency_score`
null, `semantic_verdict=NOT_EVALUATED`, `hallucination_risk=UNKNOWN`, `failure_type` set. It never
invents a score. The orchestrator records `missing_metrics += semantic_eval.consistency_score`
(pessimistic) and the Gate applies the deterministic fallback. This mirrors the Graceful Failure
Principle and the missing-metric rule.

### Offline evaluation system (OUTSIDE the runtime critical path)

Distinct from the online per-run evaluation:

- **Golden Dataset** (`golden_dataset/`) — structured, human-labelled historical cases (core /
  adversarial / regression), NOT raw logs and NOT an online oracle. Currently **50 cases
  (30 core / 10 adversarial / 10 regression)**, dataset_version `v1.1`. Keep prompt-development and
  reporting subsets disjoint; do not tune prompts against the reporting subset.
- **`run_golden_evaluation.py`** — replays the evaluator/predictor over the dataset vs human labels →
  `results/golden-evaluation-report.json` (verdict metrics + confusion matrix + false-pass/fail rate +
  ECE/Brier).
- **`correlation_auditor.py`** — Outcome Correlation & Calibration Auditor. Runs after a mission has a
  human/trusted ground-truth label → `results/correlation-report.json` + appends to
  `results/ml_tracking.json`. It measures precision/recall/F1/false-pass-rate/false-fail-rate +
  calibration and detects drift vs `evaluation/baselines/baseline-metrics.json`. **It never rewrites a
  feature verdict**; a drift ALERT increases monitoring / requires review only. `false_pass_rate`
  (FP / all actual FAIL) is the safety-critical metric.
- **`ingest_ground_truth.py`** — closes the *Mission Complete → Human/Trusted Ground Truth → Correlation
  Auditor* path. `record` appends one human/trusted label (predicted verdict + gate route + confidence +
  semantic score read from the run artifacts; the ground-truth verdict supplied by the reviewer) to the
  append-only `results/ground-truth-log.jsonl`; `build` assembles a `correlation-auditor-input.json`
  window from the log. Ground truth is human/trusted only — never the workflow's own verdict.
- **`populate_baseline.py`** — turns a labelled window into `evaluation/baselines/baseline-metrics.json`
  (reusing `correlation_auditor.compute()` so the baseline math matches drift). Refuses to overwrite an
  already-established baseline without `--force`, and requires `--min-runs` (default 5). Populated only
  from human/trusted labels.

Offline flow: `ingest_ground_truth.py record` (per completed+reviewed mission) → `ingest_ground_truth.py
build` → `populate_baseline.py` (once, to establish the baseline) → `correlation_auditor.py` (each
window, drift vs the populated baseline).

### Files

| File | Role |
|------|------|
| `semantic-evaluator-input-schema.json` + `.example.json` | Evaluator input contract. |
| `semantic-evaluator-output-schema.json` + `.example.json` (+ `.unavailable.example.json`) | Evaluator output contract (incl. graceful UNAVAILABLE). |
| `validate_semantic_evaluator.py` | Deterministic gate. Enforces: verdict copied through (never created/flipped), No-evidence→No-PASS, immutable raw_confidence, `semantic_adjusted_confidence == raw*score/100`, `consistency_score == sum(dimensions)`, versioning present, and UNAVAILABLE-never-invents-a-score. |
| `semantic_evaluator.py` | Runtime LLM-invocation helper (seam for a real model; emits a graceful UNAVAILABLE artifact when no model is bound). |
| `evaluation/rubrics/semantic-evaluation-rubric.json` | The eight versioned dimensions. |
| `evaluation/prompts/semantic-evaluator-v1.txt` | Versioned evaluator prompt. |
| `evaluation/baselines/baseline-metrics.json` | Drift baseline for the Correlation Auditor. |
| `golden_dataset/` (`dataset_schema.json`, `golden_runs.json`, `dataset_version.json`, `README.md`) | Offline evaluation dataset. |
| `golden-evaluation-schema.json` | Contract for `run_golden_evaluation.py` output. |
| `run_golden_evaluation.py` | Offline golden-dataset evaluation runner. |
| `correlation-auditor-input-schema.json` + `correlation-auditor-output-schema.json` + `.example.json` | Correlation Auditor contract. |
| `correlation_auditor.py` | Offline outcome-correlation & calibration auditor + drift. |
| `confidence-evidence-semantic-gate-input-schema.json` + `-output-schema.json` (+ `.example.json`) | Confidence/Evidence/Semantic Gate contract. |
| `confidence_evidence_semantic_gate.py` | **Deterministic** Confidence/Evidence/Semantic Gate — the single place that combines analyzer verdict + verifier reliability + evidence completeness + confidence + semantic result into ONE route (ACCEPT_PASS / SEMANTIC_REVIEW / RCA / CONTINUE). Never creates or flips a feature verdict; ACCEPT_PASS requires PASS+RELIABLE+semantic-PASS+evidence_complete+confidence≥threshold; UNAVAILABLE semantic evaluation is never auto-trusted (CONTINUE while retries remain, RCA once exhausted); missing metrics are pessimistic. Codifies the routing table above. |
| `_gate_routing_check.py` | Self-test covering every routing row + the hard invariants. |
| `ground-truth-record-schema.json` | Contract for one human/trusted ground-truth label record (append-only `results/ground-truth-log.jsonl`). |
| `ingest_ground_truth.py` | Offline: `record` a human/trusted label per completed mission; `build` a correlation-auditor input window from the log. Ground truth is human/trusted only. |
| `populate_baseline.py` | Offline: populate `evaluation/baselines/baseline-metrics.json` from a labelled window (reuses `correlation_auditor.compute()`); guards an established baseline unless `--force`. |
| `metrics-schema.json → semantic_eval` | PASSIVE additive metrics block (never contributes to the feature verdict). |

### Usage

```bash
# online per-run (during the loop, after the Verifier)
python3 validate_semantic_evaluator.py --input semantic-evaluator-input.json --iteration 1
python3 semantic_evaluator.py --input semantic-evaluator-input.json --out results/semantic-evaluation.json --pass-threshold 80
python3 validate_semantic_evaluator.py --output results/semantic-evaluation.json \
    --analyzer results/test-analyzer-output.json --verifier results/test-verifier-output.json --iteration 1 --pass-threshold 80

# Confidence/Evidence/Semantic Gate — deterministic route AFTER the semantic-evaluation output gate
python3 confidence_evidence_semantic_gate.py --input confidence-evidence-semantic-gate-input.json \
    --out results/gate-decision.json   # add --attempts-exhausted on the final retry
# route ∈ ACCEPT_PASS (-> Report) / SEMANTIC_REVIEW (-> CONTINUE) / RCA / CONTINUE
python3 _gate_routing_check.py         # self-test: every routing row + hard invariants

# health finalize with the V5 formula (no double-count)
python3 validate_metrics.py --finalize --metrics results/metrics.json --health results/health_score.json --formula v5

# offline evaluation / calibration (never during a live mission)
python3 run_golden_evaluation.py --dataset golden_dataset/golden_runs.json --out results/golden-evaluation-report.json
python3 correlation_auditor.py --input correlation-auditor-input.json \
    --out results/correlation-report.json --tracking results/ml_tracking.json \
    --baseline evaluation/baselines/baseline-metrics.json

# ground-truth ingestion + baseline population (offline; after human/trusted review)
python3 ingest_ground_truth.py record --run-id WF_001 --ground-truth PASS --source human_review \
    --gate results/gate-decision.json --semantic results/semantic-evaluation.json --metrics results/metrics.json
python3 ingest_ground_truth.py build --out correlation-auditor-input.json   # window from the log
python3 populate_baseline.py --input correlation-auditor-input.json \
    --out evaluation/baselines/baseline-metrics.json --min-runs 5   # once established, add --force to refresh
```

## Engineering-Confidence Metrics Layer (PASSIVE) — metrics.json + health_score.json

A structured, machine-readable metrics layer that sits **on top of** the human-readable per-agent
traceability (Workflow step 0). It answers *"how much confidence should we have in the result, and
why?"* — never *"may the workflow proceed?"*. It is **PASSIVE**, exactly like the Command Integrity
Auditor: it observes, scores, and records, and `validate_metrics.py` **always exits 0**. Routing stays
with the BLOCKING gates, the Verification Gate, and the orchestrator.

Two artifacts, two roles (do not collapse them):

- `results/metrics.json` — the structured **audit record** (raw + structured observability). Schema
  `metrics-schema.json`; `metrics.example.json` (initial/Step-1.3 shape) and
  `metrics.populated.example.json` (terminal shape).
- `results/health_score.json` — the **derived summary only** (four components + weighted score +
  interpretation). Schema `health-score-schema.json`; `health-score.example.json`.

### Files

- `metrics-schema.json`, `metrics.example.json`, `metrics.populated.example.json`
- `health-score-schema.json`, `health-score.example.json`
- `validate_metrics.py`

### Four core metrics

1. **Coverage** (0–100) — did we test what we intended? (planner milestone coverage, §1.10.1)
2. **Execution Rate** (0–100) — did the generated test execute successfully? (aggregate
   `successful_commands / total_commands`, NOT an average of per-attempt rates)
3. **Log OK** (0 or 100) — did we obtain the evidence to judge the test? (`log_download_success`)
4. **Analyzer Confidence** (0–100) — how strong is the evidence supporting the observed result?

### Deterministic health calculation

```
coverage            = planner.coverage_score
execution_rate      = execution_success_rate × 100
log_ok              = 100 if log_download_success else 0
analyzer_confidence = confidence_score × 100

score = 0.25×coverage + 0.35×execution_rate + 0.10×log_ok + 0.30×analyzer_confidence
```

### Semantic / consistency rules enforced (findings, never blocking)

- `total_commands ≥ successful_commands` (overall and per attempt)
- `execution_success_rate == successful_commands / total_commands` (or null iff total=0)
- each `command.success == (exit_code == 0)`; a blocked-before-execution command has
  `exit_code=null, success=false`
- `0 ≤ confidence_score ≤ 1`; `confidence_justification` present when `confidence_score` is set
- `0 ≤ coverage_score ≤ 100`; a covered milestone cites evidence, an uncovered one has `evidence=null`
- `evidence_complete == (all evidence.* true)`
- **command success ≠ feature success**: `exit_code=0` is execution health only; the Analyzer verdict
  owns feature correctness
- **metric immutability**: the tool reports; it never rewrites a prior value
- **pessimistic default**: a missing/malformed component scores 0 (log/false) and is recorded in
  `workflow.missing_metrics[]` — missing never becomes "good"
- **health ≠ verdict**: the score is a workflow-quality indicator; a FAIL can have a high health score
  and a PASS a low one

### Usage

```bash
# PASSIVE validation (schema + consistency) — after any metric-producing event
python3 validate_metrics.py --validate --metrics ../results/metrics.json --iteration 2

# PASSIVE finalize (deterministic health calc + write health_score.json) — once at termination
python3 validate_metrics.py --finalize --metrics ../results/metrics.json --health ../results/health_score.json
```

The full measurement contract (metric ownership, timing, immutability, missing-metric defaults,
consistency-before-scoring, and health-≠-verdict) is Appendix B of `workflow-prompt.md`.

## Controlled Plan Deviation Loop

Dynamic, self-healing execution is **controlled plan mutation, NOT unrestricted replanning**. On a
captured command failure inside the Command Execution Sub-Loop, the Test Coder may PROPOSE exactly one
plan deviation; two deterministic BLOCKING gates authorize it; only the orchestrator commits the
mutation. The governing rule: *the Coder proposes, it never decides safety and never edits the plan.*
The original objective, pass/fail criteria, required evidence, feature scope, and security constraints
can never be changed through a local deviation — such a proposal is REJECTED and routed to the Planner.

```
Command fails → classify → evidence gate → request_plan_deviation
      → Deviation Validator (§C4, BLOCKING)
          REJECT → discard proposal (no mutation) → Planner / RCA / normal handling
          APPROVE → orchestrator commits a NEW active_plan.json revision
              → Plan Integrity Validator (§C5, BLOCKING)
                  REJECT → discard revision (revert) → RCA / Planner
                  PASS → Deviation Impact Analyzer (§C6, BLOCKING)
                      REJECT (immutable dimension MODIFIED) → discard revision → Planner
                      PASS → execute through Schema → Security → Integrity → Executor
                          → record outcome (RECOVERED_BY_DEVIATION on success)
```

Three plan states (never collapse): `original_test_plan.json` (immutable baseline), `active_plan.json`
(mutable ONLY via a validated deviation; orchestrator commits revisions), and the append-only audit
logs `deviation_history.jsonl` / `plan_revision_history.jsonl`. A deviation approval NEVER bypasses the
Command Security Validator, and deviations are bounded by the `MAX_DEVIATIONS_*` / oscillation Test
Parameters. Recovery is recorded, not hidden: an approved-and-successful deviation is tagged
`RECOVERED_BY_DEVIATION`, and the Analyzer evaluates the final behaviour against the ORIGINAL objective.

### Files

| File | Purpose |
|------|---------|
| `deviation-proposal-schema.json` / `deviation-proposal.example.json` | Contract for the Coder's `request_plan_deviation` proposal (trigger, failure class, original/proposed action, objective_unchanged, scope, risk, rollback, evidence). |
| `deviation-result-schema.json` / `deviation-result.example.json` | Contract for the Deviation Validator's decision (six checks + APPROVE/REJECT + rejection_reason + route_to). |
| `active-plan-schema.json` | Contract for `active_plan.json` (plan_id, revision, parent_revision, last_deviation_id, embedded planner plan). |
| `plan-revision-schema.json` / `plan-revision.example.json` | Contract for the Plan Integrity result AND each `plan_revision_history.jsonl` line (six preservation checks). |
| `validate_deviation.py` | Deviation Validator (§C4, BLOCKING): eligibility, evidence sufficiency, objective preservation, scope, mutation limits, oscillation. |
| `validate_plan_integrity.py` | Plan Integrity Validator (§C5, BLOCKING): objective/steps/evidence/criteria/dependencies preserved, no forbidden change. |
| `plan-impact-schema.json` / `plan-impact.example.json` | Contract for the Deviation Impact Analyzer result (seven dimensions UNCHANGED/MODIFIED; itemized `changed_parameters` blast radius). |
| `validate_deviation_impact.py` | Deviation Impact Analyzer (§C6, BLOCKING): records the mutation's blast radius; any IMMUTABLE dimension (objective/evidence/pass-fail) reported MODIFIED forces REJECT → Planner. |

`deviation_metrics` in `metrics-schema.json` records the PASSIVE engineering-confidence summary
(proposals/approved/rejected/executed/recovery-rate + deterministic quality booleans); it never
establishes the feature verdict.

### 1. Deviation Validator — `validate_deviation.py` (BLOCKING)

Answers *"may this proposed plan mutation be approved?"*. `status = APPROVE` iff all six checks PASS;
any FAIL forces `REJECT` with a machine-readable `rejection_reason`. Only the failure classes
`PLAN_GAP` and `PARAMETER_APPLICATION_FAILURE` are deviation-eligible; `SECURITY_VIOLATION` and other
classes are never bypassable. Objective-changing or MILESTONE/GLOBAL-scope proposals REJECT and
`route_to` the Planner. The output gate re-checks status↔checks consistency and (with `--history`)
recomputes the per-attempt deviation count from `deviation_history.jsonl`.

### 2. Plan Integrity Validator — `validate_plan_integrity.py` (BLOCKING)

Answers *"is the mutated active plan still the same experiment?"*. Runs after an APPROVED deviation is
committed. `status = PASS` iff every preservation check passes. With `--original`/`--active` it
recomputes objective equality and step-set preservation from the immutable baseline, so a silently
changed objective or a dropped required step forces a REJECT even if the result claimed PASS.

### 3. Deviation Impact Analyzer — `validate_deviation_impact.py` (BLOCKING)

Answers *"what exactly did this approved deviation change?"*. Runs on an APPROVED deviation after §C5.
Records seven dimensions as `UNCHANGED`/`MODIFIED`: the IMMUTABLE `objective`, `evidence_requirements`,
`pass_fail_criteria` and the mutable `preconditions`, `dependencies`, `parameters` (with an itemized
`changed_parameters` list of `(mo, parameter, from, to)`), and `mos`. `status = PASS` iff no IMMUTABLE
dimension is MODIFIED; any immutable MODIFIED is a contradiction with the §C4 APPROVE and forces
`REJECT` → Planner. With `--proposal` it recomputes the blast radius from the proposal's
`original_action`/`proposed_action`, so an under-reported `changed_parameters` or a touched MO missing
from `impact.mos` forces a REJECT. It is a bounded, explainable structured record — deliberately NOT an
LLM "impact score".

### Usage

```bash
# Deviation Validator — proposal (input gate) then decision (output gate)
python3 validate_deviation.py --input deviation-proposal.example.json \
    --iteration 1 --sequence 7 --original ../original_test_plan.json --active ../active_plan.json \
    --history ../results/deviation_history.jsonl --allowed-mos ../allowed_mos.json
python3 validate_deviation.py --output deviation-result.example.json \
    --iteration 1 --sequence 7 --original ../original_test_plan.json --active ../active_plan.json \
    --history ../results/deviation_history.jsonl

# Plan Integrity Validator — committed active_plan (input) then integrity result (output)
python3 validate_plan_integrity.py --input ../active_plan.json --iteration 1 --original ../original_test_plan.json
python3 validate_plan_integrity.py --output plan-revision.example.json \
    --iteration 1 --original ../original_test_plan.json --active ../active_plan.json

# Deviation Impact Analyzer — approved proposal (input gate) then impact result (output gate)
python3 validate_deviation_impact.py --input deviation-proposal.example.json --iteration 1 --sequence 7
python3 validate_deviation_impact.py --output plan-impact.example.json \
    --iteration 1 --sequence 7 --proposal validation/deviation-proposal.example.json
```

## Executability — how to prepare and verify a run

`workflow-prompt.md` is an **LLM-orchestrated spec**: an agent drives the retry loop and, at each gate,
invokes the deterministic Python validators under `validation/`. There is no single "run the whole
test" binary — node execution touches live Moshell/RDT/UE hardware and is driven step-by-step by the
agent (see the team execution rules). What IS fully executable and self-checking is the deterministic
validation layer plus the observability/metrics layer.

Prepare the environment (one runtime dependency):

```bash
pip install -r validation/requirements.txt      # jsonschema
```

Fail-fast preflight (run before starting the workflow):

```bash
python3 validation/_preflight_check.py
```

Verifies every referenced validator exists/compiles/has a CLI, every `*-schema.json` is a valid
Draft 2020-12 schema, every `*.example.json` conforms to its schema, and the mission sources/state
files are present. Exit 0 => the workflow is ready to execute; exit 1 => a hard prerequisite is
missing (with the offending item named).

Full self-check suite (all exit 0):

```bash
python3 validation/_preflight_check.py                    # dependencies + artifacts ready
python3 validation/_integration_check.py                  # Planner->...->Ticket gate chain
python3 validation/_command_subloop_integration_check.py  # per-command Schema/Security/Integrity gates
python3 validation/_metrics_integration_check.py          # PASSIVE metrics layer + health calc + invariants
python3 validation/_rule_coverage_check.py                # 55 per-rule REJECT/ACCEPT cases
```

Once preflight passes, an agent executes `workflow-prompt.md` end-to-end, invoking each gate with the
arguments shown in that document's gate references (`--input`/`--output`/`--iteration`/etc.), and the
orchestrator maintains `results/metrics.json` incrementally, finalizing `results/health_score.json` at
termination (§4b).

## Per-Gate Input-Construction Notes

These are the per-gate "Extra notes" the orchestrator needs when building each gate's input/output
JSON. They live here (not inline in `workflow-prompt.md`) to keep the prompt compact; each gate in the
prompt carries a pointer `Extra notes: see validation/README.md → "<anchor>"`. The gate's
`validator / input / output / schema / example / extra / routing` fields remain inline in the prompt.
Relocating this prose does NOT change any validator's PASS/REJECT decision — the deterministic layer is
enforced in code, not by this text.

- **§1.9 Planner Output gate:** the human-readable artifact is `results/test-plan.md`; the structured
  `results/test-plan.json` carries the same content for the validator.
- **§2.0 Coder Input gate:** the input JSON must include an `environment_probe` block populated from
  live checks (Moshell/RDT/node reachability, UE availability, live MO state, required cell available),
  and record env-var *presence flags only — never secret values*. The `--check-env` flag makes the
  validator confirm the required env vars are set in the live environment.
- **§C1 Command Schema Validator:** enforces the command-contract shape from §2.1.1 (`command`,
  `execution_intent`, `target_milestone`, `expected_observation`, `affected_mos`). This is the "did the
  Coder produce a structurally valid command object?" check only — not safety, not alignment.
- **§C4 Deviation Validator:** `validate_deviation.py` runs the deterministic checks (eligibility,
  evidence sufficiency, objective preservation, scope, mutation limits `${MAX_DEVIATIONS_PER_ATTEMPT}` /
  `${MAX_DEVIATIONS_PER_STEP}` / `${MAX_PARAMETER_CHANGES_PER_DEVIATION}` /
  `${MAX_STEPS_AFFECTED_PER_DEVIATION}` / `${MAX_RETRY_SAME_COMMAND}`, oscillation
  `${DEVIATION_OSCILLATION_THRESHOLD}`) — full rules in the validator/schema.
- **§C5 Plan Integrity Validator:** `validate_plan_integrity.py` confirms the original objective,
  required steps, required evidence, pass/fail criteria, and dependencies are preserved and no forbidden
  parameter or security constraint was removed — full rules in the validator/schema.
- **§2.9 Coder Output gate:** on REJECT, the fix is to actually close the gap the validator names —
  re-run the missing step, capture the missing command/output evidence, or record the missing
  before/after live MO state — then regenerate the output object. At least one trace log must have been
  generated and exist on disk. The per-command evidence lives in
  `results/command_history_attempt_{attempt}.jsonl` (append-only): the coder output's
  `execution_evidence` and `execution.steps[]` must be consistent with that history, and every
  environment change must still carry before/after live state. A Security REJECTED during the sub-loop
  means the coder returns `STOP` (not `CONTINUE`) and the loop hard-stops per Loop Control.
- **§3.D Download record gate:** this gate validates the *record*, not the download — a well-formed
  FAILED record PASSES (a captured failure is the desired behaviour); a missing/unparseable/inconsistent
  record is treated as `success=false` (`unknown ⇒ not-good`). The gate never blocks the workflow; it
  only decides analyze (§3.0) vs INCONCLUSIVE (§3.1).
- **§3.0 Analyzer Input gate:** the input JSON must attest that the log exists/readable/non-empty,
  belongs to `${NODE_GNB_ID}` and the current iteration, covers the traffic window, that the test
  conditions (barred SCell, `connModeUeAllowedToBarredCellType=NONE`, PCell/SCell power delta) were
  established with evidence, and that traffic actually ran.
- **§3.9 Analyzer Output gate:** if evidence for a claim cannot be produced, downgrade the verdict to
  `CONTINUE` rather than retrying indefinitely.
- **§V.0 Verifier Input gate:** the input JSON must reference an existing
  `results/test-analyzer-output.json` for the current iteration, the test contract
  `results/test-plan.json`, the coder evidence `results/test-coder-output.json`, and the readable,
  non-empty log the Analyzer cited. The gate never fabricates evidence, log lines, or conditions, and
  never re-parses the trace — log parsing is the Analyzer's responsibility.
- **§V.9 Verifier Output gate:** `--analyzer` lets the validator confirm `analyzer_verdict` matches the
  Analyzer's own verdict and that every referenced claim exists; `--contract` lets it confirm every plan
  pass criterion maps to a claim. The gate introduces no information the Analyzer did not produce, does
  not read the trace, and does not re-run the §3.9 well-formedness checks.
- **§R.0 Report Generator Input gate:** the input JSON must reference `results/test-analyzer-output.json`
  (verdict/status PASS) AND `results/test-verifier-output.json` (analyzer_verdict PASS,
  verification_status RELIABLE), map every pass criterion to the exact `analyzer_claim` text that
  evidences it, and confirm `$REPORT_TEMPLATE`, `results/test-plan.json`, and
  `results/test-coder-output.json` exist/readable.
- **§R.9 Report Generator Output gate:** the `--analyzer` arg is required so the validator can confirm
  the report verdict/status matches the analyzer's and every report evidence record already exists in
  the analyzer's evidence.
- **§RCA.0 RCA Input gate:** the input JSON must attest a failure or unreliable/inconclusive result
  actually occurred (analyzer `status=CONTINUE`/`verdict=FAIL`, OR verifier `verification_status ∈
  {UNRELIABLE, INCONCLUSIVE}`, current iteration), reference `results/test-verifier-output.json` and ≥1
  readable non-empty log, carry live/coder-captured environment state (never `snapshot`), and — when
  iteration > 1 — an identifiable `previous_fix_suggestions` (path + from_iteration). When
  `results/deviation_history.jsonl` contains approved deviations for this attempt, it MUST also be
  referenced so the RCA reasons about the ACTUALLY-EXECUTED `active_plan.json` (and its deviations)
  rather than only the original plan — a deviation is evidence of what happened, never proof it caused
  the failure.
- **§F.0 Fix Validator Input gate:** the input JSON must reference an RCA output that exists on disk with
  `status=CONTINUE` and ≥1 `fix_suggestions[]` each referencing the failure or an existing hypothesis
  id; the immutable `original_test_plan.json`; `previous_iteration_plan_{attempt-1}.json` (required once
  iteration > 2); the proposed `results/test-plan.json`; the orchestrator-owned limits; and a live/coder
  `environment_state` (never `snapshot`). The gate never fabricates plans, changes, or limits — it only
  checks what already exists.
- **§F.9 Fix Validator Output gate:** `--rca` lets the validator confirm every change is attributable to
  the RCA suggestion; `--original` (immutable baseline) drives the Change-Delta recompute; `--previous`
  drives the Oscillation recompute. An APPROVED result authorizes the change to be *tested*, not proof
  the fix is correct — the next Test Coder + Test Analyzer determine that.
- **§T.0 Ticket Generator Input gate:** first confirm the RCA output validator already passed for
  `results/test-rca-analyzer-output.json` (see §RCA.9). The input JSON declares `rca_output`
  (`status=STOP`, `rca_validated=true`) and the `requirements` flags; the validator re-opens the RCA on
  disk and requires a valid Final RCA with root cause, evidence, impact, reproduction info, and (if
  FIXABLE) a fix suggestion.

## Appendix B — Engineering-Confidence Measurement Contract

Relocated verbatim from `workflow-prompt.md` (which now carries a one-line pointer here). A **formal
contract for the orchestrator** (not explanatory text): who produces each metric, when, and whether it
may change. Governs `results/metrics.json` (audit record) and `results/health_score.json` (derived
summary), enforced PASSIVELY by `validate_metrics.py` (records/scores; never blocks/routes).

### B.A — Metric ownership

| Metric               | Produced by                       | Updated by (owner)             |
|----------------------|-----------------------------------|--------------------------------|
| Coverage             | Test Planner (plan → milestones)  | Orchestrator (§1.10.1)         |
| Command result       | Test Coder / Moshell / Executor   | Orchestrator (§2.1.2 step 7b)  |
| Deviation metrics    | Test Coder (proposal) / Validators | Orchestrator (§2.1.4)         |
| Execution rate       | Orchestrator                      | Orchestrator (§2.1.2 step 7b)  |
| Log download         | Analyzer download script (§3.D)   | Orchestrator (§3.10)           |
| Verdict              | Test Analyzer                     | Orchestrator (§3.10)           |
| Confidence + evidence| Test Analyzer                     | Orchestrator (§3.10)           |
| Health score         | Orchestrator (deterministic calc) | Orchestrator (§4b)             |
| Final status         | Orchestrator                      | Orchestrator (§4b)             |

LLM agents SUPPLY evidence/assessments; the orchestrator OWNS measurement, consistency validation, and
deterministic scoring — the score is validated output, never an LLM number.

### B.B — Metric timing (updates are IMMEDIATE, never reconstructed)

```
metrics.json created                       → Step 1.3 (before Agent 1 / retry loop)
Planner finished + baseline exists         → compute coverage                    (§1.10.1)
Each command finished                      → update command metrics              (§2.1.2 step 7b)
Analyzer finished                          → update verdict/confidence/evidence  (§3.10)
Log download finished                      → update log_download_success         (§3.10, from §3.D record)
Workflow termination                       → consistency-validate                (§4b step 2)
                                           → calculate health score              (§4b step 3)
                                           → write health_score.json             (§4b step 3)
                                           → update final_status                 (§4b step 1)
```

### B.C — Metric immutability

A metric value is FROZEN once its event occurs (Command #4 `exit_code=1` stays `1`; per-attempt
records, prior log-download outcomes, and prior confidence are immutable). A later success is NEW data
(new attempt record / new `log-download-attempt_{attempt}.json`), never an overwrite.

### B.D — Command success vs test success

`exit_code=0` = test CODE executed; it does NOT mean the feature test succeeded. The Analyzer verdict
owns feature correctness. The 35% Execution component measures execution reliability ONLY.

### B.E — Missing metrics ⇒ pessimistic default (never "good")

| Missing metric        | Default |
|-----------------------|---------|
| Coverage              | 0       |
| Execution rate        | 0       |
| Log success           | 0       |
| Confidence            | 0       |
| Evidence completeness | false   |

Each is recorded in `workflow.missing_metrics[]` (mirrored in `health_score.json`); missing evidence
REDUCES confidence, never silently becomes favourable.

### B.F — Consistency validation before scoring

Before scoring (§4b step 2), `validate_metrics.py --validate` confirms: `total_commands ≥
successful_commands`; `execution_rate = successful_commands / total_commands` (null iff total=0);
`0 ≤ confidence ≤ 1`; `0 ≤ coverage ≤ 100`; each `command.success` agrees with its `exit_code`;
`evidence_complete` agrees with the evidence elements; a final verdict exists; `log_download_success`
is boolean; every covered milestone cites evidence. Flow: `schema → consistency → health calc →
health_score.json`, so the score is VALIDATED output, not an LLM number.

### B.G — Health score is NOT the feature verdict

A workflow-QUALITY indicator only. `FAIL + Health 94` and `PASS + Health 52` are both valid; no agent
may treat a high score as proof the feature passed. The four questions — Coverage, Execution Rate, Log
OK, Analyzer Confidence — together answer: **"Can we trust the result, and why?"**


## Episodic Memory Layer

An advisory, PASSIVE confidence-enhancement layer wrapped AROUND the existing
Planner → Coder → Analyzer/Verifier → RCA → Fix Validator loop (workflow §1.2 / §1.4 / §RCA.-1 / §(6)).
It mirrors the workflow's authority split exactly: the LLM proposes/assesses using retrieved
experience; deterministic code and the orchestrator decide what may be retrieved, applied, and stored.
**Memory informs agents; it never determines the verdict, reliability, change authorization, or
routing, and it is never a single point of failure.**

Governing rule: *episodic memory is advisory historical evidence, not authoritative system state.*
Source precedence (LLM may not reorder):
`live_state > current_logs > feature_doc > constraints > MOBasic > context > network_snapshots > episodic_memory > general_knowledge`.
A retrieved memory that conflicts with live state is `CONTRADICTED` and MUST NOT drive an action.

> This section is the authoritative home of the "Episodic Memory Layer" read-once invariant that
> `workflow-prompt.md` points to (like Appendix B). It is a cross-cutting rule — read once, apply
> throughout — and it NEVER weakens any BLOCKING gate: memory is PASSIVE/advisory only.

### Authority split (MANDATORY — do not weaken)

- The **Memory Bank** (`memory_bank.py`) stores validated episodes and serves semantic Top-K candidates
  only. It never ranks final relevance and never selects what an agent sees.
- **Deterministic, orchestrator-owned retrieval/rerank/applicability** turns Top-K candidates into the
  Top-20 an agent may read. The **LLM computes NO similarity, rerank score, applicability, or
  contradiction verdict.**
- The **Planner** (§1.4) and **RCA Analyzer** (§RCA.-1) consume the Top-20 as advisory context only. A
  retrieved lesson never overrides a constraint, a live reading, or a validator decision.
- The **Episode Builder** (§(6)) extracts a candidate episode; deterministic schema/evidence/resolution
  validators decide whether it is stored. **LLM output is never written directly into the store.**
- Memory never determines the verdict, reliability, change authorization, or routing, and is never a
  single point of failure.

### Files

| File | Role |
|------|------|
| `memory_bank.py` | Store/retrieve mechanics. Dependency-free local JSON backend (deterministic token-Jaccard similarity) so the layer is executable with no external packages; a ChromaDB/embedding backend can be layered on without changing the CLI. `health` / `store` / `retrieve` subcommands. Always exits 0. |
| `episodic-memory-schema.json` + `.example.json` | The episode contract. Keeps `observed_evidence` (fact) ≠ `root_cause` (inference, with confidence + `category`) ≠ `resolution`/`validated_resolution` (proven outcome) DISTINCT; carries `rejected_fixes[]`, `lesson`, `provenance`, and a `trust` block. |
| `memory-retrieval-schema.json` + `.example.json` | The per-retrieval record: Top-K `candidates[]` (similarity + deterministic labels + `rerank_score`) → `selected[]` (Top-20). |
| `memory-applicability-schema.json` + `.example.json` | RCA contradiction detection: per-memory `APPLICABLE`/`NOT_APPLICABLE`/`CONTRADICTED` + reason + action. |
| `memory-health-schema.json` + `.example.json` | The §1.2 bootstrap health record. |
| `validate_memory_episode.py` | PASSIVE. `--health` (bootstrap record), `--input --store-worthiness` (Episode Builder input gate), `--output --validate-evidence --validate-resolution --store DIR` (store gate). |
| `validate_memory_retrieval.py` | PASSIVE. Confirms every `selected` id is a candidate and is never `CONTRADICTED`/`NOT_APPLICABLE`, ≤3 selected. |
| `validate_memory_applicability.py` | PASSIVE. Confirms a `CONTRADICTED` memory carries a "do not reuse" action. |
| `metrics-schema.json → memory` | Additive PASSIVE metrics block; never contributes to `workflow_health_score` or the verdict. |

### Retrieval: Top-K → deterministic filter/rerank → Top-20

High embedding similarity does NOT imply engineering relevance, so semantic retrieval only produces
candidates. The orchestrator (not the LLM) reranks:

```
rerank = 0.40*similarity + 0.20*feature_match + 0.15*failure_type_match
       + 0.15*mo_match    + 0.10*resolution_validated
```

`CONTRADICTED`/`NOT_APPLICABLE` candidates are excluded from the Top-20 regardless of similarity.
`similarity` (textual closeness) is kept SEPARATE from `memory_confidence` (trustworthiness of the
episode). The Planner query asks *"what should I avoid/verify?"*; the RCA query is a failure-signature
(*"given these symptoms, what happened before?"*).

### Three memory types & trust lifecycle

`FAILURE_EPISODE`, `REJECTED_FIX`, `VALIDATED_RESOLUTION`. Trust:
`CANDIDATE → VALIDATED → REUSED → CONFIRMED`, branch `VALIDATED → CONTRADICTED → DEPRECATED`. Only
`VALIDATED`/`CONFIRMED` may strongly influence Planner/RCA. Storage rules (`validate_memory_episode.py`):
a `CONFIRMED` root cause needs OBSERVED/CONFIRMED evidence; a `VALIDATED_RESOLUTION` needs
`resolution.validation_status=PASS`; a `REJECTED_FIX` needs ≥1 `rejected_fixes` entry; a lesson-free
clean PASS is NOT store-worthy.

### Graceful degradation

Any bootstrap/embedding/retrieval/storage failure is non-fatal: `memory.available=false` → retrieval
skipped and the workflow proceeds identically to a no-memory run; storage failure → `memory_stored=false`.
Missing memory is never a favourable default and never blocks a gate.

### Example invocations

```bash
# §1.2 bootstrap
python3 memory_bank.py health --store results/memory --out results/memory/health.json \
  --sync-metrics results/metrics.json   # seeds metrics.json.memory from the live probe
python3 validate_memory_episode.py --health results/memory/health.json

# §RCA.-1 retrieval
python3 memory_bank.py retrieve --store results/memory --consumer rca \
    --query-file results/memory/rca-query.json --out results/memory/rca-retrieved.json
python3 validate_memory_retrieval.py --output results/memory/rca-retrieved.json --consumer rca

# §(6) Episode Builder
python3 validate_memory_episode.py --input results/memory/episode-candidate.json --store-worthiness
python3 validate_memory_episode.py --output results/memory/episode-candidate.json \
    --validate-evidence --validate-resolution --store results/memory
```

---

## Validation-Retry Budget (M) vs Engineering-Iteration Budget (N)

A gate REJECT is a **validation** failure, not an **engineering** failure. The framework separates
two budgets so a malformed/unsupported artifact never burns an engineering iteration:

- **N** (`workflow.max_attempts`, default 3) — maximum ENGINEERING test iterations. Only an
  `ENGINEERING_TEST_FAILED` (valid execution **and** valid analysis, but the feature actually failed)
  advances N and routes to RCA.
- **M** (`workflow.max_validation_retries`, default 5) — maximum STRUCTURAL/OUTPUT-validation retries
  per agent-artifact per iteration. An `INPUT_VALIDATION_FAILED` / `OUTPUT_VALIDATION_FAILED` (schema,
  engineering-rule, or evidence-coverage REJECT) is regenerated up to M times **without** consuming an
  engineering iteration.

### Three failure types (do not conflate)

| Type | Cause | Budget | Routing |
|------|-------|--------|---------|
| `INPUT_VALIDATION_FAILED` | Input gate REJECT | M | fix input/env, re-run input gate; agent does not run |
| `OUTPUT_VALIDATION_FAILED` | Output gate REJECT (malformed/unsupported artifact) | M | regenerate artifact, re-run output gate |
| `ENGINEERING_TEST_FAILED` | Valid output, feature actually failed | N | RCA → Fix Gate → next iteration |

### Deterministic enforcement — `validation_retry_policy.py`

The orchestrator records each validation retry and obeys the printed decision. It is PASSIVE
accounting (counts + thresholds only; it never judges artifact content — the gates do that) and it
refuses to record `ENGINEERING_TEST_FAILED` as a validation retry.

```bash
# on an OUTPUT gate REJECT (not a feature FAIL):
python3 validation/validation_retry_policy.py record \
    --metrics results/metrics.json --agent test-analyzer --iteration 2 \
    --gate OUTPUT --failure-class OUTPUT_VALIDATION_FAILED --violation "status/verdict inconsistent"
# -> {"decision": "RETRY", "consumes_engineering_iteration": false, ...}  (regenerate, re-run gate)
# -> {"decision": "ESCALATE", ...} once retries_used > M  (apply the agent's retry-exhausted fallback)

# remaining budget:
python3 validation/validation_retry_policy.py status  --metrics results/metrics.json --agent test-analyzer --iteration 2
# after a subsequent regeneration passes the gate:
python3 validation/validation_retry_policy.py resolve --metrics results/metrics.json --agent test-analyzer --iteration 2
```

Every retry is persisted to `metrics.json → validation_retries[]` (`agent`, `iteration`, `gate`,
`failure_class`, `retries_used`, `max_validation_retries`, `outcome ∈ {RESOLVED, ESCALATED}`,
`violations[]`) so the validation-retry history is auditable and separate from the engineering
iteration history. Enforced shape: `metrics-schema.json → validation_retries`.

---

## Normalized Failure Class (Gap 2) — `failure_classifier.py`

Every gate/agent outcome is normalized into ONE first-class `failure_class` so the
Validation-vs-Engineering separation (and its security/evidence/environment siblings) is queryable,
not re-derived from prose. Deterministic table lookup; PASSIVE accounting; records to
`metrics.json → step_failures[]`.

```bash
python3 validation/failure_classifier.py --metrics results/metrics.json \
    --agent test-analyzer --iteration 1 --gate ANALYZER_VERDICT --gate-result PASS --verdict FAIL
# -> failure_class = ENGINEERING_TEST_FAILED (budget N)
```

| gate / result | failure_class | budget |
|---------------|---------------|--------|
| INPUT / INVALID | INPUT_VALIDATION_FAILED | M |
| OUTPUT / REJECT | OUTPUT_VALIDATION_FAILED | M |
| SECURITY / REJECTED | SECURITY_VIOLATION | none (hard stop) |
| DOWNLOAD / FAILED | EVIDENCE_UNAVAILABLE | N (re-collect) |
| ANALYZER_VERDICT + verdict=FAIL | ENGINEERING_TEST_FAILED | N |
| ANALYZER_VERDICT + verdict=INCONCLUSIVE | EVIDENCE_UNAVAILABLE | N |
| ENVIRONMENT / not-reachable | ENVIRONMENT_FAILURE | none (recover) |

## Per-Iteration Validation Artifacts (Gap 3) — `record_validation.py`

Each gate outcome is persisted on disk so the validation chain is auditable, not only in stdout:

```
results/iteration_01/<agent>_<gate>_validation.json   # {agent,iteration,gate,validator,status,failure_class,violations[],passed}
results/iteration_02/...
results/validation_summary.json                        # aggregate: totals + per-iteration + failure_class_counts
```

```bash
python3 validation/record_validation.py record --iteration 2 --agent test-analyzer --gate OUTPUT \
    --validator validate_test_analyzer.py --status PASS --failure-class NONE \
    --artifact results/test-analyzer-output.json
python3 validation/record_validation.py summarize   # rebuild results/validation_summary.json
```

## Source-Precedence Check (Gap 4) — `validate_source_precedence.py`

Formalizes the Input Confidence Policy as a machine check (BLOCKING-capable): **an agent may not
assert a CURRENT configuration/runtime fact whose ONLY evidence source is a 10-day `networkNodes/*.txt`
snapshot.** A snapshot establishes MO structure, never live truth; a current-state claim must cite live
node state or current logs.

```bash
python3 validation/validate_source_precedence.py \
    --analyzer results/test-analyzer-output.json --rca results/test-rca-analyzer-output.json
# PASS (exit 0) when every positive current-state claim / CONFIRMED root cause cites >=1 live/log source;
# REJECT (exit 1) on a snapshot-only current-state assertion.
```

Run it alongside the Analyzer §3.9 and RCA §RCA.9 output gates (it complements, does not replace them).

---

## Self-tests / preflight for the new validators

`_new_validators_check.py` covers the Gap 1–4 helpers (same convention as the other `_*_check.py`
harnesses: self-contained, operates on temp copies, exit 0 only if every expectation holds):

```bash
python3 validation/_new_validators_check.py
```

It asserts: the M-budget policy RETRYs within M / ESCALATEs past M / never advances N / refuses
`ENGINEERING_TEST_FAILED`; the failure-classifier truth table; the per-iteration artifact + summary
shape; and the source-precedence PASS/REJECT/mixed behaviour. Each assertion prints the **observed
value** (decision, classified `failure_class`, exit code, REJECT reason) beneath it.

### Detailed 6-agent input/output self-test — `_detailed_agent_selftest.py`

Prints the **actual validator verdict + violation reason** for every one of the 6 agents' INPUT and
OUTPUT gates, with a positive case (good fixture → ACCEPT) and a negative case (one field mutated →
REJECT). Use this when you want to read exactly what each gate checked and why:

```bash
python3 validation/_detailed_agent_selftest.py                 # all 6 agents, full detail
python3 validation/_detailed_agent_selftest.py --agent analyzer # one agent
```

Exit 0 iff every gate accepted the good fixture and rejected the mutated one.

Full preflight suite (all should exit 0):

```bash
for c in _preflight_check _rule_coverage_check _integration_check \
         _metrics_integration_check _command_subloop_integration_check \
         _new_validators_check _detailed_agent_selftest; do
  python3 "validation/$c.py" >/dev/null && echo "$c OK" || echo "$c FAIL"
done
```
