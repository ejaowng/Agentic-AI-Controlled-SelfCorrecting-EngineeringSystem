# Test Planner Constraints

## Test Design Rules
- Every MO the test depends on must have a **check-and-create** step
- Include rollback steps for any configuration changes
- Design steps to be individually executable (runbook style)
- Include pre-test validation of node state before making changes

## Input Validation (MANDATORY — before drafting the plan)
- The input manifest is a generated artifact, not a hand-maintained file. Regenerate it from `feature.md` + `mission.env` first:
  `python3 "$SCAFFOLD_DIR/validation/generate_test_planner_input.py" --mission-dir "$MISSION_DIR"`.
- Do not begin planning until the INPUT gate passes:
  `python3 "$SCAFFOLD_DIR/validation/validate_test_planner.py" --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/test-planner-input.json"` returns `INPUT_VALID`.
- Required files must exist, be readable, and be non-empty: feature doc, planner constraints, planner context, MOBasic, and the required node reference snapshots.
- The feature must be actually defined (objective, expected behavior, method, pass/fail criteria) — do not infer a missing definition.
- Snapshots (`networkNodes/*.txt`) are **reference_only**. Never treat a snapshot value as live truth.
- The full dependency chain (feature → functionality → network objects → MOs → UE config → traffic → evidence) must be establishable from allowed sources. If any link cannot be established, return `status = STOP` with `INPUT_INVALID: "<reason>"` — do NOT invent the dependency.

## Output Validation (MANDATORY — after drafting the plan)
- Emit a structured `results/test-plan.json` conforming to `validation/test-planner-output-schema.json` in addition to `results/test-plan.md`.
- `status` must be exactly one of `PASS` | `CONTINUE` | `STOP`. No unexpected fields; correct types; arrays must be arrays.
- Every test step must have an expected result and evidence.
- Every MO dependency must reference an existing check-and-create step (`check_and_create_step_id`).
- Every `reference_only` configuration value must be confirmed by a `live_check` step.
- Every pass/fail criterion must name an `evidence_source`.
- The plan is only accepted when `python3 "$SCAFFOLD_DIR/validation/validate_test_planner.py" --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/test-plan.json"` returns `PASS`. On `REJECT`, regenerate with the violations appended; after `${N}` failed attempts, fall back to `status = STOP`.
