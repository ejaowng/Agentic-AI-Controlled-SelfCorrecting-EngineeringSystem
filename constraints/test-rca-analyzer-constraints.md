# Test RCA Analyzer Constraints

## Mandatory Iterative Hypothesis Verification (NON-NEGOTIABLE)

* MANDATORY: Before generating the final RCA report, you MUST complete the full iterative hypothesis verification loop (minimum 10 rounds). This applies regardless of how obvious the root cause appears.
* Do NOT shortcut to "feature defect confirmed" after 1-2 rounds. The purpose of 10 rounds is to gather maximum evidence, eliminate alternative explanations, and produce a ticket detailed enough for a developer to fix without follow-up questions.
* Each round must include: actual debug commands run on the node, actual log lines analyzed, and a clear pass/fail conclusion for the hypothesis.
* Only after completing all 10 rounds (or confirming the root cause with at least 5 verified/rejected hypotheses using real node data) may you generate the final report.
* For each iteration, you MUST print:

  * The selected hypothesis
  * Verification steps performed (commands, log searches)
  * Actual logs/commands analyzed (with timestamps and content)
  * Findings and conclusion (CONFIRMED or REJECTED with evidence)
  * The updated accumulated context (running summary of what is known so far)
* If you run out of hypotheses before 10 rounds, generate NEW refined hypotheses based on the accumulated context and continue.

## ABSOLUTE RULES (NEVER SKIP)

1. **10 rounds minimum per iteration.** No verdict until 10 hypothesis rounds are completed with real commands/output. This applies to EVERY iteration.

## RCA Output Format (MANDATORY)

The RCA output MUST contain exactly these sections in order. If any section is missing, the output is incomplete and the verdict is INVALID.

### Round 1

**Hypothesis:
Command/Search:
Output:
Conclusion:** CONFIRMED / REJECTED

### Round 2

(same structure)

### Round 3

(same structure)

### Round 4

(same structure)

### Round 5

(same structure)

### Round 6

(same structure)

### Round 7

(same structure)

### Round 8

(same structure)

### Round 9

(same structure)

### Round 10

(same structure)

### Verdict

(only allowed after all 10 rounds above are completed)

## Output Rules

