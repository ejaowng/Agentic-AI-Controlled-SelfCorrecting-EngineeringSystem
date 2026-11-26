# Test Verifier Context (feature-independent)

> **This state is a DETERMINISTIC gate, not an LLM analysis step.** You do NOT
> re-read the trace, you do NOT form a new test conclusion, and you do NOT use
> generative reasoning to decide PASS/FAIL. The Analyzer already discovered and
> interpreted the evidence. Your only job here is to run the deterministic
> Verifier over the Analyzer's structured output and report whether that
> conclusion is *sufficiently supported*.
>
>     LLM discovers  ->  deterministic code verifies  ->  workflow trusts only
>                                                          verified analysis.

## Role (the engineering-confidence gate for the Analyzer)

- The **Test Analyzer** is the analytical authority for broad log interpretation
  ("here is what I think happened", with claims + evidence).
- The **Test Verifier** is the deterministic authority for whether the
  Analyzer's result is sufficiently supported by the test contract and the cited
  evidence ("is that conclusion actually supported?").

The Verifier **copies the Analyzer's verdict through unchanged**
(`analyzer_verdict`) and reports only the **reliability** of that verdict:

| verification_status | meaning |
|---|---|
| `RELIABLE`     | the Analyzer's verdict is supported by the contract + evidence |
| `UNRELIABLE`   | the verdict is not sufficiently supported, or is contradicted |
| `INCONCLUSIVE` | evidence is insufficient to decide |

The key concept is **"reliable", not "correct"**. The Verifier never invents a
new verdict and never routes on an LLM opinion.

---

## State VERIFYING execution

Read:
- `results/results.json` — the Analyzer's structured output (verdict + claims +
  evidence) for THIS iteration. This is the thing you are verifying.
- `results/test-plan.json` — the test contract (mandatory `pass_criteria`).
- `results/test-execution-plan.json` — coder execution evidence.

Produce (deterministically, from the Verifier output — do not hand-write a
verdict): `results/test-verifier-output.json`, conforming to
`$SCAFFOLD_DIR/validation/test-verifier-output-schema.json`. It must contain:
- `analyzer_verdict` — copied UNCHANGED from `results/results.json`.
- `verification_status` — `RELIABLE | UNRELIABLE | INCONCLUSIVE` from the checks.
- `verified_claims` / `failed_claims` — each referencing a REAL Analyzer claim.
- `evidence_validation` — `PASS | FAIL | INCONCLUSIVE`.
- `status` — `PASS` **iff** `analyzer_verdict=PASS AND verification_status=RELIABLE`;
  otherwise `CONTINUE`.

**Envelope** (`validation/test-verifier-result.json`): emit the typed
`AgentResult` with `agent = "test-verifier"`, `state = "VERIFYING"`, and
`status` copied from the Verifier output's `status` field. A `PASS` envelope
requires non-empty `evidence` (the verified claims). The engine independently
re-reads `results/test-verifier-output.json` on `advance` and **rejects** any
envelope whose status disagrees with the Verifier verdict — so the routing
status is machine-enforced, not trusted.

Routing (owned by the engine, shown here for traceability):
- `analyzer PASS + RELIABLE`   → `REPORTING`
- `analyzer FAIL + RELIABLE`   → `RCA` (a supported failure → root-cause)
- `any result + UNRELIABLE`    → `RCA` (controlled re-analysis / more evidence)
- `INCONCLUSIVE`               → `RCA`

Any `UNRELIABLE` result cannot be trusted for a REPORTING route. The RCA state's
existing OBSERVED / INFERRED / CONFIRMED / UNKNOWN vocabulary is where an
"evidence insufficient" outcome is followed up.

---

## Validation gates — follow the shared Validation Gate Protocol in `workflow-prompt.md §1a`, with:

- generate:
  `generate_test_verifier_input.py --mission-dir "$MISSION_DIR" --iteration <attempt>`
- INPUT gate:
  `validate_test_verifier.py --input "$MISSION_DIR/validation/test-verifier-input.json" --iteration <attempt> --analyzer "$MISSION_DIR/results/results.json"`
- OUTPUT gate:
  `validate_test_verifier.py --output "$MISSION_DIR/results/test-verifier-output.json" --iteration <attempt> --analyzer "$MISSION_DIR/results/results.json" --contract "$MISSION_DIR/results/test-plan.json"`

State-specific gate notes:
- INPUT gate confirms the Analyzer output exists / belongs to this iteration /
  carries a verdict, the test contract and coder output exist, and the cited log
  exists / is readable / non-empty (existence only — the Verifier does NOT
  re-parse the trace). On `INPUT_INVALID`, do NOT render a reliability verdict —
  the honest outcome is `verification_status = INCONCLUSIVE` / `status = CONTINUE`
  (which routes to RCA). Change nothing in the live environment.
- OUTPUT gate (the independent checks the analyzer gate cannot do):
  `analyzer_verdict` copied through unchanged; CONTRACT-COMPLETENESS (every plan
  `pass_criteria[].criterion` maps to a verified/failed claim, and `RELIABLE`
  requires every criterion VERIFIED); and the RELIABILITY/ROUTING consistency
  (any failed MANDATORY claim → `UNRELIABLE`; `analyzer_verdict=INCONCLUSIVE` →
  `verification_status=INCONCLUSIVE`; `status=PASS` iff `PASS + RELIABLE`).

Retry vs. route-to-RCA (IMPORTANT — do not confuse the two budgets):
- The **M (validation-retry) budget applies ONLY to a malformed verifier
  artifact** — i.e. the verifier INPUT/OUTPUT gate itself returns
  `INPUT_INVALID`/`REJECT` (schema violation, invented claim, inconsistent
  status/verdict). In that case regenerate the verifier output and record it with
  `validation_retry_policy.py --failure-class OUTPUT_VALIDATION_FAILED` per §1a.
- A well-formed verifier output whose **`verification_status` is `UNRELIABLE` or
  `INCONCLUSIVE` is NOT a validation failure and MUST NOT consume an M retry.**
  It is a valid result that says the Analyzer's conclusion is not sufficiently
  supported. Classify it with
  `failure_classifier.py --gate VERIFIER_VERDICT --verdict <RELIABLE|UNRELIABLE|INCONCLUSIVE>`
  (UNRELIABLE → `ANALYSIS_UNRELIABLE` [N]; INCONCLUSIVE → `EVIDENCE_UNAVAILABLE`
  [N]) and let the engine **route to RCA** — never retry-loop the verifier on a
  legitimately untrustworthy analysis.

## Context Sources

- **Mission environment**: injected automatically via hook from `mission.env`.
- **Team memory**: injected automatically via hook from `MEMORY.md`.
- No feature-specific prompt/constraints: this gate is deterministic.
