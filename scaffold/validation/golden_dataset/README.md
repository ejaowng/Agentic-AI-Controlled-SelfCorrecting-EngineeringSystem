# Golden Dataset (offline evaluation reference)

Structured, human-labelled historical cases used **offline** to evaluate and calibrate the Semantic
Evaluator and the workflow. This is an **evaluation system, not a runtime source of truth**.

## Hard rule — offline only

The golden dataset is **never an online ground-truth oracle**. During a live mission, current
evidence and live node state always take precedence (the workflow's source-precedence rule). Golden
cases may *inform* offline evaluation and calibration; they must never override current evidence, flip
a live verdict, or pre-authorize a fix. Historical similarity is **not** evidence of correctness.

## Structure (not raw logs)

Each case is a structured record (see `dataset_schema.json`): objective, evidence facts,
expected/actual behaviour, the **human ground-truth verdict + reasoning**, difficulty, and
`known_traps`. Deliberately difficult / adversarial cases are more valuable than easy ones:

- apparent PASS but actually FAIL (e.g. config-only, no runtime evidence)
- incomplete / contradictory evidence
- misleading log messages / false causal correlation
- events outside the test time window
- configuration-vs-runtime mismatch
- PASS based on only one of several mandatory criteria

## Splits (keep disjoint)

`core` (representative) · `adversarial` (traps) · `regression` (prior known cases). Do **not** tune
prompts against the same cases used to report performance. Grow toward ~50 cases
(30 core / 10 adversarial / 10 regression) before treating verdict/calibration metrics as statistically
meaningful; 7 seed cases here are an engineering starting point, not a statistical sample.

## Files

| File | Purpose |
|------|---------|
| `dataset_schema.json` | Strict contract for a golden case. |
| `golden_runs.json` | The labelled cases. |
| `dataset_version.json` | Version pin (referenced by `evaluator_version.golden_dataset_version`). |

## Usage

Offline evaluation is run by `validation/run_golden_evaluation.py`, which replays the evaluator over
the dataset and compares predictions against the human labels, writing
`results/golden-evaluation-report.json`. This is separate from `validate_semantic_evaluator.py`, which
runs during a live mission.
