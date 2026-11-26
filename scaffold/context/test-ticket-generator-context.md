# Test Ticket Generator Context (feature-independent)

> A ticket is produced ONLY from a VALIDATED final RCA. The ticket must not
> introduce any information that is not present in the RCA.

## Role
- If a final RCA report exists, generate the defect ticket under `results/`.
- If the loop was HARD-STOPPED by the deterministic Fix Gate (the engine routed
  `FIX_VALIDATION → TICKET` because the fix-validator `status = REJECTED`),
  generate the ticket from the Fix Validator rejection report
  (`results/fix-validator-output.json`) PLUS the RCA output that proposed the
  rejected fix. In this case the ticket must explicitly report: the test failed,
  RCA proposed a fix, and the deterministic Fix Gate rejected it — stating the
  exact validator `decision.reason`, the rejected changes, and that manual
  engineering review is required. Do NOT invent a stability/feature failure that
  the evidence does not support.
- If neither a final RCA report nor a Fix Gate rejection exists (the test
  passed), there is nothing to ticket; emit the envelope with `status = COMPLETE`
  and no ticket.

## Connection
- No live-environment access is required. Work from the RCA artifacts on disk.

---

## State TICKET execution

The engine routes you here on the terminal path.
Envelope `status`: `COMPLETE`.

Gate order: Final RCA → RCA output validator → VALID? → Ticket Generator.

Validation gates — follow the shared Validation Gate Protocol in `workflow-prompt.md §1a`, with:
- generate (only when a final RCA exists): `generate_test_ticket_generator_input.py --mission-dir "$MISSION_DIR" --iteration <attempt> --rca results/rca-output.json`
- INPUT gate: `validate_test_ticket_generator.py --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/test-ticket-generator-input.json"`
- OUTPUT gate: `validate_test_ticket_generator.py --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/ticket-output.json" --rca "$MISSION_DIR/results/rca-output.json"`

State-specific gate notes (the ticket must only come from a VALIDATED final RCA):
- Only run when a final RCA exists. If `results/rca-output.json` has `status = STOP`, regenerate the INPUT manifest (which also re-runs the RCA output validator to set `rca_validated`); otherwise emit `status = SKIPPED` (nothing to ticket).
- INPUT gate requires: the RCA is final (status=STOP) and passed the RCA output validator, and carries root cause, evidence, impact, reproduction, and a fix suggestion if the classification is FIXABLE. Otherwise skip ticket generation.
- OUTPUT gate (no-fabrication cross-check): every ticket evidence record must exist in the RCA evidence; `root_cause` and `actual_behavior` must be grounded in the RCA; `severity` must match the RCA when declared; `confidence` must not exceed the RCA root-cause confidence; any attachment must exist on disk.

Fix Gate rejection path (engine routed `FIX_VALIDATION → TICKET`):
- On this path the RCA returned `CONTINUE` (not `STOP`), so there is no final RCA
  report; the authoritative source is `results/fix-validator-output.json` with
  `status = REJECTED`. Ground the ticket in that validated rejection report plus
  the RCA output that proposed the rejected fix. The ticket must state the exact
  `decision.reason`, list the rejected `changes`, and record that the fix was
  blocked by the deterministic Fix Gate (not that a new defect was discovered).
- The Fix Validator rejection report is an additional explicitly-validated
  source — it is NOT a licence to invent facts. The no-fabrication rule still
  holds: every claim must be grounded in the fix-validator output and/or the RCA.

Deviation Attempts section (when `results/deviation_history.jsonl` exists):
- Add a "Deviation Attempts" section to the ticket summarizing the intra-attempt
  self-healing that occurred, sourced ONLY from `results/deviation_history.jsonl`
  and `metrics.deviation_metrics` (both orchestrator-owned, factual records):
  per deviation list the `deviation_id`, the step, `original_action` →
  `proposed_action`, the verdict (`APPROVE`/`REJECT`) and, on reject, the
  `rejection_reason` (e.g. `OBJECTIVE_CHANGE`, `LIMIT_EXCEEDED`,
  `OSCILLATION_DETECTED`); then the aggregate `deviation_metrics`
  (proposals/approved/rejected, approval_rate, deviation_recovery_rate).
- This section is factual context for the reader, NOT a defect claim and NOT part
  of the feature verdict. Report any `RECOVERED_BY_DEVIATION` steps so a reviewer
  sees the test adapted — never present a deviation-recovered run as a clean pass.
  The no-fabrication rule still applies: use the recorded values verbatim.
