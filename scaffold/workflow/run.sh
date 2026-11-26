#!/usr/bin/env bash
#
# run.sh — driver for the deterministic workflow control plane.
#
# This script operates the deterministic parts of the loop (ask the engine for
# the current state, verify the typed envelope exists, advance, checkpoint, run
# the final gate). It does NOT do the LLM reasoning — that is the agent's job.
#
# Separation of concerns (per the reliability design):
#   * fsm.py            = control plane (decides WHAT HAPPENS NEXT)
#   * the agent/LLM     = reasoning plane (does the work WITHIN a state)
#   * run.sh (this)     = the driver that connects them and enforces the handoff
#
# Because an LLM cannot be invoked from a plain shell loop here, run.sh works in
# two modes:
#
#   step   (default)  Print the current state + exactly what the agent must do,
#                     then — if the agent has already written the state's
#                     AgentResult envelope — advance one state and stop.
#                     Call it once per state. Safe and inspectable.
#
#   status            Print where the workflow is (no changes).
#
#   gate              Run the end-of-run reliability gate and print the verdict.
#
#   init              (Re)initialize a clean run. Usage: run.sh init [N]
#
#   resume            Print the resume point after an interruption.
#
# Typical use from inside the orchestrator agent:
#   1. ./workflow/run.sh status                 # see the current state
#   2. <do the reasoning for that state; write results/* and the envelope>
#   3. ./workflow/run.sh step                   # verify envelope + advance
#   4. repeat 2-3 until it reports DONE
#   5. ./workflow/run.sh gate                   # final verdict
#
# The orchestrator can run steps 1-4 back-to-back on its own: each time it calls
# `step`, the engine tells it the next state to work on.

set -euo pipefail

# --- locate the engine and the mission --------------------------------------
# This script is feature-independent SCAFFOLDING. It may live either inside a
# mission (<mission>/workflow/run.sh, legacy layout) or in a shared location
# (e.g. test-automation-team/scaffold/workflow/run.sh). The MISSION directory
# — where state/, results/ and the AgentResult envelopes live — is resolved
# independently of where this script lives:
#
#   1. MISSION_DIR environment variable, if set
#   2. the current working directory, if it looks like a mission (has mission.env)
#   3. the parent of this script's directory (legacy in-mission layout)
#
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -n "${MISSION_DIR:-}" ]]; then
  MISSION_DIR="$(cd "$MISSION_DIR" && pwd)"
elif [[ -f "$PWD/mission.env" ]]; then
  MISSION_DIR="$PWD"
else
  MISSION_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
fi
export MISSION_DIR
cd "$MISSION_DIR"

# Multi-node safety: legacy shell consumers (start_log/stop_log, run_mos*,
# cmd_cycle) read NODE_* from the environment. For a multi-node mission.env the
# raw file holds repeated NODE_* blocks; sourcing it directly would collapse them
# to a first/last assignment. Instead, the engine's PLANNING->CODING preflight
# resolves the ONE target node and writes results/resolved_node.env (single-valued).
# Source ONLY that derived file here (after any mission.env load) so every shell
# consumer uses exactly the resolved node — never a first/last raw assignment.
# Absent before the preflight runs (early states); that is fine.
if [[ -f "$MISSION_DIR/results/resolved_node.env" ]]; then
  # shellcheck disable=SC1091
  . "$MISSION_DIR/results/resolved_node.env" 2>/dev/null || true
  export NODE_IP NODE_TYPE NODE_GNB_ID NODE_DU_FUNCTION
fi

# Scaffolding anchors for the orchestrator/prompt.
#   SCAFFOLD_DIR = the shared scaffolding root (parent of this workflow/ dir)
#   REPO_ROOT    = repo top level (test-automation-team/), parent of SCAFFOLD_DIR
SCAFFOLD_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$SCAFFOLD_DIR/.." && pwd)"
export SCAFFOLD_DIR REPO_ROOT

# The golden dataset is CROSS-MISSION: one shared, human-curated set used for
# offline evaluation/calibration, NOT per-mission run data. It lives under the
# repo-shared knowledge/ tree so every mission reads/grows the same dataset.
GOLDEN_DATASET_DIR="$REPO_ROOT/knowledge/golden_dataset"
export GOLDEN_DATASET_DIR

# Call the shared engine by absolute path, always passing the mission dir.
# Defined as a function (not a string) so paths containing spaces — e.g.
# "missions/NR Preemptive Mobility Management - 3 - Test1" — are not word-split.
FSM() { python3 "$SCRIPT_DIR/fsm.py" --mission-dir "$MISSION_DIR" "$@"; }
PY="python3"

