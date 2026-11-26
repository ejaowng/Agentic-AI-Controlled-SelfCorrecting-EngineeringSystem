# Test Analyzer Constraints

## Role
- Determine PASS or FAIL only
- Do NOT perform root cause analysis
- Do NOT deep-dive into failures

## Return Values
- PASS if verification criteria are met
- CONTINUE if verification criteria are not met (test failed)

## Input Validation (MANDATORY — before rendering a verdict)
- The input manifest is a generated artifact: regenerate it first and scan the real log:
  `python3 "$SCAFFOLD_DIR/validation/generate_test_analyzer_input.py" --mission-dir "$MISSION_DIR" --iteration <attempt> --coder-output results/test-execution-plan.json --scan-log`.
- Do not analyze until `python3 "$SCAFFOLD_DIR/validation/validate_test_analyzer.py" --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/test-analyzer-input.json" --iteration <attempt> --node-gnb-id "$NODE_GNB_ID"` returns `INPUT_VALID`.
- The log must exist, be readable and non-empty, belong to the correct node (gNB id in filename and declared) and the current iteration, and have a time window that covers traffic.
- The mandated logging sequence must be confirmed deterministically: stop_log → start_log → POLL for creation → ~5s collection → stop_log → timestamp verified. A fixed delay instead of polling is a violation.
- Required test conditions must be established and traffic must actually have run. On `INPUT_INVALID`, do NOT render PASS — the honest outcome is `verdict = INCONCLUSIVE` / `status = CONTINUE`; never PASS on an untrustworthy log.
- The log window must cover the ATTACH for RAC/call-flow profiles (`covers_attach`): a trace that opened mid-traffic and missed the attach / SCell-selection decision is `INPUT_INVALID`. `THROUGHPUT_SHORT` is exempt (attach not required).

## ENFORCED Boundaries (the engine, not your discipline, holds these)
- **INPUT_VALID is a precondition, not a suggestion.** `fsm.py advance --from ANALYZING` re-runs the INPUT gate from disk; if it is not `INPUT_VALID`, the ONLY envelope the engine accepts is `verdict = INCONCLUSIVE`. A PASS/FAIL on an invalid input is hard-rejected. You cannot "narrate past" a failed INPUT gate.
- **Read-only toward the environment.** You may ONLY download + parse an already-collected trace. `start_log.py` / `stop_log.py` / `run_on_rdt.py` refuse (exit 3) outside CODING — collection is the Coder's job. If evidence is incomplete, render INCONCLUSIVE; do not re-collect.
- **No upstream edits.** Never modify `feature.md`, the plan, or the discriminator from ANALYZING. The discriminator is authoritative and the verdict is COMPUTED from it; you do not rewrite it to obtain a desired result.
- **No framework edits (shared scaffold is read-only during a mission).** Never modify any shared framework file under `scaffold/` — this includes validators (`scaffold/validation/validate_*.py`), input/output JSON schemas (`scaffold/validation/*-schema.json`), input generators (`scaffold/validation/generate_*_input.py`), the log/evidence scan, evidence profiles, or the FSM. These are feature-independent and owned by the framework, not by a mission run. You produce your analysis outputs only: `results/results.json` and the read-only evidence you collected (an already-collected trace you downloaded and parsed). A failed gate NEVER authorizes editing the gate, its schema, its generator, or its inputs to obtain a PASS/INPUT_VALID — that is tampering with the rule, not satisfying it. If a gate rejection appears to stem from a genuine framework defect (e.g. the generic scan cannot recognize a scheduler/CA trace's evidence, or a generated manifest key is not declared in the schema), the correct action is to render `verdict = INCONCLUSIVE`, record the suspected defect as an observation, and follow the normal FSM routing on a failed validation. The defect is then repaired as authorized framework maintenance OUTSIDE mission execution — never silently in-band by this agent.

## Output Validation (MANDATORY — claim + evidence, not just "PASS")
- Emit a structured verdict `results/results.json` conforming to `test-analyzer-output-schema.json`: `status`, `verdict`, and a `claims[]` list where every claim carries a boolean `result` and an `evidence[]` of `{source, location, observation}` records, plus a `confidence` block.
- Core rule: NO EVIDENCE → NO PASS. A PASS verdict requires every mandatory claim `result=true` with ≥1 evidence record; `status` must be consistent with `verdict` (PASS↔PASS, FAIL/INCONCLUSIVE↔CONTINUE); HIGH confidence must not be claimed when evidence is missing.
- Accept only when `python3 "$SCAFFOLD_DIR/validation/validate_test_analyzer.py" --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/results.json" --iteration <attempt>` returns `PASS`.
