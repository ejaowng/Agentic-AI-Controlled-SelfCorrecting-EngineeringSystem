# Test Report Generator Context (feature-independent)

> The report title and required content live in `feature.md`. Read `feature.md`
> and produce the report from the template `$REPORT_TEMPLATE`.

## Role
- Produce `results/report.pptx` matching the template `$REPORT_TEMPLATE`.
- Use the report title and content defined in `feature.md`.
- Include the key log evidence called out in `feature.md`.

---

## State REPORTING execution

The engine only routes you here after a PASS.

Read:
- `$REPO_ROOT/constraints/test-report-generator-constraints.md` — follow your section.
- `feature.md` — the report title and required content.
- The template `$REPORT_TEMPLATE` — produce a matching report.

Artifacts to produce before leaving: `results/report.pptx`.
Envelope `status`: `PASS`.

Validation gates — follow the shared Validation Gate Protocol in `workflow-prompt.md §1a`, with:
- generate: `generate_test_report_generator_input.py --mission-dir "$MISSION_DIR" --iteration <attempt> --analyzer results/results.json --plan results/test-plan.json --execution results/test-execution-plan.json`
- INPUT gate: `validate_test_report_generator.py --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/test-report-generator-input.json" --iteration <attempt>`
- OUTPUT gate: `validate_test_report_generator.py --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/report-output.json" --analyzer "$MISSION_DIR/results/results.json" --iteration <attempt>`

State-specific gate notes (prevents the report from inventing a result the analyzer did not support):
- INPUT gate re-confirms (from the analyzer file on disk) that the analyzer verdict and status are PASS, every mandatory claim is satisfied AND evidenced, each pass criterion maps to a real analyzer claim, and the template / test plan / execution record all exist. On `INPUT_INVALID`, skip report generation.
- OUTPUT gate structural: all 10 mandatory sections (Test Case ID, Test Objective, Environment, Configuration, Procedure, Expected Result, Actual Result, PASS/FAIL, Evidence, Conclusion). Semantic cross-check: Report PASS → Analyzer PASS, and every report evidence record is a SUBSET of the analyzer's evidence (same source + location) — the report cannot fabricate evidence or a verdict. `report.pptx` must exist on disk.