MAX_ITER_DEFAULT=3
# Feature-independent: read WORKFLOW_ID from mission.env (fall back to a default).
WORKFLOW_ID_DEFAULT="workflow"
if [[ -f "$MISSION_DIR/mission.env" ]]; then
  # shellcheck disable=SC1091
  . "$MISSION_DIR/mission.env" 2>/dev/null || true
  [[ -n "${WORKFLOW_ID:-}" ]] && WORKFLOW_ID_DEFAULT="$WORKFLOW_ID"
fi

# --- helpers -----------------------------------------------------------------
jqget() {
  # read a top-level key from `fsm.py current` JSON without requiring jq
  local key="$1"
  FSM current 2>/dev/null | $PY -c "import sys,json;
d=json.load(sys.stdin)
print(d.get('$key',''))" 2>/dev/null || true
}

is_terminated() {
  FSM current 2>/dev/null | $PY -c "import sys,json;
d=json.load(sys.stdin)
print('yes' if d.get('terminated') else 'no')" 2>/dev/null || echo "no"
}

print_state_banner() {
  local state agent it maxit envelope
  state="$(jqget current_state)"
  agent="$(jqget agent)"
  it="$(jqget iteration)"
  maxit="$(jqget max_iterations)"
  envelope="$(jqget result_envelope_path)"
  echo "═══════════════════════════════════════════════════════"
  if [[ "$(is_terminated)" == "yes" ]]; then
    echo "WORKFLOW TERMINATED"
    FSM current
    echo "═══════════════════════════════════════════════════════"
    return 1
  fi
  echo "STATE: $state   AGENT: $agent   Iteration: $it/$maxit"
  echo "═══════════════════════════════════════════════════════"
  echo "What the agent must do in this state:"
  FSM current | $PY -c "import sys,json
d=json.load(sys.stdin)
print('  - '+d.get('instruction',''))
reqs=d.get('required_artifacts_to_leave',[])
print('  - Required artifacts to leave this state:')
if not reqs:
    print('      (none)')
else:
    for r in reqs:
        print('      * '+r)"
  echo "  - Write the typed AgentResult envelope to: $envelope"
  return 0
}

cmd_status() {
  print_state_banner || true
}

cmd_init() {
  local n="${1:-$MAX_ITER_DEFAULT}"
  FSM init --max-iterations "$n" --workflow-id "$WORKFLOW_ID_DEFAULT"

  # --- §1.2 Episodic-memory bootstrap (deterministic, runs once, PASSIVE) -----
  # Make the mandatory memory health + --sync-metrics probe part of the
  # orchestrated init sequence so memory.available is ALWAYS refreshed from the
  # live GLOBAL store before any agent reads it — never left at the stale `false`
  # default copied from metrics.example.json. Read-only toward the store; it only
  # writes results/memory/health.json and seeds results/metrics.json.memory.
  # Non-fatal by design (the probe always exits 0; a genuine outage records
  # available=false and graceful degradation proceeds).
  local _mem="$REPO_ROOT/knowledge/episodic-memory"
  local _metrics="$MISSION_DIR/results/metrics.json"
  local _mem_health="$MISSION_DIR/results/memory/health.json"
  mkdir -p "$MISSION_DIR/results/memory"
  # Ensure results/metrics.json exists so --sync-metrics can seed memory.* into
  # it (the §1.3 seed; the agent may still overwrite other blocks later). Only
  # created if absent — never resets an existing metrics file.
  if [[ ! -f "$_metrics" ]]; then
    cp "$SCAFFOLD_DIR/validation/metrics.example.json" "$_metrics" 2>/dev/null || true
  fi
  # Live global-store health probe + deterministic metrics sync (existing tool).
  $PY "$SCAFFOLD_DIR/validation/memory_bank.py" health --store "$_mem" \
    --out "$_mem_health" --sync-metrics "$_metrics" >/dev/null 2>&1 || true
  if [[ -f "$_mem_health" ]]; then
    echo "Episodic-memory bootstrap: $($PY -c "import json;h=json.load(open('$_mem_health'));print('available='+str(h.get('available'))+' episodes='+str(h.get('episode_count'))+' backend='+str(h.get('backend')))" 2>/dev/null || echo 'health.json written')"
  fi
  # ---------------------------------------------------------------------------

  # --- F2: stamp the LIVE workflow identity into results/metrics.json ---------
  # metrics.json is seeded above by copying metrics.example.json, whose workflow
  # block carries a PLACEHOLDER workflow_id / started_at. The memory --sync-metrics
  # step only refreshes metrics.memory.*, so without this the example identity can
  # survive into a finished run. The FSM owns the authoritative identity (persisted
  # in workflow-state.json by `fsm init` above); re-run its deterministic,
  # idempotent stamp now that metrics.json exists. Only workflow_id/started_at are
  # touched (memory + all other blocks preserved). Non-fatal.
  FSM stamp-metrics >/dev/null 2>&1 || true
  # ---------------------------------------------------------------------------

  echo
  echo "Initialized. Next: do the FEATURE_AUTHORING work (author feature.md), write the envelope, then run:"
  echo "  ./workflow/run.sh step"
}

