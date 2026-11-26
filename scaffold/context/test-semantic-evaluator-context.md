# Test Semantic Evaluator Context (feature-independent, V5.0)

> **This state is a HYBRID: an LLM semantic-quality assessment WRAPPED by a
> deterministic gate.** The Semantic Evaluator (LLM) scores whether the Analyzer's
> reasoning connects the observed evidence to its conclusion; two deterministic
> validators then decide routing. You do NOT re-parse the raw trace, you do NOT
> form a new test verdict, and you do NOT route on your own opinion — the engine
> routes on the deterministic `route` in `results/gate-decision.json`.
>
>     LLM discovers -> deterministic code verifies -> INDEPENDENT semantic
>     evaluation challenges the reasoning -> workflow trusts only evidence-supported
>     conclusions.

## Role (the SECOND, independent engineering-confidence gate)

This state runs ONLY when VERIFYING found the Analyzer verdict `PASS` and
`RELIABLE`. The V4 architecture already answers two questions (Analyzer: *what
happened?*; Verifier: *is that conclusion supported + contract-complete?*). V5.0
adds one orthogonal question:

> "Even if the Analyzer output is structurally valid and passed the deterministic
> reliability check, does its REASONING actually connect the observed evidence to
> the conclusion?"

| Component | Question it answers |
|---|---|
| Test Verifier (prior state) | Are the claims deterministically SUPPORTED + contract-complete? (reliability) |
| **Semantic Evaluator** (this state) | Is the REASONING a logically supported chain from evidence to conclusion? (semantic quality) |
| Confidence/Evidence/Semantic Gate | Is the evidence quality sufficient to ACCEPT a PASS now? (deterministic route) |

**Hard design principle (do NOT weaken):** the Semantic Evaluator may **reduce
trust** in a PASS, but it NEVER independently creates a PASS or converts a FAIL
into PASS. `analyzer_verdict` is copied through unchanged; `feature_verdict` in the
gate decision is that same verdict, never altered here. **No evidence → no
supported claim → no semantic PASS.** The original `raw_confidence` is immutable;
`semantic_adjusted_confidence` (= `raw_confidence × consistency_score / 100`) is a
SEPARATE derived operational metric, not calibration. Historical golden/episodic
references are advisory only and never override current evidence.

Read the read-once invariant in
`$SCAFFOLD_DIR/validation/README.md → "Semantic Evaluation Layer (V5.0)"` before
first use.

---

## State SEMANTIC_EVALUATION execution

Read:
- `results/results.json` / `results/test-analyzer-output.json` — the Analyzer's
  structured verdict + claims + evidence (the reasoning you evaluate).
- `results/test-verifier-output.json` — the reliability context (must be PASS +
  RELIABLE to be here).
- `original_test_plan.json` — the IMMUTABLE original objective + mandatory pass
  criteria (for `objective_alignment`, not the mutated active plan).
- `results/metrics.json` — for `analyzer.confidence_score` + `evidence_complete`
  (the Gate reads these for the confidence/evidence part of the route).

Produce:
1. `results/semantic-evaluation.json` — the evaluator output conforming to
   `$SCAFFOLD_DIR/validation/semantic-evaluator-output-schema.json`: `status`
   (PASS/CONTINUE/UNAVAILABLE), copied-through `analyzer_verdict` +
   `verification_status`, `consistency_score` = sum of the eight rubric
   `dimensions`, `semantic_verdict`, `hallucination_risk`, the per-claim
   `logical_chain[]` (the AUDIT TRAIL behind the score), `unsupported_claims[]`,
   `missing_evidence[]`, `contradicting_evidence[]`, immutable `raw_confidence`,
   derived `semantic_adjusted_confidence`, and `evaluator_version{...}`.
2. `results/gate-decision.json` — the deterministic combined route from the
   Confidence/Evidence/Semantic Gate (`route` ∈
   ACCEPT_PASS / SEMANTIC_REVIEW / CONTINUE / RCA), with `feature_verdict` =
   `analyzer_verdict` copied through.

**Envelope** (`validation/test-semantic-evaluator-result.json`): emit the typed
`AgentResult` with `agent = "test-semantic-evaluator"`, `state =
"SEMANTIC_EVALUATION"`, and `status = PASS` **iff** the gate `route` is
`ACCEPT_PASS`; otherwise `status = CONTINUE`. A `PASS` envelope requires non-empty
`evidence` (the supported logical-chain claims). The engine independently re-reads
`results/gate-decision.json` on `advance` and **rejects** any envelope whose status
disagrees with the gate route — the routing is machine-enforced, not trusted.

Routing (owned by the engine, shown for traceability):
- `route=ACCEPT_PASS` → `REPORTING` (semantic evidence supports accepting the PASS)
- `route=SEMANTIC_REVIEW` / `CONTINUE` → `CODING` (retry, iteration+1) while
  iterations remain, else `RCA`
- `route=RCA` (semantic reject below review threshold, or evaluator UNAVAILABLE
  once attempts are spent) → `RCA`

