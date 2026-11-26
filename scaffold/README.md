# Shared Scaffolding (feature-independent)

This directory holds the **feature-independent scaffolding** shared by all
missions. Previously each mission carried its own copy of these files; they now
live here once and are driven against a mission via a runtime path indirection.

## What's here

| Path | Role |
|------|------|
| `workflow/fsm.py` | The deterministic FSM control plane. Location-independent: it resolves the mission at runtime (see below). |
| `workflow/run.sh` | Driver for the loop. Exports `MISSION_DIR`, `SCAFFOLD_DIR`, `REPO_ROOT` and calls the shared engine. |
| `workflow/*.json`, `workflow/README.md` | Engine schemas + docs. |
| `workflow-prompt.md` | The generic control-plane-driven orchestrator prompt. References everything via the anchors below. |
| `context/*.md` | Per-agent generic role instructions (they defer to the mission's `feature.md`). |
| `constraints.md` | Generic mission policy (output organization). |
| `validation/` | The validation **framework**: `validate_*.py`, `*-schema.json`, `*.example.json`, helper checks, `README.md`, `requirements.txt`. Contains **no** per-run data. |

## What stays in each mission (feature-dependent / per-run)

- `mission.env`, `feature.md`, the feature doc, node log samples.
- `results/` — produced artifacts.
- `state/` — FSM state + checkpoints (written only by the engine).
- `validation/<agent>-result.json` envelopes and recorded per-run inputs/outputs
  (`*-input.json`, live `*-output.json`, `contract_seq*.json`,
  `command-contract.json`, `deviation-proposal.json`,
  `golden_dataset/golden_runs.json`, `golden_dataset/dataset_version.json`).

## Path anchors

Three anchors disambiguate every path:

- `MISSION_DIR` — the active mission (per-run + feature-specific files).
- `SCAFFOLD_DIR` — this directory (shared engine, prompt, context, constraints,
  validation framework).
- `REPO_ROOT` — `test-automation-team/` (repo-shared `constraints/`, `knowledge/`,
  `networkNodes/`).

`run.sh` sets and exports all three.

## Running a mission against the shared engine

From the mission directory (CWD detection), or with `MISSION_DIR` set:

```bash
cd "missions/<Mission Name>"
bash "../../scaffold/workflow/run.sh" init 3     # bootstrap
bash "../../scaffold/workflow/run.sh" status     # see current state
# ... reason as the stated agent, write results/* and the envelope ...
bash "../../scaffold/workflow/run.sh" step       # verify + advance (repeat)
bash "../../scaffold/workflow/run.sh" gate       # final verdict
```

Or call the engine directly:

```bash
python3 "scaffold/workflow/fsm.py" --mission-dir "<mission>" current
```

### Mission resolution order (engine)

1. `--mission-dir` CLI argument
2. `MISSION_DIR` environment variable
3. parent of the engine's own directory (legacy in-mission layout — unchanged)

The legacy per-mission layout still works: a mission that keeps its own
`workflow/fsm.py` and is invoked without `--mission-dir`/`MISSION_DIR` resolves
exactly as before.