cmd_resume() {
  FSM resume
}

cmd_gate() {
  echo "═══════════════════════════════════════════════════════"
  echo "RELIABILITY GATE (gate, not average)"
  echo "═══════════════════════════════════════════════════════"
  # gate exits non-zero when NOT_PASS; don't let set -e abort the summary
  set +e
  FSM gate
  local rc=$?
  set -e
  echo
  echo "Final engine verdict:"
  $PY -c "import json;s=json.load(open('state/workflow-state.json'));print('  verdict =', s.get('verdict'), '| terminated =', s.get('terminated'))"
  return $rc
}

cmd_step() {
  # 1) show the current state and what to do
  if ! print_state_banner; then
    # already terminated
    return 0
  fi

  local state envelope
  state="$(jqget current_state)"
  envelope="$(jqget result_envelope_path)"

  # 2) check whether the agent has produced the typed envelope for THIS state
  if [[ ! -f "$envelope" ]]; then
    echo
    echo ">>> HANDOFF TO AGENT <<<"
    echo "No AgentResult envelope found at: $envelope"
    echo "The agent must now reason as the '$(jqget agent)' agent for state $state,"
    echo "produce the required artifacts, and WRITE that envelope."
    echo "Then run './workflow/run.sh step' again to advance."
    return 10   # distinct code: work pending for the agent
  fi

  # 3) envelope exists -> let the engine validate it and decide the next state
  echo
  echo "Envelope found. Advancing via the control plane ..."
  set +e
  FSM advance --from "$state" --result "$envelope"
  local rc=$?
  set -e
  if [[ $rc -ne 0 ]]; then
    echo
    echo ">>> ENGINE REJECTED THE TRANSITION (exit $rc) <<<"
    echo "Fix the envelope / artifacts for state $state and run 'step' again."
    return $rc
  fi

  # 4) consume the envelope so a stale file can't be reused for the next state
  mv -f "$envelope" "${envelope%.json}.$(date +%s).done.json"

  echo
  if [[ "$(is_terminated)" == "yes" ]]; then
    echo "Workflow reached a terminal state. Run './workflow/run.sh gate' for the verdict."
  else
    echo "Advanced. Next state is below — do its work, write the envelope, run 'step' again:"
    echo
    print_state_banner || true
  fi
}

