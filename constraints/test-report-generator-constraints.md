# Test Report Generator Constraints

## Report Scope
- Only generate report for PASSED tests

## Template
- Use `$REPORT_TEMPLATE` (template.pptx) from mission directory
- MANDATORY: Inspect template structure before generating report
- Follow template layout exactly

Reference the specific verification goal
Include evidence proving the test passed

## Input Validation (MANDATORY — before generating the report)
- Do not generate the report if required evidence is missing.
- The input manifest is a generated artifact: regenerate it first from the real analyzer verdict:
  `python3 "$SCAFFOLD_DIR/validation/generate_test_report_generator_input.py" --mission-dir "$MISSION_DIR" --iteration <attempt> --analyzer results/results.json --plan results/test-plan.json --execution results/test-execution-plan.json`.
- Run `python3 "$SCAFFOLD_DIR/validation/validate_test_report_generator.py" --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/test-report-generator-input.json" --iteration <attempt>` and proceed only on `INPUT_VALID`.
- The gate re-reads the analyzer output and requires: verdict=PASS and status=PASS; every mandatory claim satisfied with evidence; each pass criterion maps to a real analyzer claim; and the template / test plan / execution record all exist. On `INPUT_INVALID`, skip report generation.

## Output Validation (MANDATORY — after generating the report)
- Emit a structured `results/report-output.json` conforming to `test-report-generator-output-schema.json` alongside `results/report.pptx`.
- Accept only when `python3 "$SCAFFOLD_DIR/validation/validate_test_report_generator.py" --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/report-output.json" --analyzer "$MISSION_DIR/results/results.json" --iteration <attempt>` returns `PASS`.
- Structural: all 10 mandatory sections (Test Case ID, Test Objective, Environment, Configuration, Procedure, Expected Result, Actual Result, PASS/FAIL, Evidence, Conclusion).
- The report may NOT invent a successful result: Report PASS → Analyzer PASS, and report evidence must be a SUBSET of the analyzer evidence (same source + location). `report.pptx` must exist on disk.