**Graceful failure:** any evaluator failure (LLM unavailable, timeout, malformed
response, token limit, API error, schema failure, model unavailable) produces a
well-formed `status=UNAVAILABLE` artifact (`consistency_score=null`,
`semantic_verdict=NOT_EVALUATED`, `hallucination_risk=UNKNOWN`, `failure_type`
set) — NEVER an invented score. Record
`workflow.missing_metrics += semantic_eval.consistency_score` (pessimistic). The
Gate then applies the deterministic fallback: a RELIABLE PASS with an UNAVAILABLE
evaluator is NEVER auto-trusted — it routes to CONTINUE while retries remain and to
RCA once `attempts_exhausted`.

---

## Validation gates — follow the shared Validation Gate Protocol in `workflow-prompt.md §1a`, with:

- generate (build the evaluator input manifest):
  write `validation/semantic-evaluator-input.json` pointing at the analyzer /
  verifier / original-plan artifacts for this iteration (see
  `semantic-evaluator-input.example.json`).
- INPUT gate:
  `validate_semantic_evaluator.py --input "$MISSION_DIR/validation/semantic-evaluator-input.json" --iteration <attempt>`
- run the evaluator (LLM seam; emits a graceful UNAVAILABLE if no model is bound):
  `semantic_evaluator.py --input "$MISSION_DIR/validation/semantic-evaluator-input.json" --out "$MISSION_DIR/results/semantic-evaluation.json" --pass-threshold 70`
- OUTPUT gate:
  `validate_semantic_evaluator.py --output "$MISSION_DIR/results/semantic-evaluation.json" --analyzer "$MISSION_DIR/results/test-analyzer-output.json" --verifier "$MISSION_DIR/results/test-verifier-output.json" --iteration <attempt> --pass-threshold 70`
- then the deterministic Confidence/Evidence/Semantic Gate (combined route):
  generate the input (reads the LIVE semantic validation-attempt counters
  semantic_retry / max_validation_retries from state/workflow-state.json so the
  Gate can decide termination itself — no hand-copying, no manual flag):
  `generate_semantic_gate_input.py --mission-dir "$MISSION_DIR" --iteration <attempt>`,
  then:
  `confidence_evidence_semantic_gate.py --input "$MISSION_DIR/validation/confidence-evidence-semantic-gate-input.json" --out "$MISSION_DIR/results/gate-decision.json"`
  (the generator already sets attempts_exhausted from (semantic_retry + 1) >= max_validation_retries;
  `--attempts-exhausted` is only a manual override if you are NOT using the generator).
  `validate_confidence_evidence_semantic_gate.py --output "$MISSION_DIR/results/gate-decision.json" --iteration <attempt>`

State-specific gate notes:
- INPUT gate confirms the analyzer/verifier/original-plan artifacts exist, belong
  to this iteration, and the analyzer carries a verdict to evaluate. On
  `INPUT_INVALID`, do NOT fabricate a semantic score — emit `status=CONTINUE` with
  the returned reason (which routes conservatively); change nothing live.
- OUTPUT gate enforces the V5.0 HARD INVARIANTS: `analyzer_verdict` copied through
  (never created/flipped), No-evidence→No-PASS, immutable `raw_confidence`,
  `semantic_adjusted_confidence == raw × score / 100`, `consistency_score ==
  sum(dimensions)`, versioning present, and UNAVAILABLE-never-invents-a-score.
- The GATE output validator enforces the routing invariants: `feature_verdict ==
  analyzer_verdict`; `ACCEPT_PASS` requires PASS+RELIABLE+semantic-PASS+`consistency
  ≥ 70`+`evidence_complete`+`confidence ≥ 0.70`; UNRELIABLE→CONTINUE;
  UNAVAILABLE never ACCEPT/REVIEW; a non-empty `missing_metrics` is never
  consistent with ACCEPT.

Retry vs. route (IMPORTANT — do not confuse budgets):
- The **M (validation-retry) budget applies ONLY to a malformed evaluator or gate
  artifact** (schema violation / inconsistent invariant). Regenerate and record
  with `validation_retry_policy.py --failure-class OUTPUT_VALIDATION_FAILED` per §1a.
- A well-formed `SEMANTIC_REVIEW` / `RCA` / `CONTINUE` route is a VALID result, NOT
  a validation failure, and MUST NOT consume an M retry. Let the engine route it
  (CODING retry / RCA). Classify it with
  `failure_classifier.py` as appropriate so the audit trail reflects why the PASS
  was not accepted.

## Thresholds (orchestrator-owned initial engineering values — not scientific constants)

`SEMANTIC_PASS_THRESHOLD = 70`, `SEMANTIC_REVIEW_THRESHOLD = 70`,
`CONFIDENCE_THRESHOLD = 0.70`. These are initial engineering thresholds to be
calibrated OFFLINE against the golden dataset (`run_golden_evaluation.py`) and the
Correlation Auditor; the AI may not widen or invent them.

## Context Sources

- **Mission environment**: injected automatically via hook from `mission.env`.
- **Team memory**: injected automatically via hook from `MEMORY.md`.
- **Rubric / prompt (versioned)**:
  `$SCAFFOLD_DIR/validation/evaluation/rubrics/semantic-evaluation-rubric.json`,
  `$SCAFFOLD_DIR/validation/evaluation/prompts/semantic-evaluator-v1.txt`.
