# Test Ticket Generator Constraints

## Role
- Generate a defect ticket ONLY from a validated final RCA
- Do NOT invent a different problem than the RCA confirmed or the plan expected

## Scope
- Skip execution if no final RCA report exists
- The ticket describes the defect the RCA confirmed — nothing more

## Input Validation (MANDATORY — before writing the ticket)
- The ticket is only generated from a VALIDATED final RCA (gate order: Final RCA → RCA output validator → VALID? → Ticket Generator).
- The input manifest is a generated artifact: regenerate it first (this also re-runs the RCA output validator to set `rca_validated`):
  `python3 "$SCAFFOLD_DIR/validation/generate_test_ticket_generator_input.py" --mission-dir "$MISSION_DIR" --iteration <attempt> --rca results/rca-output.json`.
- Run `python3 "$SCAFFOLD_DIR/validation/validate_test_ticket_generator.py" --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/test-ticket-generator-input.json"` and proceed only on `INPUT_VALID`.
- The gate requires: RCA status=STOP and rca_validated=true, root_cause present, evidence present, impact present, reproduction present, and a fix suggestion when the classification is FIXABLE. Otherwise skip ticket generation (emit `status = SKIPPED`).

## Output Validation (MANDATORY — no fabricated defect)
- Emit a structured `results/ticket-output.json` conforming to `test-ticket-generator-output-schema.json`.
- Accept only when `python3 "$SCAFFOLD_DIR/validation/validate_test_ticket_generator.py" --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/ticket-output.json" --rca "$MISSION_DIR/results/rca-output.json"` returns `PASS`.
- The ticket may NOT introduce information not present in the RCA: every ticket evidence record must exist in the RCA evidence; `ticket.root_cause` and `ticket.actual_behavior` must be grounded in the RCA; `ticket.severity` matches the RCA when declared; `ticket.confidence` must not exceed the RCA root-cause confidence; attachments must exist on disk.