cmd_clean() {
  echo "═══════════════════════════════════════════════════════"
  echo "CLEAN — resetting GENERATED per-run artifacts in:"
  echo "  $MISSION_DIR"
  echo "═══════════════════════════════════════════════════════"

  # 1) FSM state + checkpoints
  if [[ -d "$MISSION_DIR/state" ]]; then
    rm -rf "$MISSION_DIR/state"
    echo "  removed: state/"
  fi

  # 2) produced results
  if [[ -d "$MISSION_DIR/results" ]]; then
    find "$MISSION_DIR/results" -mindepth 1 -delete
    echo "  cleared: results/*"
  fi

  # 3) generated validation artifacts (NOT schemas/examples — those are in the
  #    shared scaffold, not here). Remove the per-run JSON this mission produced.
  if [[ -d "$MISSION_DIR/validation" ]]; then
    local v="$MISSION_DIR/validation"
    rm -f "$v"/*-result.json \
          "$v"/*-input.json \
          "$v"/*-output.json \
          "$v"/contract_seq*.json \
          "$v"/command-contract.json \
          "$v"/deviation-proposal.json \
          "$v"/feature-extraction.json \
          "$v"/feature-requirements.json \
          "$v"/feature-author-defects.json \
          "$v"/feature-semantic-evaluation.json \
          "$v"/feature-coherence-evaluation.json \
          "$v"/*.done.json 2>/dev/null || true
    echo "  cleared: validation/ generated *.json"
  fi

  # 4) the GENERATED single source of truth. feature.md is authored by the
  #    FEATURE_AUTHORING stage FROM the mission inputs (feature doc + TestGoal.md),
  #    so it is a per-run OUTPUT, not an input. A truly fresh run must start
  #    WITHOUT it so the author re-creates and re-fills every section. The real
  #    inputs (mission.env, TestGoal.md, the feature doc, the log masks) are kept.
  if [[ -f "$MISSION_DIR/feature.md" ]]; then
    rm -f "$MISSION_DIR/feature.md"
    echo "  removed: feature.md (regenerated by FEATURE_AUTHORING)"
  fi

  echo
  echo "Not touched (cross-mission, shared):"
  echo "  * $GOLDEN_DATASET_DIR  (golden dataset — managed via 'run.sh golden')"
  echo "Preserved mission inputs:"
  for f in mission.env TestGoal.md; do
    [[ -e "$MISSION_DIR/$f" ]] && echo "  * $f"
  done
  ls "$MISSION_DIR"/*.pptx "$MISSION_DIR"/*_Log.txt 2>/dev/null \
    | sed "s#^$MISSION_DIR/#  * #" || true
  echo
  echo "Fresh run ready (feature.md will be authored by FEATURE_AUTHORING)."
  echo "Bootstrap with:  ./workflow/run.sh init ${MAX_ITER_DEFAULT}"
}

cmd_golden() {
  # Cross-mission golden dataset management (show / add / eval). Operates on the
  # shared $GOLDEN_DATASET_DIR, never on per-mission data.
  python3 "$SCRIPT_DIR/../validation/golden_dataset_manager.py" "$@"
}

cmd_benchmark() {
  # Feature Author negative benchmark — measures the discriminating power of the
  # feature.md release gate (false-approval rate on deliberately corrupted docs).
  # Run this BEFORE deploying any change to the feature-author prompt, schema, or
  # validator. It is a cross-mission regression check (creates throwaway sibling
  # mission dirs under missions/ and cleans them up), not per-run state.
  echo "═══════════════════════════════════════════════════════"
  echo "FEATURE AUTHOR NEGATIVE BENCHMARK (gate regression check)"
  echo "═══════════════════════════════════════════════════════"
  python3 "$SCRIPT_DIR/../validation/run_feature_author_benchmark.py" "$@"
}

usage() {
  cat <<EOF
Usage: ./workflow/run.sh <command>

Commands:
  status            Show the current workflow state (no changes).
  step              Verify the current state's envelope exists, then advance one
                    state. If the envelope is missing, hand off to the agent.
  init [N]          (Re)initialize a clean run with N max iterations (default $MAX_ITER_DEFAULT).
  resume            Print the resume point after an interruption.
  gate              Run the end-of-run reliability gate and print the verdict.
  clean             Remove GENERATED per-run artifacts (state/, results/*,
                    generated validation/*.json) so the mission is ready for a
                    fresh run. Feature inputs are never touched. The shared
                    cross-mission golden dataset is never touched.
  golden <sub>      Manage the SHARED cross-mission golden dataset
                    (\$GOLDEN_DATASET_DIR). Subcommands:
                      golden show                 summary (version + counts)
                      golden add  --test-case-id ... --feature ... --objective ...
                                  --subset core|adversarial|regression
                                  --expected ... --actual ...
                                  --verdict PASS|FAIL|INCONCLUSIVE
                                  --difficulty EASY|MEDIUM|HARD
                                  [--evidence 'source|location|fact' ...]
                                  [--root-cause ...] [--reasoning ...]
                                  [--trap ...] [--bump-version vX.Y]
                      golden eval [--out PATH]    offline evaluation over the set
  benchmark [args]  Run the Feature Author BENCHMARK: drive the real feature.md
                    gate against an embedded synthetic suite (one case per gate
                    rule) PLUS any on-disk fixtures (real decks) and report the
                    false-approval rate, split into tuning vs held-out. Run
                    before deploying feature-author prompt/schema/validator
                    changes. Passes args through, e.g.:
                      benchmark --out results/feature-author-benchmark.json
                      benchmark --max-false-approval-rate 0.0
                      benchmark --subset held-out
                    Add real cases under
                    scaffold/validation/feature_author_benchmark_fixtures/
                    (see that README).
EOF
}

# --- dispatch ----------------------------------------------------------------
cmd="${1:-status}"
case "$cmd" in
  status) cmd_status ;;
  step)   shift || true; cmd_step "$@" ;;
  init)   shift || true; cmd_init "$@" ;;
  resume) cmd_resume ;;
  gate)   cmd_gate ;;
  clean)  shift || true; cmd_clean "$@" ;;
  golden) shift || true; cmd_golden "$@" ;;
  benchmark) shift || true; cmd_benchmark "$@" ;;
  -h|--help|help) usage ;;
  *) echo "Unknown command: $cmd"; echo; usage; exit 2 ;;
esac