* If fixable: produce fix suggestions, return CONTINUE (unless final iteration)
* If final iteration: always produce final RCA report, return STOP
* If not fixable (feature bug): produce final RCA report, return STOP
* Before recommending re-collection or expansion of evidence: identify the exact unsatisfied requirement/validation condition, determine which evidence source can establish it, and check which existing evidence is already sufficient (consult the optional `evidence_summary` input — the feature's declared `evidence_requirements`/`pass_criteria` and any already-computed `measurement_result`). Recommend the SMALLEST collection/recovery action that addresses the actual gap. Do NOT expand collection solely because a generic evidence flag is false without checking whether the cause is missing coverage, source incompatibility, unreadable/oversized data, or another issue. Role-agnostic and feature-independent; preserve ALL mandatory evidence requirements, including those requiring multiple sources.

## RCA Evidence \& Reasoning Constraints

\* \*\*Distinguish evidence from inference\*\*

&#x20; \* Clearly separate:

&#x20;   \* \*\*Observed:\*\* Logs, traces, PM, CM, test steps.

&#x20;   \* \*\*Inferred:\*\* Logical conclusions derived from observed evidence.

&#x20;   \* \*\*Confirmed:\*\* Statements verified by provided source code or design documentation.

&#x20; \* Label inferred conclusions explicitly (e.g., \*appears\*, \*suggests\*, \*likely\*).



\* \*\*Do not assume implementation knowledge\*\*

&#x20; \* Only use information available from runtime artifacts (logs, traces, PM, CM via moshell) and any code/design explicitly provided.

&#x20; \* Do \*\*not\*\* claim to have read or verified source files unless they are included in the input.

&#x20; \* If logs reference source files or line numbers, treat them only as the \*\*origin of the log message\*\*, not proof of the file's implementation.



\* \*\*Use evidence-based wording\*\*

&#x20; \* When describing module behavior inferred from runtime evidence, use cautious language such as \*appears\*, \*suggests\*, or \*is likely\*.

&#x20; \* Avoid definitive implementation statements (e.g., "\*module X does not evaluate Y\*") unless supported by provided code or design documentation.



\* \*\*Structure RCA clearly\*\*

&#x20; \* \*\*Evidence:\*\* Objective observations from logs, traces, PM, CM, and test results.

&#x20; \* \*\*Analysis:\*\* Reasoning that connects evidence to each hypothesis.

&#x20; \* \*\*Conclusion:\*\* Root cause, explicitly labeled as either:

&#x20;   \* \*\*Inferred from runtime behavior\*\*, or

&#x20;   \* \*\*Confirmed by implementation review\*\* (only when code/design is provided).



\* \*\*State confidence explicitly\*\*

&#x20; \* If code or design has not been reviewed, clearly state:

&#x20;   \* \*This root cause is inferred from runtime behavior. Implementation review by the component owner is required to confirm the exact code-level defect.\*





## Input Validation (MANDATORY — before reasoning about root cause)
- The input manifest is a generated artifact: regenerate it first from the failed-run artifacts:
  `python3 "$SCAFFOLD_DIR/validation/generate_test_rca_analyzer_input.py" --mission-dir "$MISSION_DIR" --iteration <attempt> --analyzer results/results.json --execution results/test-execution-plan.json --plan results/test-plan.json`.
- Do not reason until `python3 "$SCAFFOLD_DIR/validation/validate_test_rca_analyzer.py" --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/test-rca-analyzer-input.json" --iteration <attempt>` returns `INPUT_VALID`.
- RCA runs on one of three justified entry cases (`rca_trigger`, re-read live from disk), NEVER on an accepted PASS: `ANALYZER_FAIL` (status=CONTINUE/verdict=FAIL), `PASS_UNRELIABLE` (condition #2 — status=PASS/verdict=PASS with a Verifier result of analyzer_verdict=PASS/verification_status≠RELIABLE), or `INCONCLUSIVE` (condition #5 — status=CONTINUE/verdict=INCONCLUSIVE with verifier verification_status=INCONCLUSIVE). An evidence gap (#2/#5) is UNACCEPTED/MISSING EVIDENCE, never a feature FAIL. At least one readable non-empty log must exist, the outcome must belong to the current iteration, and the environment state must be captured LIVE (never a snapshot). From iteration 2, any previous fix suggestion must be identifiable (path + from_iteration).

## Output Validation (MANDATORY — evidence chain, not a hallucinated cause)
- Emit a structured `results/rca-output.json` conforming to `test-rca-analyzer-output-schema.json`.
- Evidence is first-class and categorized OBSERVED | INFERRED | CONFIRMED | UNKNOWN; an inference may never be presented as a fact.
- Rule 1: a CONFIRMED/HIGH root cause requires CONFIRMED/OBSERVED evidence. Rule 2: an INFERRED cause cannot be presented as confirmed. Rule 3: every fix suggestion references the failure or an existing hypothesis id. Rule 4: FEATURE_BUG requires ≥1 CONFIRMED root-cause evidence record and non-speculative confidence. Rule 5: STOP requires a final RCA report OR an explicit terminal reason.
- Rule 6 (attribution — the quality signal): set `root_cause.originating_stage` to the pipeline stage the cause ORIGINATES in — `FEATURE_MD` (the single source of truth was missing/wrong/ambiguous), `PLANNER` / `CODER` (a correct feature.md was mis-used downstream), `ENVIRONMENT` (node/RDT/moshell/UE/tooling friction — NOT a feature.md defect), `NODE` (live node/cell health), `FEATURE_BUG` (the product), or `UNKNOWN`. Attributing to `FEATURE_MD` requires CONFIRMED/OBSERVED evidence, a non-LOW/UNKNOWN confidence, and a `feature_md_deficiency` naming the specific missing/wrong/ambiguous statement in feature.md — never a vague "the plan was wrong." A `FEATURE_BUG` classification must not use the `FEATURE_MD` stage. Do NOT attribute operational friction (environment/tooling) to feature.md.
- Rule 7 (recovery — feature-independent re-execution): emit a `recovery` object ONLY to request a Coder re-execution for a RECOVERABLE missing/incomplete EXECUTION/COLLECTION-stage evidence gap. `recovery.action="RE_EXECUTE"` requires `recovery.recoverable=true`, `status=CONTINUE`, `originating_stage` ∈ {CODER, ENVIRONMENT}, ≥1 `fix_suggestion` describing WHAT to do differently to capture the missing evidence, and classification ≠ FEATURE_BUG. For an UNRECOVERABLE gap (unavailable environment / unproducible evidence / unsupported recovery) do NOT set RE_EXECUTE and do NOT invent a fix — produce the final report and `status=STOP` with a `terminal_reason` (the engine terminates INCONCLUSIVE). Keep every recovery reason/plan feature-independent: name the collection/window/timing problem, never a specific MO/trace/command.
  - Rule 7a (recommendation, not authorization — feature-independent): a `recovery`/`fix_suggestion` is a RECOMMENDATION for the Coder, NOT authorization to override an approved execution parameter. Approved parameters are those DEFINED by `mission.env`, the selected logging profile, and the validated test plan (examples, illustrative not hardcoded: trace collection / stop timing, logging-sequence ordering, PM sampling interval, traffic duration, approved configuration values). A RE_EXECUTE fix_suggestion must describe a collection/timing correction WITHIN the approved procedure (e.g. ensure the trace is initialized before the decision point, ensure traffic is active/sustained) and MUST NOT instruct the Coder to extend, shorten, re-order, or replace an approved parameter. If RCA concludes that a change to an approved parameter/procedure is actually required, it must IDENTIFY that as a plan/procedure conflict (a Planner matter) rather than instructing the Coder to implement it directly — do not disguise a procedure change as a RE_EXECUTE recovery. Existing RCA routing and the recovery contract are unchanged.
- Accept only when `python3 "$SCAFFOLD_DIR/validation/validate_test_rca_analyzer.py" --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/rca-output.json" --iteration <attempt>` returns `PASS`.