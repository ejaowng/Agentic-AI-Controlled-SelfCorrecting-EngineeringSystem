#!/usr/bin/env python3
"""
Deterministic Workflow Control Plane (Finite-State Machine) for the
NPI test-automation workflow.

Design principle (per reliability spec):
    "The LLM decides WITHIN a boundary; deterministic orchestration decides
     WHAT HAPPENS NEXT."

This module owns, deterministically and WITHOUT any LLM involvement:
  * the set of workflow states and the allowed transitions between them
  * iteration limits (bounded execution)
  * required artifacts / required inputs for each state
  * schema validation of each agent's TYPED output envelope (AgentResult)
  * the reliability gate that decides overall PASS (gate, not average)
  * persisted workflow-state.json (explicit machine-readable state)
  * checkpointing + resume (recover from LLM/session failure)

The LLM (orchestrator) NEVER chooses the next state. It:
  1. reads `next_state` from this engine (`fsm.py current`)
  2. performs the reasoning for exactly that one state
  3. writes a typed AgentResult envelope to validation/<agent>-result.json
  4. calls `fsm.py advance --from <STATE> --result <file>`
This engine then validates the envelope, applies the transition rules, and
persists the new state. An illegal transition proposed by the LLM is REJECTED.

Scope: this control plane enforces the states present in the active
workflow-prompt.md:
    FEATURE_AUTHORING -> PLANNING -> CODING -> ANALYZING -> VERIFYING -> SEMANTIC_EVALUATION
                                                       -> (REPORTING | RCA | CODING)
    RCA(CONTINUE) -> FIX_VALIDATION -> (CODING | TICKET)
    RCA(CONTINUE, root cause = FEATURE_MD) -> FEATURE_AUTHORING   (bounded SSoT re-run)
    ... -> TICKET -> DONE
FEATURE_AUTHORING is the FIRST state: the Feature Author (LLM) reads the feature
document and writes feature.md (the single source of truth) + a grounding
manifest; the deterministic Feature Author gate (validate_feature_author.py) then
checks structure, grounding against the real document, and a round-trip through
the planner INPUT gate. Only a gate PASS advances to PLANNING; an ungroundable
feature doc routes to STOP rather than planning against an inaccurate SSoT.
VERIFYING is the engineering-confidence gate for the Analyzer: the Analyzer
(LLM / exploratory) discovers and interprets evidence and forms a conclusion;
the Verifier (deterministic / hardcoded, validate_test_verifier.py) then
independently checks whether that conclusion is sufficiently supported by the
cited evidence and the test contract, emitting a RELIABILITY verdict
(RELIABLE | UNRELIABLE | INCONCLUSIVE) WITHOUT generating a new test
conclusion. Routing out of VERIFYING is owned here:
    analyzer PASS + RELIABLE   -> SEMANTIC_EVALUATION (the independent semantic challenge)
    anything else              -> RCA  (FAIL+RELIABLE, any UNRELIABLE, INCONCLUSIVE)

SEMANTIC_EVALUATION (V5.0) is a SECOND, independent engineering-confidence gate
that runs ONLY after the Verifier found a PASS RELIABLE. It adds an orthogonal
dimension: "even if the Analyzer output is structurally valid and passed the
deterministic reliability check, does its REASONING actually connect the observed
evidence to the conclusion?". The Semantic Evaluator (LLM, semantic_evaluator.py)
scores reasoning quality against a versioned rubric; the deterministic Semantic
Evaluation Validator (validate_semantic_evaluator.py) enforces its hard invariants;
and the deterministic Confidence/Evidence/Semantic Gate
(confidence_evidence_semantic_gate.py) combines analyzer verdict + verifier
reliability + evidence completeness + confidence + semantic result into ONE route,
written to results/gate-decision.json. The Semantic Evaluator may REDUCE trust in a
PASS but NEVER creates a PASS or flips a FAIL. Routing out of SEMANTIC_EVALUATION is
owned here and driven by RE-READING results/gate-decision.json (never an LLM claim),
exactly like VERIFYING/FIX_VALIDATION:
    route=ACCEPT_PASS                      -> REPORTING  (semantic positive: route
                                              follows analyzer PASS + verifier RELIABLE)
    route=RETRY_SEMANTIC                   -> SEMANTIC_EVALUATION (re-validate ONLY;
                                              bounded by M = TOTAL semantic attempts
                                              (initial + retries); does NOT consume an
                                              engineering iteration N and does NOT re-run
                                              CODING). Only this route loops.
    route=RCA / CONTINUE / SEMANTIC_REVIEW -> RCA  (a genuine semantic REJECT routes here
                                              DIRECTLY; also INCONCLUSIVE, an UNRELIABLE
                                              CONTINUE — re-running the evaluator on an
                                              unreliable analysis cannot help — or an
                                              UNAVAILABLE/review once the M budget is spent)
Semantic evaluation is a VALIDATION layer: an UNAVAILABLE/not-yet-positive result
re-validates in place (RETRY_SEMANTIC, bounded by M total attempts, never N), and a
genuine reject / unreliable / inconclusive result falls through to RCA without looping.
An evaluator failure is a well-formed status=UNAVAILABLE and is NEVER auto-trusted. The
Semantic Evaluator intentionally does NOT replace the Verifier; it is an additional,
independent layer.

FIX_VALIDATION is the engineering-confidence gate for the RCA Analyzer. The RCA
Analyzer may PROPOSE a corrective fix (status=CONTINUE with fix_suggestions),
but it does NOT have authority to APPLY it. Between RCA(CONTINUE) and the next
CODING iteration the deterministic Fix Validator (validate: fix_validator.py)
decides whether the proposed change is SAFE to enter the retry loop, using four
deterministic checks WITHOUT any LLM reasoning:
    1. Change-Delta bounding (distinct (MO,parameter) changes vs the IMMUTABLE
       original plan <= MAX_ALLOWED_PARAM_CHANGES)
    2. Oscillation detection (A->B->A toggles vs the previous iteration plan
       <= OSCILLATION_THRESHOLD)
    3. Static MO rule validation (deterministic MO rules, not invented)
    4. Fix-to-RCA consistency (every change is attributable to the RCA fix)
Routing out of FIX_VALIDATION is owned here and is driven by re-reading the
deterministic verdict on disk (results/fix-validator-output.json), exactly as
VERIFYING is driven by the verifier output:
    APPROVED  -> CODING  (the Coder MAY apply the fix; iteration+1)
    REJECTED  -> TICKET  (HARD STOP; the rejection report becomes a ticket input)
An APPROVED result means ONLY that the change satisfies the deterministic safety
boundaries; it does NOT prove the fix is correct. Whether the fix actually
resolves the failure is determined afterward by the Coder execution and the
Analyzer. It intentionally does NOT wire in validators that are not part of this
workflow (coder security/integrity gate, RAG memory). The V5.0 SEMANTIC_EVALUATION
gate IS wired in (between VERIFYING and REPORTING) and is driven, like this gate,
by re-reading its deterministic decision artifact on disk.

Usage:
    python3 fsm.py init    --max-iterations N [--workflow-id ID]
    python3 fsm.py current
    python3 fsm.py advance --from STATE --result validation/<agent>-result.json
    python3 fsm.py gate                       # evaluate reliability gate
    python3 fsm.py resume                      # print the resume instruction
"""

import argparse
import datetime
import hashlib
import json
import os
import sys

# Stage-2 WP-A: the shared, engine-owned append-only history ledger lives in the
# scaffold validation/ dir beside the recorders. Import it so the engine can
# verify the CODING command-history audit trail against the independent ledger at
# the CODING-exit boundary. Feature-independent; defensive import (the integrity
# check degrades to "skipped" only if the module is genuinely unavailable).
_VALIDATION_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "validation")
if _VALIDATION_DIR not in sys.path:
    sys.path.insert(0, _VALIDATION_DIR)
try:
    import history_ledger as _history_ledger  # noqa: E402
except Exception:  # noqa: BLE001 - never crash the engine on an import problem
    _history_ledger = None

# Shared multi-node mission.env resolver (ordered-block parser + fail-closed
# target selection). Imported here so the engine resolves the target node once
# and every downstream consumer uses the SAME selected record (never a first/last
# raw env assignment). Feature-independent.
try:
    import node_inventory as _node_inventory  # noqa: E402
except Exception:  # noqa: BLE001
    _node_inventory = None

# ----------------------------------------------------------------------------
# Paths
# ----------------------------------------------------------------------------
WORKFLOW_DIR = os.path.dirname(os.path.abspath(__file__))

# The engine is feature-independent SCAFFOLDING and may live in a shared
# location (e.g. test-automation-team/scaffold/workflow/) that is NOT inside
# the mission directory. The MISSION directory — where per-run state, results
# and the AgentResult envelopes are written — is therefore resolved at RUNTIME,
# not from this file's location.
#
# Resolution order (highest priority first):
#   1. --mission-dir CLI argument
#   2. MISSION_DIR environment variable
#   3. the parent of this file's directory  (legacy in-mission layout:
#      <mission>/workflow/fsm.py), kept so existing per-mission copies still work
#
# All of the following are populated by _resolve_paths() before any command runs.
MISSION_DIR = None
STATE_DIR = None
RESULTS_DIR = None
VALIDATION_DIR = None
STATE_FILE = None
CHECKPOINT_DIR = None


def _resolve_paths(mission_dir=None):
    """Resolve all mission-relative paths. Call once before any command."""
    global MISSION_DIR, STATE_DIR, RESULTS_DIR, VALIDATION_DIR
    global STATE_FILE, CHECKPOINT_DIR

    resolved = (
        mission_dir
        or os.environ.get("MISSION_DIR")
        or os.path.dirname(WORKFLOW_DIR)   # legacy: engine lives inside the mission
    )
    MISSION_DIR = os.path.abspath(resolved)
    STATE_DIR = os.path.join(MISSION_DIR, "state")
    RESULTS_DIR = os.path.join(MISSION_DIR, "results")
    VALIDATION_DIR = os.path.join(MISSION_DIR, "validation")
    STATE_FILE = os.path.join(STATE_DIR, "workflow-state.json")
    CHECKPOINT_DIR = os.path.join(STATE_DIR, "checkpoints")

# ----------------------------------------------------------------------------
# Finite-State Machine definition  (the arrows the LLM may NOT generate)
# ----------------------------------------------------------------------------
# Each state maps to the agent that reasons within it and the artifacts that
# MUST exist before the engine will accept a transition OUT of that state.

START_STATE = "FEATURE_AUTHORING"
TERMINAL_STATES = {"DONE"}

# Allowed transitions. The engine will only move to a state listed here.
ALLOWED_TRANSITIONS = {
    "FEATURE_AUTHORING":   ["PLANNING", "STOP"],          # feature.md authored + gated -> PLANNING; ungroundable -> STOP.
    "PLANNING":            ["CODING", "STOP"],
    "CODING":              ["ANALYZING", "STOP"],
    "ANALYZING":           ["VERIFYING"],                 # Analyzer no longer routes; the Verifier gate does.
    "VERIFYING":           ["SEMANTIC_EVALUATION", "RCA", "STOP"],  # PASS+RELIABLE -> semantic challenge; analyzer-FAIL/INCONCLUSIVE -> RCA; a PASS the Verifier found UNRELIABLE/INCONCLUSIVE -> STOP (unaccepted evidence, not a failure to root-cause).
    "SEMANTIC_EVALUATION": ["REPORTING", "SEMANTIC_EVALUATION", "RCA", "STOP"],  # ACCEPT_PASS -> REPORTING; RETRY_SEMANTIC -> self (validation retry, no N); analyzer-FAIL/INCONCLUSIVE reject -> RCA; a PASS the semantic layer could not accept -> STOP (unaccepted evidence).
    "REPORTING":           ["TICKET", "DONE"],
    "RCA":                 ["FEATURE_AUTHORING", "CODING", "FIX_VALIDATION", "TICKET"],  # FEATURE_MD root cause -> bounded SSoT re-run; recoverable evidence gap -> re-execute (CODING); fixable -> Fix Gate; final/Nth -> TICKET
    "FIX_VALIDATION":      ["CODING", "TICKET"],          # APPROVED -> loop back to CODING (iter+1); REJECTED -> TICKET
    "TICKET":              ["DONE"],
    "STOP":                ["TICKET", "DONE"],
}

# Agent that owns the reasoning for each state. FIX_VALIDATION is a DETERMINISTIC
# gate (no LLM reasoning), analogous to VERIFYING: the orchestrator "embodies" it
# only to run fix_validator.py and emit the typed envelope; the engine routes on
# the machine-checkable verdict on disk, not on any LLM claim.
STATE_AGENT = {
    "FEATURE_AUTHORING":   "test-feature-author",
    "PLANNING":            "test-planner",
    "CODING":              "test-coder",
    "ANALYZING":           "test-analyzer",
    "VERIFYING":           "test-verifier",
    "SEMANTIC_EVALUATION": "test-semantic-evaluator",
    "REPORTING":           "test-report-generator",
    "RCA":                 "test-rca-analyzer",
    "FIX_VALIDATION":      "test-fix-validator",
    "TICKET":              "test-ticket-generator",
    # STOP is a terminal routing state with NO reasoning agent. Its STOP -> DONE
    # advance still needs a schema-valid, deterministic agent value: the sentinel
    # "STOP" (added to agent-result-schema.json). This makes the terminal-envelope
    # contract consistent (runtime expected_agent == schema-allowed value) without
    # permitting a null agent. TICKET keeps its real reasoning agent above.
    "STOP":                "STOP",
}

# Artifacts (relative to mission dir) that must exist to LEAVE a state.
# Deterministic required-artifact enforcement.
REQUIRED_ARTIFACTS = {
    # The single source of truth and its grounding manifest must both exist
    # before any planning can start. The deterministic Feature Author gate
    # (validate_feature_author.py) is re-read in cmd_advance to authorize the
    # transition, exactly as VERIFYING re-reads the verifier verdict.
    "FEATURE_AUTHORING": ["feature.md", "validation/feature-extraction.json"],
    # immutable baseline must be snapshotted; the command sub-loop's security
    # scope (allowed_mos.json) and progress contract (milestone_state.json) are
    # also produced here so the deterministic per-command gates in CODING have a
    # fixed boundary to enforce against (they are NEVER authored at run time).
    "PLANNING":       ["results/test-plan.md", "original_test_plan.json",
                       "results/active_plan.json",
                       "results/allowed_mos.json", "results/milestone_state.json"],
    "CODING":         ["results/command_history_attempt_{iteration}.jsonl",   # per-command sub-loop audit trail
                       "results/test-plan.json"],                              # authoritative plan must be present at CODING exit (coverage anchor)
    "ANALYZING":      ["results/results.json"],
    "VERIFYING":      ["results/test-verifier-output.json"],  # deterministic reliability verdict
    # V5.0 semantic gate: the LLM evaluator output AND the deterministic combined route decision.
    "SEMANTIC_EVALUATION": ["results/semantic-evaluation.json", "results/gate-decision.json"],
    "REPORTING":      ["results/report.pptx"],
    "RCA":            [],   # RCA writes a report only on the terminal path (checked below)
    "FIX_VALIDATION": ["results/fix-validator-output.json"],  # deterministic Fix Gate verdict
    "TICKET":         [],
}

# The typed status vocabulary each agent may emit in its AgentResult envelope.
# The engine maps (state, status) -> next state deterministically.
# This is the ONLY place pass/fail routing is decided.
VALID_STATUSES = {"PASS", "CONTINUE", "STOP", "COMPLETE"}


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def _now():
    return datetime.datetime.now().astimezone().isoformat()


# Placeholder workflow identity shipped in validation/metrics.example.json. When
# run.sh seeds results/metrics.json from that example, the workflow.workflow_id /
# workflow.started_at fields arrive carrying this example value and are NOT
# touched by the memory --sync-metrics step (which only writes metrics.memory.*).
# We treat this exact string as "still the template" so a stale example identity
# is corrected on init. (F2: confirmed stale-identity defect.)
_METRICS_TEMPLATE_WORKFLOW_ID = "nr-preemptive-mobility-management-3-test1"


def _stamp_metrics_identity(workflow_id, started_at):
    """Deterministically stamp the LIVE workflow identity into results/metrics.json.

    F2 — workflow identity initialization. run.sh seeds metrics.json by copying
    validation/metrics.example.json; nothing then overwrites the workflow block's
    identity fields, so a finished run can carry the example workflow_id /
    started_at (confirmed: an IPCA_Test1 run whose metrics.json still said
    workflow_id="nr-preemptive-mobility-management-3-test1", started_at=2026-09-25).

    This is a feature-independent, surgical correction:
      * Only metrics["workflow"]["workflow_id"] and ["started_at"] are touched.
        Every other field — especially metrics["memory"] seeded by the §1.2
        bootstrap probe, and the analyzer/command_loop/semantic blocks — is left
        exactly as found.
      * workflow_id is set to the AUTHORITATIVE mission identity (the same id the
        FSM state uses). It is always corrected, since the mission id is known.
      * started_at is the ACTUAL mission-initialization timestamp. It is only set
        when it is missing/null or still the example template value, so a genuine
        earlier start time is PRESERVED across a resume/reinit of an existing
        mission (requirement: preserve these values on resume/reinitialization).

    No-op (best-effort) when metrics.json does not yet exist or is unreadable:
    run.sh seeds it right after `fsm init`, and the first agent step re-runs this
    is unnecessary — the stamp is idempotent and safe to skip if the file is not
    present at init time. Never raises.
    """
    path = _artifact_path("results/metrics.json")
    try:
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            return False
        with open(path) as f:
            metrics = json.load(f)
    except (OSError, ValueError):
        return False  # unreadable/corrupt -> do not touch; never crash init
    if not isinstance(metrics, dict):
        return False

    wf = metrics.get("workflow")
    if not isinstance(wf, dict):
        wf = {}
        metrics["workflow"] = wf

    # workflow_id: always correct to the authoritative live mission identity.
    wf["workflow_id"] = workflow_id

    # started_at: preserve a genuine existing value; fill only when missing/null
    # or still the shipped example template (stale placeholder).
    cur_started = wf.get("started_at")
    if cur_started in (None, "", _EXAMPLE_STARTED_AT) or not isinstance(cur_started, str):
        wf["started_at"] = started_at

    try:
        with open(path, "w") as f:
            json.dump(metrics, f, indent=2)
    except OSError:
        return False
    return True


# The placeholder started_at shipped in metrics.example.json. Used only to detect
# "still the template" so a real earlier start time is never clobbered.
_EXAMPLE_STARTED_AT = "2026-09-25T22:30:00-05:00"


def _ensure_dirs():
    for d in (STATE_DIR, CHECKPOINT_DIR, RESULTS_DIR):
        os.makedirs(d, exist_ok=True)


def _load_state():
    if not os.path.exists(STATE_FILE):
        _fail("No workflow-state.json. Run `fsm.py init` first.")
    with open(STATE_FILE) as f:
        return json.load(f)


def _save_state(state):
    state["updated_at"] = _now()
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def _checkpoint(state):
    """Persist an immutable checkpoint after every meaningful transition."""
    name = "cp_{:03d}_{}.json".format(state["transition_count"], state["current_state"])
    with open(os.path.join(CHECKPOINT_DIR, name), "w") as f:
        json.dump(state, f, indent=2)


def _fail(msg, code=2):
    print("FSM-REJECT: " + msg)
    sys.exit(code)


def _ok(msg):
    print(msg)


def _artifact_path(rel):
    return os.path.join(MISSION_DIR, rel)


# ----------------------------------------------------------------------------
# Stage-2 WP-A: CODING audit & authorization integrity (feature-independent)
# ----------------------------------------------------------------------------
# The PLANNING-approved command-security scope (results/allowed_mos.json) is the
# authorization baseline for the whole CODING attempt. The engine snapshots a hash
# of it into state/ (engine-owned, outside results/) when PLANNING->CODING is
# admitted, and re-checks it at the CODING-exit boundary so an out-of-band rewrite
# of allowed_mos.json DURING coding is detected. Generic: it hashes bytes, it does
# not interpret any MO/parameter.
def _allowed_mos_baseline_path():
    return os.path.join(STATE_DIR, "allowed_mos_baseline.json")


def _sha256_file(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def _snapshot_allowed_mos_baseline(state=None):
    """Record the PLANNING-approved allowed_mos.json hash as the engine-owned
    authorization baseline for the CODING attempt. Called on the authorized entry
    into CODING (PLANNING->CODING or an approved FIX_VALIDATION->CODING).

    Stage-4 Fix B — this is NO LONGER best-effort/silent. If the baseline cannot be
    created (the approved allowed_mos.json is absent, or the state write fails) the
    engine HARD-FAILS (`_fail`) rather than admitting CODING with protection
    silently inactive. On success it also sets the engine-owned POSITIVE signal
    state['allowed_mos_baseline_expected']=True so the CODING-exit check can tell a
    fresh (baseline-expected) mission from a genuinely legacy one (flag absent).
    The baseline records the iteration it belongs to so a refreshed iteration is
    unambiguous. Feature-independent (hashes bytes only)."""
    src = _artifact_path("results/allowed_mos.json")
    digest = _sha256_file(src)
    if digest is None:
        _fail("Cannot admit CODING: the PLANNING-approved results/allowed_mos.json is "
              "missing/unreadable, so the engine-owned authorization baseline cannot be "
              "created. The command-security scope MUST exist before CODING runs.")
    iteration = state.get("iteration") if isinstance(state, dict) else None
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(_allowed_mos_baseline_path(), "w") as f:
            json.dump({"allowed_mos_sha256": digest, "iteration": iteration, "at": _now()},
                      f, indent=2)
    except OSError as exc:
        _fail("Cannot admit CODING: failed to write the engine-owned authorization "
              "baseline ({}). Refusing to proceed with authorization protection "
              "silently inactive.".format(exc))
    # Positive, engine-owned signal that this mission HAS a baseline mechanism active.
    if isinstance(state, dict):
        state["allowed_mos_baseline_expected"] = True


def _verify_allowed_mos_unchanged(expected=False):
    """Return (ok, detail). Compare the current results/allowed_mos.json against the
    engine-owned PLANNING baseline hash.

    Stage-4 Fix B — `expected` is the POSITIVE fresh-mission signal (from
    state['allowed_mos_baseline_expected'], set when the engine snapshotted the
    baseline on CODING admission). When `expected` is True the check FAILS CLOSED on
    a missing / unreadable / invalid baseline (a fresh mission whose baseline was
    removed or corrupted is a tamper signal, not 'legacy'). When `expected` is False
    (a genuinely legacy mission that predates the baseline mechanism) the check
    stays fail-OPEN on a missing baseline for backward compatibility. A present,
    valid baseline that MISMATCHES the live allowed_mos.json is ALWAYS a hard FAIL,
    regardless of `expected`."""
    base = _allowed_mos_baseline_path()
    if not os.path.exists(base):
        if expected:
            return False, ("results/allowed_mos.json authorization baseline is MISSING at "
                           "CODING exit but this mission recorded one on CODING admission "
                           "(allowed_mos_baseline_expected=true) — the engine-owned baseline "
                           "was removed during CODING (tamper signal).")
        return True, "no allowed_mos baseline on disk (legacy mission; not enforced)"
    try:
        with open(base) as f:
            expected_hash = json.load(f).get("allowed_mos_sha256")
    except (OSError, ValueError):
        if expected:
            return False, ("results/allowed_mos.json authorization baseline is UNREADABLE/"
                           "INVALID at CODING exit but this mission recorded one on CODING "
                           "admission — the engine-owned baseline was corrupted (tamper signal).")
        return True, "allowed_mos baseline unreadable (legacy mission; not enforced)"
    if not expected_hash:
        if expected:
            return False, ("results/allowed_mos.json authorization baseline is present but "
                           "carries no hash (invalid) while this mission expected a baseline "
                           "(tamper signal).")
        return True, "allowed_mos baseline carries no hash (legacy mission; not enforced)"
    current = _sha256_file(_artifact_path("results/allowed_mos.json"))
    if current is None:
        return False, ("results/allowed_mos.json is missing at CODING exit but a "
                       "PLANNING authorization baseline exists — the approved "
                       "security scope was removed during CODING.")
    if current != expected_hash:
        return False, ("results/allowed_mos.json changed during CODING: its hash no "
                       "longer matches the PLANNING-approved authorization baseline. "
                       "The command-security scope is PLANNING-authored and immutable "
                       "within an attempt; a change requires re-planning (the engine "
                       "re-derives it on a new authorized attempt).")
    return True, "allowed_mos.json matches the PLANNING-approved baseline"


def _read_gate_route():
    """Read the deterministic Confidence/Evidence/Semantic Gate route from disk.

    The engine routes out of SEMANTIC_EVALUATION on the machine-checkable gate
    decision (results/gate-decision.json), never on an LLM claim — mirroring how
    VERIFYING re-reads the verifier verdict and FIX_VALIDATION the fix verdict.
    A missing/malformed decision is treated pessimistically as "RCA" (never an
    accept): a semantic gate that did not produce a readable route cannot
    authorize REPORTING.
    """
    gate_out = _artifact_path("results/gate-decision.json")
    if not os.path.exists(gate_out) or os.path.getsize(gate_out) == 0:
        return None
    try:
        with open(gate_out) as gf:
            return json.load(gf).get("route")
    except Exception:  # noqa: BLE001
        return None


def _read_rca_originating_stage():
    """Read root_cause.originating_stage from the gate-validated RCA output.

    The engine routes the SSoT re-run on the machine-checkable RCA attribution
    (results/rca-output.json), never on an LLM claim — mirroring _read_gate_route.
    The RCA OUTPUT gate's Rule 6 has already enforced that a FEATURE_MD stage
    rests on CONFIRMED/OBSERVED evidence + a named deficiency, so trusting this
    value here is safe. A missing/malformed output returns None (no re-run).
    """
    rca_out = _artifact_path("results/rca-output.json")
    if not os.path.exists(rca_out) or os.path.getsize(rca_out) == 0:
        return None
    try:
        with open(rca_out) as rf:
            return (json.load(rf).get("root_cause") or {}).get("originating_stage")
    except Exception:  # noqa: BLE001
        return None


def _read_rca_recoverable_reexecution():
    """True iff the gate-validated RCA output declares a RECOVERABLE missing/
    incomplete execution-evidence problem that a Coder re-execution can fix.

    This is the machine-checkable condition for the RCA -> CODING evidence-recovery
    route. It is deliberately STRICTER than originating_stage alone (correction #2):
    re-execution is authorized ONLY when ALL of the following hold in
    results/rca-output.json:
      * recovery.action == "RE_EXECUTE"
      * recovery.recoverable is True           (an unavailable env / unsupported
                                                 recovery is recoverable=false -> NOT
                                                 re-executed; no repeated dead-env runs)
      * root_cause.originating_stage in {CODER, ENVIRONMENT}
      * at least one fix_suggestion exists      (a concrete, justified recovery plan)
    The RCA OUTPUT gate (validate_test_rca_analyzer.py) independently enforces the
    evidence discipline behind these fields, so trusting them here is safe. Fails
    closed: any missing/malformed field returns False, preserving the default
    (Fix Gate / TICKET) route — re-execution is never entered on ambiguity.
    """
    rca_out = _artifact_path("results/rca-output.json")
    if not os.path.exists(rca_out) or os.path.getsize(rca_out) == 0:
        return False
    try:
        with open(rca_out) as rf:
            r = json.load(rf)
    except Exception:  # noqa: BLE001
        return False
    recovery = r.get("recovery") or {}
    stage = (r.get("root_cause") or {}).get("originating_stage")
    has_plan = bool(r.get("fix_suggestions") or [])
    return (
        recovery.get("action") == "RE_EXECUTE"
        and recovery.get("recoverable") is True
        and stage in ("CODER", "ENVIRONMENT")
        and has_plan
    )


def _read_verifier_pass_not_accepted():
    """True iff the deterministic verifier output on disk says the Analyzer verdict
    was PASS but the Verifier did NOT confirm it RELIABLE (UNRELIABLE/INCONCLUSIVE).

    Used by the VERIFYING non-PASS branch to distinguish a PASS the Verifier could
    not accept (-> STOP, unaccepted evidence) from a genuine analyzer FAIL/INCONCLUSIVE
    (-> RCA, a failure to root-cause). Reads only the machine-checkable artifact the
    cmd_advance VERIFYING gate already validated, never an LLM claim. Fails closed:
    a missing/malformed artifact, or any analyzer_verdict other than exactly "PASS",
    returns False so the default RCA route is preserved (never a silent STOP).
    """
    vo = _artifact_path("results/test-verifier-output.json")
    if not os.path.exists(vo) or os.path.getsize(vo) == 0:
        return False
    try:
        with open(vo) as vf:
            v = json.load(vf)
    except Exception:  # noqa: BLE001
        return False
    return v.get("analyzer_verdict") == "PASS" and v.get("verification_status") != "RELIABLE"


def _read_verifier_inconclusive():
    """True iff the deterministic verifier output on disk says the analysis was
    INCONCLUSIVE (analyzer_verdict == "INCONCLUSIVE" AND verification_status ==
    "INCONCLUSIVE").

    Used by the VERIFYING non-PASS branch to route an INCONCLUSIVE analysis to
    STOP (unaccepted/incomplete evidence — analysis was impossible, e.g. the log
    was unavailable) instead of RCA. RCA's INPUT gate hard-requires analyzer
    verdict=FAIL (schema const), so an INCONCLUSIVE verdict cannot enter RCA; that
    path is a dead end. STOP -> DONE yields verdict INCONCLUSIVE, mirroring how a
    PASS the Verifier could not confirm RELIABLE already terminates at STOP.

    Reads only the machine-checkable artifact the cmd_advance VERIFYING gate
    already validated, never an LLM claim. Fails closed: a missing/malformed
    artifact, or anything other than BOTH fields being exactly "INCONCLUSIVE",
    returns False so the default RCA route is preserved (never a silent STOP on
    ambiguous evidence). The verifier OUTPUT validator already enforces that an
    analyzer_verdict=INCONCLUSIVE forces verification_status=INCONCLUSIVE, so the
    two-field agreement here can never contradict a validated artifact.
    """
    vo = _artifact_path("results/test-verifier-output.json")
    if not os.path.exists(vo) or os.path.getsize(vo) == 0:
        return False
    try:
        with open(vo) as vf:
            v = json.load(vf)
    except Exception:  # noqa: BLE001
        return False
    return (v.get("analyzer_verdict") == "INCONCLUSIVE"
            and v.get("verification_status") == "INCONCLUSIVE")


def _read_gate_pass_not_accepted():
    """True iff the deterministic gate decision on disk reflects an Analyzer PASS
    that the semantic layer could not ACCEPT (route is not ACCEPT_PASS/RETRY_SEMANTIC).

    Used by the SEMANTIC_EVALUATION fall-through to distinguish a RELIABLE PASS the
    semantic layer rejected (-> STOP, unaccepted evidence) from a case whose underlying
    analyzer verdict is FAIL/INCONCLUSIVE (-> RCA). Reads only the machine-checkable
    gate-decision.json (the same artifact cmd_advance already validated), never an LLM
    claim. Fails closed on conflicting verdict evidence: feature_verdict and
    analyzer_verdict must BOTH be exactly "PASS" and AGREE; any disagreement,
    non-PASS value, or missing/malformed artifact returns False so the default RCA
    route is preserved (never a silent STOP on ambiguous evidence).
    """
    gate_out = _artifact_path("results/gate-decision.json")
    if not os.path.exists(gate_out) or os.path.getsize(gate_out) == 0:
        return False
    try:
        with open(gate_out) as gf:
            g = json.load(gf)
    except Exception:  # noqa: BLE001
        return False
    fv = g.get("feature_verdict")
    av = g.get("analyzer_verdict")
    # Fail closed on conflicting verdict evidence: require both present, equal, PASS.
    if fv is None or av is None or fv != av:
        return False
    return fv == "PASS"


def _enforce_output_gate(gate_label, validator_name, extra_args):
    """Re-run an authoritative deterministic OUTPUT validator from disk and FAIL
    CLOSED on any non-zero exit, BEFORE the engine mutates any state.

    This closes the VERIFYING / SEMANTIC_EVALUATION / FIX_VALIDATION gate-bypass:
    those branches previously trusted that the orchestrator had run the OUTPUT
    validator and only re-checked a few scalar fields of the decision artifact for
    mutual consistency. A malformed / forged / unvalidated artifact that happened
    to carry self-consistent scalar fields could advance as if it had passed
    validation. The engine now RE-RUNS the SAME authoritative validator the
    orchestrator is supposed to have run (validate_test_verifier.py /
    validate_semantic_evaluator.py + validate_confidence_evidence_semantic_gate.py
    / fix_validator.py), mirroring the ANALYZING / FEATURE_AUTHORING / PLANNING
    branches that already do this.

    This is a VALIDATION safety net only — it adds no routing, no new states, no
    thresholds, and no model calls, and it NEVER mutates state (it only runs
    validators that read artifacts on disk). The validators share one contract:
    exit 0 = PASS, non-zero (1 REJECT / 2 usage-IO) = not validated -> _fail(...),
    which exits non-zero WITHOUT persisting a transition. A non-zero `fsm advance`
    is exactly the REJECT signal the orchestrator's §1a Validation Gate Protocol
    already regenerates-and-retries under the bounded M (validation-retry) budget;
    no new recovery logic is introduced here.

    A well-formed but non-positive result (UNRELIABLE / INCONCLUSIVE verifier
    verdict, a RETRY_SEMANTIC / RCA gate route, a REJECTED fix) PASSES its own
    OUTPUT validator (exit 0) — those are VALID outputs, not malformed artifacts —
    so this never forces regeneration of a legitimate rejection; the existing
    routing/retry/STOP handling is untouched.
    """
    import subprocess as _sp
    validator = os.path.join(
        os.path.dirname(WORKFLOW_DIR), "validation", validator_name)
    cmd = [sys.executable, validator] + extra_args
    gate = _sp.run(cmd, capture_output=True, text=True)
    if gate.returncode != 0:
        _fail("Cannot leave {}: the authoritative OUTPUT validator ({}) did not "
              "pass (exit {}). The decision artifact is not validated and must not "
              "advance; regenerate it and re-run the gate (orchestrator §1a M-bounded "
              "recovery).\n{}".format(
                  gate_label, validator_name, gate.returncode,
                  (gate.stdout + gate.stderr).strip()))


def _preflight_before_coding(state):
    """Run the fail-closed PRE-CODING preflights when leaving PLANNING.

    Two independent, read-only checks that must pass BEFORE any coding / live
    activity, each of which FAILS CLOSED (no transition) on failure:

      1. Node-selection preflight. Resolve mission.env to EXACTLY ONE target node
         via the shared ordered-block resolver (node_inventory). An undeclared /
         unknown / ambiguous selector, duplicate GNB ids, or a malformed node
         block aborts the run here — before the Coder drives any live node — and
         writes the derived single-valued results/resolved_node.env that legacy
         shell consumers source (so no consumer ever picks a first/last raw
         assignment). A single-node mission resolves unchanged.

      2. Evaluator readiness preflight. Invoke the EXACT configured evaluator path
         (SEMANTIC_EVAL_CLI wrapper + SEMANTIC_EVAL_MODEL + the versioned prompt +
         the output schema) on a fixed minimal probe and require schema-valid
         output. If the evaluator cannot return schema-valid output, stop before
         coding with a precise diagnostic. This is NOT a fallback, model change,
         or semantic bypass: the runtime Semantic Evaluator keeps its bounded
         retries and fail-closed UNAVAILABLE behaviour unchanged (availability can
         change after preflight).
    """
    import subprocess as _sp
    validation_dir = os.path.join(os.path.dirname(WORKFLOW_DIR), "validation")

    # (1) Node-selection preflight — resolve + write resolved_node.env, fail closed.
    if _node_inventory is None:
        _fail("Cannot leave PLANNING: node_inventory resolver unavailable (import "
              "failed). Cannot safely select the target node before live activity.")
    resolved_env = os.path.join(RESULTS_DIR, "resolved_node.env")
    try:
        resolved = _node_inventory.resolve_target_node(
            os.path.join(MISSION_DIR, "mission.env"))
        _node_inventory.write_resolved_env(resolved, resolved_env)
    except _node_inventory.NodeInventoryError as exc:
        _fail("Cannot leave PLANNING: target-node selection FAILED (fail-closed). "
              "{}\nDeclare TARGET_NODE_GNB_ID=<one parsed NODE_GNB_ID> in mission.env "
              "so exactly one node record is selected before any live activity.".format(exc))
    except OSError as exc:
        _fail("Cannot leave PLANNING: could not resolve/write the target node: {}".format(exc))

    # (1b) Collection-to-plan profile compatibility — deterministic, fail closed.
    # The mission's LOG_PROFILE and the promoted plan's evidence_profile must be
    # compatible (identical / map to the same collection procedure via the central
    # registry) before any coding/live activity.
    compat = os.path.join(validation_dir, "profile_compat_check.py")
    if os.path.exists(compat):
        cc = _sp.run([sys.executable, compat, "--mission-dir", MISSION_DIR],
                     capture_output=True, text=True)
        if cc.returncode != 0:
            _fail("Cannot leave PLANNING: collection-to-plan profile compatibility "
                  "check FAILED. The mission LOG_PROFILE and the plan's evidence_profile "
                  "must agree before coding/live activity.\n{}".format(
                      (cc.stdout + cc.stderr).strip()))

    # (2) Evaluator readiness preflight — exact wrapper/model/prompt/schema probe.
    preflight = os.path.join(validation_dir, "semantic_eval_preflight.py")
    if os.path.exists(preflight):
        cmd = [sys.executable, preflight, "--mission-dir", MISSION_DIR]
        pf = _sp.run(cmd, capture_output=True, text=True)
        if pf.returncode != 0:
            _fail("Cannot leave PLANNING: Semantic Evaluator readiness preflight "
                  "FAILED (exit {}). The configured evaluator could not return "
                  "schema-valid output on the fixed probe; fix the binding/model/"
                  "transport before coding. (Runtime retains bounded retries + "
                  "fail-closed UNAVAILABLE; this preflight adds no fallback.)\n{}".format(
                      pf.returncode, (pf.stdout + pf.stderr).strip()))


def _invalidate_derived_artifacts():
    """Remove everything derived from the OLD feature.md before an SSoT re-run.

    When RCA attributes the failure to FEATURE_MD and the engine routes back to
    FEATURE_AUTHORING, the plan / scope / progress contract / per-run results were
    all derived from the now-discredited single source of truth. They MUST be
    cleared so the re-authored feature.md cannot silently inherit stale downstream
    state. We DELETE derived artifacts only — never the mission inputs
    (mission.env, the feature doc) and never feature.md itself (the author
    overwrites it). Missing files are ignored. This mirrors run.sh `clean` but is
    scoped to the SSoT-derived set and runs inside the engine on the transition.
    """
    derived = [
        # plan + its immutable baseline + active revision
        "results/test-plan.md", "results/test-plan.json",
        "original_test_plan.json", "results/active_plan.json",
        # security scope + progress contract (re-derived from the new plan)
        "results/allowed_mos.json", "results/milestone_state.json",
        # per-run execution/analysis/verify/semantic/rca outputs
        "results/results.json", "results/test-execution-plan.json",
        "results/test-verifier-output.json", "results/semantic-evaluation.json",
        "results/gate-decision.json", "results/rca-output.json",
        # the planner INPUT manifest regenerated from feature.md
        "validation/test-planner-input.json",
    ]
    removed = []
    for rel in derived:
        p = _artifact_path(rel)
        try:
            if os.path.isfile(p):
                os.remove(p)
                removed.append(rel)
        except OSError:
            pass  # best-effort; a locked/absent file must not crash the engine
    return removed


def _missing_artifacts(state_name, iteration=None):
    missing = []
    for rel in REQUIRED_ARTIFACTS.get(state_name, []):
        # Some required artifacts are per-attempt (e.g. the command sub-loop's
        # command_history_attempt_{iteration}.jsonl). Substitute the engine's
        # current iteration so the correct attempt file is enforced.
        rel_resolved = rel.format(iteration=iteration) if "{iteration}" in rel else rel
        p = _artifact_path(rel_resolved)
        if not os.path.exists(p) or os.path.getsize(p) == 0:
            missing.append(rel_resolved)
    return missing


def _memory_available():
    """True only when the bootstrap probe recorded metrics.memory.available=true.

    Deterministic and defensive: any missing/malformed metrics file, missing
    block, or non-true value yields False (so an unreadable record NEVER forces
    the memory-retrieval requirement — graceful degradation, never a false block).
    The flag itself is owned by the §1.2 bootstrap probe (memory_bank.py health
    --sync-metrics), not by the LLM.
    """
    try:
        with open(_artifact_path("results/metrics.json")) as f:
            m = json.load(f)
        return (m.get("memory") or {}).get("available") is True
    except Exception:  # noqa: BLE001 - any error -> not available -> do not block
        return False


# ----------------------------------------------------------------------------
# AgentResult envelope validation (typed-function boundary)
# ----------------------------------------------------------------------------
# Every agent is treated as a typed function:  Agent(inputs) -> AgentResult.
# The engine validates the envelope before it will consider any transition.
# Semantic contract validation (schemas in validation/*.schema.json) is still
# performed by the per-agent validators; the FSM enforces the ENVELOPE and the
# transition, i.e. the control-plane boundary.
ENVELOPE_REQUIRED = ["agent", "state", "status", "iteration", "artifacts", "evidence"]


def _validate_envelope(state, result_path):
    if not os.path.exists(result_path):
        _fail("AgentResult not found: {}".format(result_path))
    try:
        with open(result_path) as f:
            r = json.load(f)
    except Exception as e:  # noqa: BLE001
        _fail("AgentResult is not valid JSON: {}".format(e))

    for key in ENVELOPE_REQUIRED:
        if key not in r:
            _fail("AgentResult missing required field '{}'".format(key))

    expected_agent = STATE_AGENT.get(state["current_state"])
    if r["agent"] != expected_agent:
        _fail("AgentResult.agent '{}' != expected '{}' for state {}".format(
            r["agent"], expected_agent, state["current_state"]))

    if r["state"] != state["current_state"]:
        _fail("AgentResult.state '{}' != engine current_state '{}'".format(
            r["state"], state["current_state"]))

    if r["status"] not in VALID_STATUSES:
        _fail("AgentResult.status '{}' not in {}".format(r["status"], VALID_STATUSES))

    if int(r["iteration"]) != int(state["iteration"]):
        _fail("AgentResult.iteration {} != engine iteration {}".format(
            r["iteration"], state["iteration"]))

    if not isinstance(r["artifacts"], list):
        _fail("AgentResult.artifacts must be a list")

    # Evidence must be a non-empty list for any PASS claim (NO EVIDENCE -> NO PASS).
    if r["status"] == "PASS" and (not isinstance(r["evidence"], list) or not r["evidence"]):
        _fail("PASS claim requires non-empty 'evidence' list (NO EVIDENCE -> NO PASS)")

    return r


# ----------------------------------------------------------------------------
# Deterministic transition logic  (state, status) -> next_state
# ----------------------------------------------------------------------------
def _compute_next_state(state, result):
    cur = state["current_state"]
    status = result["status"]
    it = state["iteration"]
    max_it = state["max_iterations"]

    if cur == "FEATURE_AUTHORING":
        # The Feature Author produced feature.md + feature-extraction.json. The
        # authoritative decision is the deterministic Feature Author OUTPUT gate
        # re-read from disk in cmd_advance (the engine trusts the machine-checked
        # PASS, not the LLM claim). status=STOP (a required section could not be
        # grounded in the feature doc) halts the run rather than planning against
        # an inaccurate single source of truth.
        if status == "STOP":
            return "STOP"
        return "PLANNING"

    if cur == "PLANNING":
        if status == "STOP":
            return "STOP"
        return "CODING"

    if cur == "CODING":
        if status == "STOP":
            return "STOP"
        return "ANALYZING"

    if cur == "ANALYZING":
        # The Analyzer forms a conclusion but no longer routes. Every analysis
        # is handed to the deterministic Verifier (engineering-confidence gate).
        return "VERIFYING"

    if cur == "VERIFYING":
        # The Verifier copies the Analyzer's verdict through and reports its
        # RELIABILITY. The orchestrator emits status=PASS iff the verifier
        # output is analyzer_verdict=PASS AND verification_status=RELIABLE;
        # any other outcome (FAIL+RELIABLE, UNRELIABLE, INCONCLUSIVE) is
        # status=CONTINUE and routes to RCA for controlled re-analysis /
        # additional evidence / root-cause. A PASS no longer goes straight to
        # REPORTING: it must first clear the independent V5.0 semantic challenge.
        if status == "PASS":
            return "SEMANTIC_EVALUATION"
        # Non-PASS out of VERIFYING. Three sub-cases, decided from the
        # machine-checkable verifier output on disk (never an LLM claim):
        #   analyzer_verdict=PASS but not RELIABLE   (#2)  -> RCA while budget remains
        #   analyzer_verdict=INCONCLUSIVE (+ verif    (#5)  -> RCA while budget remains
        #       INCONCLUSIVE)
        #   otherwise (analyzer FAIL)                 (#3/#4) -> RCA (unchanged)
        #
        # #2 and #5 are NOT feature failures — they are unaccepted / insufficient
        # evidence. They are now given an OPPORTUNITY to enter RCA for diagnosis and
        # (when RCA finds a recoverable execution/collection problem) targeted
        # re-execution, instead of terminating immediately. This reuses the shared
        # engineering budget N: entry is allowed only while it < max_it; once the
        # budget is exhausted there is no further attempt to run, so the lineage
        # terminates at STOP -> DONE (verdict INCONCLUSIVE, preserved by
        # _derive_verdict via the evidence_recovery_lineage marker). The marker is
        # persisted in cmd_advance (§6d) so an exhausted #2/#5 lineage that passes
        # THROUGH RCA/TICKET is never mis-derived as a feature FAIL.
        #
        # Fails closed: both helpers return False on any ambiguity, so an ambiguous/
        # missing verifier artifact falls through to the genuine-FAIL RCA route.
        if _read_verifier_pass_not_accepted() or _read_verifier_inconclusive():
            return "RCA" if it < max_it else "STOP"
        return "RCA"

    if cur == "SEMANTIC_EVALUATION":
        # V5.0 independent semantic gate (a VALIDATION layer). The authoritative
        # decision is the deterministic Confidence/Evidence/Semantic Gate route
        # re-read from results/gate-decision.json in cmd_advance (the engine
        # trusts the machine-checkable route, not the LLM claim). Routing:
        #   ACCEPT_PASS                 -> REPORTING   (semantic positive: follow analyzer PASS + verifier RELIABLE)
        #   RETRY_SEMANTIC              -> SEMANTIC_EVALUATION (re-validate ONLY) while the M
        #                                  validation-attempt budget remains; this does NOT consume an
        #                                  engineering iteration N and does NOT re-run CODING. Once M is
        #                                  spent the gate itself emits RCA (attempts_exhausted).
        #   RCA / CONTINUE / SEMANTIC_REVIEW -> RCA   (a genuine semantic REJECT routes here DIRECTLY;
        #                                  also INCONCLUSIVE, an UNRELIABLE CONTINUE — re-running the
        #                                  evaluator on an unreliable analysis cannot help — or an
        #                                  M-exhausted UNAVAILABLE/review). Only RETRY_SEMANTIC loops.
        # The Semantic Evaluator can REDUCE trust in a PASS (block REPORTING) but
        # never creates a PASS or flips a FAIL — a FAIL never reaches this state.
        #
        # M is TOTAL semantic attempts (the initial attempt + retries). semantic_retry
        # counts attempts ALREADY made in this SEMANTIC_EVALUATION entry (0 on first
        # entry, incremented on each self-loop in section 6b). We may self-loop only
        # while a further attempt remains, i.e. (semantic_retry + 1) < M.
        gate_route = _read_gate_route()
        if gate_route == "ACCEPT_PASS":
            return "REPORTING"
        if gate_route == "RETRY_SEMANTIC":
            attempts_made = state.get("semantic_retry", 0) + 1  # include the current attempt
            if attempts_made >= state.get("max_validation_retries", 5):
                # Total-attempt budget M reached; the gate should already have routed
                # RCA (attempts_exhausted). Safety net so the loop is always bounded.
                return "RCA"
            return "SEMANTIC_EVALUATION"
        # route in {RCA, CONTINUE, SEMANTIC_REVIEW}, or a missing/malformed/unknown
        # route (pessimistic: a semantic gate that did not produce a readable ACCEPT
        # or an explicit RETRY_SEMANTIC never reports) -> root cause. An UNRELIABLE
        # CONTINUE and a borderline SEMANTIC_REVIEW go to RCA rather than looping,
        # since re-running the evaluator on unchanged inputs cannot change them.
        #
        # EXCEPTION (NARROW, evidence-based): ONLY the terminal route == "RCA" with an
        # underlying Analyzer verdict of PASS (a RELIABLE PASS the semantic layer could
        # not ACCEPT: a genuine reject below the review threshold, a review-band score
        # with the M budget exhausted, or an UNAVAILABLE evaluator with M exhausted —
        # all of which the gate emits as route=RCA) is redirected to STOP. There is no
        # failure to root-cause and RCA's INPUT gate forbids a PASS, so RCA is a dead end
        # for this case; STOP -> DONE yields verdict INCONCLUSIVE (unaccepted evidence,
        # never feature FAIL). CONTINUE / SEMANTIC_REVIEW / unknown routes are LEFT
        # UNCHANGED -> RCA: CONTINUE is only emitted on verification_status=UNRELIABLE
        # (unreachable here — the VERIFYING gate only admits a RELIABLE PASS into this
        # state), SEMANTIC_REVIEW is never emitted by the current gate, and an unknown
        # route must stay pessimistic. Fails closed: _read_gate_pass_not_accepted()
        # returns False unless feature_verdict and analyzer_verdict are both present,
        # equal, and PASS, so any FAIL/INCONCLUSIVE/ambiguous case keeps the RCA route.
        if gate_route == "RCA" and _read_gate_pass_not_accepted():
            return "STOP"
        return "RCA"

    if cur == "REPORTING":
        # After a passing report, go to TICKET gate (which will no-op to DONE
        # when there is no RCA report, per workflow). Keeping TICKET in the path
        # preserves a single terminal funnel.
        return "TICKET"

    if cur == "RCA":
        # RCA returns CONTINUE (proposes a fix) or STOP (final report produced).
        # RCA has PROPOSAL authority only; it may NOT send a fix straight to the
        # Coder. A fixable CONTINUE is handed to the deterministic Fix Gate.
        if status == "CONTINUE":
            # SSoT re-run path (A): if the gate-validated RCA attributed the root
            # cause to FEATURE_MD, a CODING fix cannot repair the single source of
            # truth — the correct action is a re-run from authoring. This takes
            # priority over the Fix Gate and is gated on the machine-checked
            # originating_stage (Rule 6 ensured it rests on confirmed evidence).
            # A confirmed feature.md correction is treated like an engineering
            # fix: it consumes the SHARED engineering budget N (MAX_ITERATIONS),
            # bounded by the SAME it >= max_it check the Fix path uses, rather
            # than a separate re-author budget. The iteration is incremented on
            # the RCA -> FEATURE_AUTHORING transition in cmd_advance (§6c), the
            # sole admission point of a feature-corrected attempt.
            if _read_rca_originating_stage() == "FEATURE_MD":
                if it < max_it:
                    return "FEATURE_AUTHORING"
                # Engineering budget exhausted: no further attempt (feature or
                # coding) may run. Stop into a ticket rather than loop forever.
                return "TICKET"
            # Evidence-recovery re-execution path (B): RCA diagnosed a RECOVERABLE
            # missing/incomplete execution-evidence problem and proposed a concrete
            # re-execution. This is the recovery destination for #2 (a PASS the
            # Verifier could not confirm RELIABLE) and #5 (INCONCLUSIVE) when the
            # gap is a collection/execution fault that re-running the Coder can fix.
            #
            # Gated on the machine-checked RCA output, NOT on a bare
            # originating_stage=ENVIRONMENT: _read_rca_recoverable_reexecution()
            # requires recovery.action=RE_EXECUTE AND recovery.recoverable=true AND
            # a CODER/ENVIRONMENT stage AND >=1 fix_suggestion. An UNRECOVERABLE /
            # unavailable environment (recoverable=false) is NOT re-executed — it
            # falls through to the Fix Gate / TICKET like any other RCA outcome, so
            # we never loop re-running the Coder against a dead environment
            # (correction #2). Reuses the shared N budget via the SAME it < max_it
            # guard; N is incremented once on RCA -> CODING in cmd_advance (§6d).
            if _read_rca_recoverable_reexecution():
                if it < max_it:
                    return "CODING"
                return "TICKET"
            if it >= max_it:
                # Out of iterations: no further CODING can run, so there is no
                # fix to gate. RCA must have produced a final report -> ticket.
                return "TICKET"
            return "FIX_VALIDATION"
        # STOP -> final RCA report exists -> ticket.
        return "TICKET"

    if cur == "FIX_VALIDATION":
        # Deterministic Fix Gate. The orchestrator emits status=PASS iff the
        # fix-validator output on disk is APPROVED; any REJECTED (or missing)
        # verdict is status=STOP and hard-stops the loop into TICKET. The
        # authoritative routing re-reads results/fix-validator-output.json in
        # cmd_advance (the engine trusts the machine-checkable verdict, not the
        # LLM claim), exactly like the VERIFYING gate. The iteration is
        # incremented here (not at RCA) because the Fix Gate is now the sole
        # authority that admits a new attempt into the retry loop.
        if status == "PASS":
            return "CODING"
        return "TICKET"

    if cur == "TICKET":
        return "DONE"

    if cur == "STOP":
        return "DONE"

    _fail("No transition rule for state {}".format(cur))


# ----------------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------------
def cmd_init(args):
    _ensure_dirs()
    state = {
        "schema": "workflow-state/v1",
        "workflow_id": args.workflow_id,
        "current_state": START_STATE,
        "iteration": 1,
        "max_iterations": args.max_iterations,
        "semantic_retry": 0,
        "max_validation_retries": getattr(args, "max_validation_retries", 5),
        "reauthor_reruns": 0,
        "max_reauthor_reruns": getattr(args, "max_reauthor_reruns", 1),
        "evidence_recovery_lineage": False,
        "transition_count": 0,
        "history": [],
        "agent_statuses": {},
        "reliability": {
            "workflow_integrity": "UNKNOWN",
            "execution_integrity": "UNKNOWN",
            "evidence_completeness": "UNKNOWN",
            "analysis_reliability": "UNKNOWN",
            "contract_verification": "UNKNOWN",
        },
        "terminated": False,
        "verdict": None,
        "created_at": _now(),
        "updated_at": _now(),
    }
    _save_state(state)
    _checkpoint(state)
    # F2: stamp the live workflow identity into results/metrics.json when it
    # already exists (e.g. reinit of an existing mission). On a FIRST init the
    # file is seeded by run.sh immediately AFTER this command, so run.sh re-runs
    # the SAME deterministic stamp (`fsm.py stamp-metrics`) once metrics.json is
    # in place. created_at is the authoritative mission-init timestamp.
    _stamp_metrics_identity(state["workflow_id"], state["created_at"])
    _ok("INIT ok. workflow_id={} start_state={} max_iterations={}".format(
        args.workflow_id, START_STATE, args.max_iterations))
    _print_next(state)


def cmd_stamp_metrics(args):
    """F2 helper: (re-)stamp the live workflow identity into results/metrics.json.

    Deterministic, feature-independent, and idempotent. Invoked by run.sh right
    after it seeds results/metrics.json (so the FIRST init, where metrics.json is
    created only AFTER `fsm init`, is covered) and safe to call any number of
    times. Reads the authoritative identity from the persisted workflow state so
    there is a single source of truth (no re-deriving from CLI flags). Only the
    workflow.workflow_id / started_at fields are touched; memory and all other
    blocks are preserved.
    """
    state = _load_state()
    changed = _stamp_metrics_identity(state["workflow_id"], state.get("created_at") or _now())
    _ok("metrics identity stamped (workflow_id={}, changed={})".format(
        state["workflow_id"], changed))


def cmd_current(args):
    state = _load_state()
    _print_next(state)


def _print_next(state):
    cur = state["current_state"]
    if state["terminated"] or cur in TERMINAL_STATES:
        print(json.dumps({
            "terminated": True,
            "verdict": state.get("verdict"),
            "iteration": state["iteration"],
        }, indent=2))
        return
    out = {
        "current_state": cur,
        "agent": STATE_AGENT.get(cur, cur),
        "iteration": state["iteration"],
        "max_iterations": state["max_iterations"],
        "allowed_next_states": ALLOWED_TRANSITIONS.get(cur, []),
        "required_artifacts_to_leave": [
            rel.format(iteration=state["iteration"]) if "{iteration}" in rel else rel
            for rel in REQUIRED_ARTIFACTS.get(cur, [])
        ],
        "result_envelope_path": "validation/{}-result.json".format(STATE_AGENT.get(cur, cur)),
        "instruction": (
            "Reason ONLY as the '{}' agent for state {}. Write the typed "
            "AgentResult envelope, then call: "
            "python3 {} --mission-dir {} advance --from {} --result {}".format(
                STATE_AGENT.get(cur, cur), cur,
                os.path.join(WORKFLOW_DIR, "fsm.py"), MISSION_DIR, cur,
                "validation/{}-result.json".format(STATE_AGENT.get(cur, cur)))
        ),
    }
    # Expose the semantic validation-attempt budget so the Confidence/Evidence/
    # Semantic Gate input can be populated deterministically (no hand-copying from
    # workflow-state.json). The Gate derives attempts_exhausted from these:
    # (semantic_retry + 1) >= max_validation_retries. These attempts NEVER consume
    # an engineering iteration N.
    if cur == "SEMANTIC_EVALUATION":
        out["semantic_retry"] = state.get("semantic_retry", 0)
        out["max_validation_retries"] = state.get("max_validation_retries", 5)
    print(json.dumps(out, indent=2))


def cmd_advance(args):
    state = _load_state()
    cur = state["current_state"]

    if state["terminated"] or cur in TERMINAL_STATES:
        _fail("Workflow already terminated (state={}).".format(cur))

    # The LLM must declare which state it believes it is in; reject drift.
    if args.from_state != cur:
        _fail("Transition rejected: engine is in '{}' but caller claims '{}'. "
              "The LLM may not override the control plane.".format(cur, args.from_state))

    # 1) Validate the typed envelope.
    result = _validate_envelope(state, _artifact_path(args.result))

    # 2) Enforce required artifacts to LEAVE this state.
    missing = _missing_artifacts(cur, state.get("iteration"))
    if missing:
        _fail("Cannot leave {}: required artifacts missing/empty: {}".format(cur, missing))

    # Extra artifact rule: RAG episodic-memory retrieval must NEVER be silently
    # skipped. It is a PASSIVE/advisory layer, so nothing else forces it — which
    # is exactly why the control plane enforces it here. The retrieval artifact is
    # REQUIRED only when the memory layer was actually AVAILABLE for this run
    # (metrics.memory.available == true); when memory is unavailable the retrieval
    # is legitimately skipped (graceful degradation, Appendix D) and must NOT be
    # required. Planner (§1.6) and RCA (§RCA.6) additionally run a blocking
    # memory-ATTENTION gate on their output; the Coder and Feature Author use
    # memory ADVISORY-only (retrieval mandatory-when-available, but no attention
    # gate and no speed impact on the command sub-loop). The gate only requires the
    # retrieval artifact to EXIST and be non-empty — an empty bank / no-relevant
    # memory still yields a valid (empty-selected) record that satisfies it.
    #   state -> (artifact, consumer label)
    _MEMORY_RETRIEVAL_ARTIFACT = {
        "PLANNING":          ("results/memory/planner-retrieved.json", "planner"),
        "RCA":               ("results/memory/rca-retrieved.json", "rca"),
        "CODING":            ("results/memory/coder-retrieved.json", "coder"),
        "FEATURE_AUTHORING": ("results/memory/author-retrieved.json", "author"),
    }
    if cur in _MEMORY_RETRIEVAL_ARTIFACT and _memory_available():
        mem_art, mem_consumer = _MEMORY_RETRIEVAL_ARTIFACT[cur]
        p = _artifact_path(mem_art)
        if not os.path.exists(p) or os.path.getsize(p) == 0:
            _fail("Cannot leave {}: episodic-memory retrieval was skipped but the "
                  "memory layer is AVAILABLE (metrics.memory.available=true). The "
                  "required retrieval artifact '{}' is missing/empty. Run the "
                  "{} memory retrieval (memory_bank.py build-query --consumer {} + "
                  "retrieve) first, or — only if the bank is genuinely unavailable — "
                  "that must be reflected in metrics.memory.available.".format(
                      cur, mem_art, mem_consumer, mem_consumer))

    # Pre-CODING preflight (fail-closed): when leaving PLANNING to enter CODING,
    # resolve the target node (writing results/resolved_node.env) and verify
    # Semantic Evaluator readiness BEFORE any coding / live activity. A non-CONTINUE
    # PLANNING outcome (STOP) never enters CODING, so the preflight is scoped to the
    # advancing path only.
    if cur == "PLANNING" and result["status"] != "STOP":
        _preflight_before_coding(state)

    # Extra artifact rule (Stage-2 WP-A): CODING audit & authorization integrity.
    # At the CODING-exit boundary, verify the per-attempt command-history audit
    # trail against the ENGINE-OWNED append-only ledger in state/ (which the Coder
    # does not write), and verify results/allowed_mos.json is unchanged from the
    # PLANNING-approved baseline. This detects out-of-band deletion / truncation /
    # replacement / in-place rewrite of recorded command rows (approved OR rejected)
    # and any tampering with the authorization scope DURING the active attempt.
    # Feature-independent: operates on generic command records + byte hashes only,
    # never on MO/parameter/feature semantics. A legitimate retry (next sequence,
    # appended via the recorders) and an engine-admitted new iteration are unaffected
    # because every sanctioned append is mirrored into the ledger in lockstep.
    if cur == "CODING":
        hist_rel = "results/command_history_attempt_{}.jsonl".format(state["iteration"])
        hist_path = _artifact_path(hist_rel)
        if _history_ledger is not None:
            ok, detail = _history_ledger.verify(MISSION_DIR, state["iteration"], hist_path)
            if not ok:
                _fail("Cannot leave CODING: command-history audit integrity check "
                      "FAILED against the engine-owned ledger. {}\nThe append-only "
                      "audit trail (approved AND rejected command records) must not be "
                      "deleted, truncated, or rewritten within an active attempt. Use "
                      "next_sequence() to append a corrected retry; a new attempt is "
                      "admitted only by the engine (FIX_VALIDATION -> CODING).".format(detail))
        amok, amdetail = _verify_allowed_mos_unchanged(
            expected=bool(state.get("allowed_mos_baseline_expected")))
        if not amok:
            _fail("Cannot leave CODING: authorization-scope integrity check FAILED. "
                  "{}".format(amdetail))
        # Stage-2B: independently RE-RUN the authoritative Coder OUTPUT validator at
        # the CODING-exit boundary, mirroring how VERIFYING/SEMANTIC/FIX/PLANNING/
        # FEATURE_AUTHORING re-read+re-run their deterministic OUTPUT gates (the engine
        # must not advance CODING on a mere orchestrator CLAIM that the gate passed).
        # This also activates the plan-step coverage check added to validate_test_coder.py
        # (every required authoritative-plan step has a recorded disposition; a SKIPPED
        # step carries a resolving same-step evidence_ref). Scoped to the ADVANCING
        # path only: a CODING status=STOP terminates the run (environment unusable /
        # approved-parameter conflict) through the existing CODING->STOP route and is
        # NOT required to prove full execution coverage — the ledger, allowed_mos, and
        # required command-history artifact checks above STILL apply to STOP. No new
        # routing/threshold/state; a non-zero gate is the existing §1a REJECT signal.
        if result["status"] != "STOP":
            _enforce_output_gate(
                "CODING", "validate_test_coder.py",
                ["--mission-dir", MISSION_DIR,
                 "--output", _artifact_path("results/test-execution-plan.json"),
                 "--iteration", str(state.get("iteration"))])

    # Extra artifact rule: RCA on a terminal (STOP) path must have a final report.
    if cur == "RCA" and result["status"] == "STOP":
        rca_report = _artifact_path("results/deep-rca-report.md")
        rca_report_alt = _artifact_path("results/rca-report.md")
        if not (os.path.exists(rca_report) or os.path.exists(rca_report_alt)):
            _fail("RCA returned STOP but no final RCA report "
                  "(results/deep-rca-report.md or results/rca-report.md) exists.")

    # Extra artifact rule: RCA on the CONTINUE (routing) path must have produced
    # the ONE authoritative canonical output the engine routes on. The RCA->next
    # route is decided by re-reading results/rca-output.json
    # (_read_rca_originating_stage / _read_rca_recoverable_reexecution), both of
    # which fail CLOSED to the default Fix-Gate route when that file is absent.
    # Without this guard a CONTINUE whose canonical output is missing/empty (e.g.
    # the RCA was written only under a non-canonical name) advances SILENTLY to
    # FIX_VALIDATION, defeating FEATURE_MD / recoverable-re-execution routing.
    # Require it here so a missing/invalid canonical artifact is an FSM-REJECT
    # (no advance, state unchanged) rather than a silent misroute. No fallback
    # name is accepted: there is exactly one authoritative RCA output artifact.
    if cur == "RCA" and result["status"] == "CONTINUE":
        rca_out = _artifact_path("results/rca-output.json")
        if not os.path.exists(rca_out) or os.path.getsize(rca_out) == 0:
            _fail("RCA returned CONTINUE but the canonical output "
                  "results/rca-output.json is missing/empty. The engine routes the "
                  "RCA outcome by re-reading results/rca-output.json; without it the "
                  "FEATURE_MD / recoverable-re-execution routes cannot be selected. "
                  "Write the RCA to results/rca-output.json (the sole authoritative "
                  "artifact) and re-run the OUTPUT gate.")

    # Extra routing rule for the VERIFYING gate: the proposed envelope status
    # MUST agree with the deterministic verifier output on disk. The engine
    # trusts the machine-checkable reliability verdict, not the LLM's claim.
    # status=PASS is permitted ONLY when the verifier file says
    # analyzer_verdict=PASS AND verification_status=RELIABLE.
    if cur == "VERIFYING":
        verifier_out = _artifact_path("results/test-verifier-output.json")
        if not os.path.exists(verifier_out) or os.path.getsize(verifier_out) == 0:
            _fail("Cannot leave VERIFYING: results/test-verifier-output.json missing/empty.")
        # Fail closed on the authoritative deterministic OUTPUT validator (closes the
        # bypass: previously only the scalar fields below were re-checked, never the
        # validator). A well-formed UNRELIABLE/INCONCLUSIVE verdict still PASSES this
        # validator, so legitimate non-PASS results are not forced to regenerate.
        _enforce_output_gate(
            "VERIFYING", "validate_test_verifier.py",
            ["--output", verifier_out, "--iteration", str(state.get("iteration"))])
        try:
            with open(verifier_out) as vf:
                v = json.load(vf)
        except Exception as e:  # noqa: BLE001
            _fail("test-verifier-output.json is not valid JSON: {}".format(e))
        v_verdict = v.get("analyzer_verdict")
        v_rel = v.get("verification_status")
        v_status = v.get("status")
        reliable_pass = (v_verdict == "PASS" and v_rel == "RELIABLE")
        # Internal consistency of the verifier artifact itself.
        if (v_status == "PASS") != reliable_pass:
            _fail("Verifier output inconsistent: status='{}' but analyzer_verdict='{}'/"
                  "verification_status='{}' (PASS requires PASS+RELIABLE).".format(
                      v_status, v_verdict, v_rel))
        # The envelope the LLM proposed must match the verifier's routing status.
        if (result["status"] == "PASS") != reliable_pass:
            _fail("VERIFYING envelope status='{}' contradicts the verifier verdict "
                  "(analyzer_verdict='{}', verification_status='{}'). Only PASS+RELIABLE "
                  "may route to REPORTING; everything else routes to RCA.".format(
                      result["status"], v_verdict, v_rel))

    # Extra routing rule for the SEMANTIC_EVALUATION gate (V5.0 deterministic
    # Confidence/Evidence/Semantic Gate): the proposed envelope status MUST agree
    # with the gate decision on disk. The engine trusts the machine-checkable
    # route in results/gate-decision.json, not the LLM's claim. status=PASS is
    # permitted ONLY when route=ACCEPT_PASS. Any other route (SEMANTIC_REVIEW,
    # CONTINUE, RCA) — or a missing/malformed decision — is status=CONTINUE and
    # routes to CODING(retry)/RCA. The Semantic Evaluator may block a PASS from
    # reaching REPORTING but can never create a PASS: feature_verdict is the
    # analyzer verdict copied through, never altered here.
    if cur == "SEMANTIC_EVALUATION":
        gate_out = _artifact_path("results/gate-decision.json")
        if not os.path.exists(gate_out) or os.path.getsize(gate_out) == 0:
            _fail("Cannot leave SEMANTIC_EVALUATION: results/gate-decision.json missing/empty.")
        # Fail closed on BOTH authoritative deterministic OUTPUT validators before any
        # routing: the Semantic Evaluator hard-invariants (validate_semantic_evaluator.py
        # over results/semantic-evaluation.json) AND the Confidence/Evidence/Semantic Gate
        # invariants (validate_confidence_evidence_semantic_gate.py over the gate decision).
        # A genuine semantic reject / RETRY_SEMANTIC / RCA route is a VALID output that
        # PASSES these validators (exit 0), so legitimate rejections are not regenerated.
        semantic_out = _artifact_path("results/semantic-evaluation.json")
        if not os.path.exists(semantic_out) or os.path.getsize(semantic_out) == 0:
            _fail("Cannot leave SEMANTIC_EVALUATION: results/semantic-evaluation.json missing/empty.")
        _enforce_output_gate(
            "SEMANTIC_EVALUATION", "validate_semantic_evaluator.py",
            ["--output", semantic_out, "--iteration", str(state.get("iteration"))])
        _enforce_output_gate(
            "SEMANTIC_EVALUATION", "validate_confidence_evidence_semantic_gate.py",
            ["--output", gate_out, "--iteration", str(state.get("iteration"))])
        try:
            with open(gate_out) as gf:
                g = json.load(gf)
        except Exception as e:  # noqa: BLE001
            _fail("gate-decision.json is not valid JSON: {}".format(e))
        g_route = g.get("route")
        if g_route not in ("ACCEPT_PASS", "RETRY_SEMANTIC", "SEMANTIC_REVIEW", "CONTINUE", "RCA"):
            _fail("Gate decision has invalid route '{}' (expected ACCEPT_PASS/RETRY_SEMANTIC/SEMANTIC_REVIEW/CONTINUE/RCA).".format(g_route))
        # The gate NEVER creates/flips a verdict: feature_verdict must equal analyzer_verdict.
        g_feat = g.get("feature_verdict")
        g_an = g.get("analyzer_verdict")
        if g_feat is not None and g_an is not None and g_feat != g_an:
            _fail("Gate decision inconsistent: feature_verdict='{}' != analyzer_verdict='{}' "
                  "(the Gate decides ACCEPTANCE, never the verdict).".format(g_feat, g_an))
        accept = (g_route == "ACCEPT_PASS")
        if (result["status"] == "PASS") != accept:
            _fail("SEMANTIC_EVALUATION envelope status='{}' contradicts the gate route '{}'. "
                  "Only route=ACCEPT_PASS may be PASS -> REPORTING; every other route "
                  "(RETRY_SEMANTIC -> re-validate (no N); SEMANTIC_REVIEW/CONTINUE/RCA -> RCA) is CONTINUE.".format(
                      result["status"], g_route))

    # Extra routing rule for the FIX_VALIDATION gate (deterministic Fix Gate):
    # the proposed envelope status MUST agree with the fix-validator decision on
    # disk. The engine trusts the machine-checkable APPROVED/REJECTED verdict,
    # not the LLM's claim. status=PASS is permitted ONLY when the fix-validator
    # file says status=APPROVED (and decision.status agrees). Any REJECTED or
    # missing verdict hard-stops the loop into TICKET. This is the SOLE gate that
    # may authorize an RCA-proposed fix to enter the retry loop.
    if cur == "FIX_VALIDATION":
        fix_out = _artifact_path("results/fix-validator-output.json")
        if not os.path.exists(fix_out) or os.path.getsize(fix_out) == 0:
            _fail("Cannot leave FIX_VALIDATION: results/fix-validator-output.json missing/empty.")
        # Fail closed on the authoritative deterministic Fix Gate validator before any
        # routing. Target iteration = FSM iteration + 1 (Issue 2 correction): the
        # fix-validator output is stamped with the NEXT attempt the fix enables (the
        # engine only increments iteration on FIX_VALIDATION -> CODING), so the OUTPUT
        # validator's iteration cross-check must use iteration + 1. A well-formed
        # REJECTED decision PASSES this validator (exit 0), so a legitimate rejection is
        # not regenerated — it hard-stops into TICKET exactly as before.
        _enforce_output_gate(
            "FIX_VALIDATION", "fix_validator.py",
            ["--output", fix_out, "--iteration", str(int(state.get("iteration")) + 1)])
        try:
            with open(fix_out) as ff:
                fv = json.load(ff)
        except Exception as e:  # noqa: BLE001
            _fail("fix-validator-output.json is not valid JSON: {}".format(e))
        fv_status = fv.get("status")
        fv_decision = (fv.get("decision") or {}).get("status")
        if fv_status not in ("APPROVED", "REJECTED"):
            _fail("Fix-validator output has invalid status '{}' (expected APPROVED/REJECTED).".format(fv_status))
        # Internal consistency of the fix-validator artifact itself.
        if fv_decision is not None and fv_decision != fv_status:
            _fail("Fix-validator output inconsistent: status='{}' but decision.status='{}'.".format(
                fv_status, fv_decision))
        approved = (fv_status == "APPROVED")
        # The envelope the LLM proposed must match the gate's routing status.
        if (result["status"] == "PASS") != approved:
            _fail("FIX_VALIDATION envelope status='{}' contradicts the Fix Gate decision "
                  "(fix-validator status='{}'). Only APPROVED may route to CODING "
                  "(apply the fix, iteration+1); REJECTED hard-stops into TICKET.".format(
                      result["status"], fv_status))

    # Extra routing rule for the ANALYZING gate (deterministic INPUT precondition):
    # the Analyzer verdict is only as trustworthy as the trace it read, so the
    # engine RE-RUNS the Analyzer INPUT gate from disk and enforces the result,
    # exactly as VERIFYING/SEMANTIC/FIX re-read their deterministic decisions. An
    # agent can no longer "narrate past" an INPUT_INVALID: if the INPUT gate is
    # not INPUT_VALID, the ONLY legal verdict is INCONCLUSIVE (status=CONTINUE).
    # The engine trusts the machine-checked INPUT verdict, never the LLM's claim.
    if cur == "ANALYZING":
        import subprocess as _sp
        an_input = _artifact_path("validation/test-analyzer-input.json")
        if not os.path.exists(an_input) or os.path.getsize(an_input) == 0:
            _fail("Cannot leave ANALYZING: validation/test-analyzer-input.json missing/empty "
                  "(regenerate it with generate_test_analyzer_input.py --scan-log and run the INPUT gate).")
        results_json = _artifact_path("results/results.json")
        try:
            with open(results_json) as rf:
                rj = json.load(rf)
        except Exception as e:  # noqa: BLE001
            _fail("results/results.json is not valid JSON: {}".format(e))
        verdict = rj.get("verdict")
        # Expected node id (for the correct-node check) comes from mission.env.
        # Expected node id (for the correct-node check) comes from the SHARED
        # resolver, not a first/last raw env read, so it is identical to the id
        # the analyzer-input generator stamped. The resolver already fails closed
        # at the PLANNING->CODING preflight; here we only read the resolved id.
        node_gnb_id = ""
        if _node_inventory is not None:
            try:
                node_gnb_id = _node_inventory.resolve_target_node(
                    os.path.join(MISSION_DIR, "mission.env")).get("gnb_id", "")
            except Exception:  # noqa: BLE001 - absence of id just omits the flag
                node_gnb_id = ""
        validator = os.path.join(
            os.path.dirname(WORKFLOW_DIR), "validation", "validate_test_analyzer.py")
        gate_cmd = [sys.executable, validator, "--mission-dir", MISSION_DIR,
                    "--input", an_input, "--iteration", str(state.get("iteration"))]
        if node_gnb_id:
            gate_cmd += ["--node-gnb-id", node_gnb_id]
        gate = _sp.run(gate_cmd, capture_output=True, text=True)
        input_valid = gate.returncode == 0
        # On an untrustworthy log (INPUT_INVALID) the ONLY honest verdict is
        # INCONCLUSIVE. A PASS or FAIL on an invalid input is rejected outright —
        # the Analyzer must not render a behavioural verdict it cannot support.
        if not input_valid and verdict != "INCONCLUSIVE":
            _fail("ANALYZING INPUT gate is INPUT_INVALID but results.json verdict='{}'. "
                  "On an untrustworthy/incomplete log the ONLY legal verdict is INCONCLUSIVE "
                  "(status=CONTINUE); the Analyzer may not narrate PASS/FAIL past a failed "
                  "INPUT gate. Fix the evidence (re-collection is the Coder's job) or render "
                  "INCONCLUSIVE.\n{}".format(verdict, (gate.stdout + gate.stderr).strip()))

    # Extra routing rule for the FEATURE_AUTHORING gate: a PASS envelope is
    # accepted ONLY when the deterministic Feature Author OUTPUT gate passes on
    # disk. The engine trusts the machine-checked verdict (structural + grounding
    # + round-trip), not the LLM's claim — mirroring the VERIFYING gate. A failing
    # gate with a PASS envelope is rejected; a STOP envelope is allowed through to
    # the STOP terminal (the author refused to invent an ungroundable section).
    if cur == "FEATURE_AUTHORING":
        import subprocess as _sp
        manifest = _artifact_path("validation/feature-extraction.json")
        if not os.path.exists(manifest) or os.path.getsize(manifest) == 0:
            _fail("Cannot leave FEATURE_AUTHORING: validation/feature-extraction.json missing/empty.")
        validator = os.path.join(
            os.path.dirname(WORKFLOW_DIR), "validation", "validate_feature_author.py")
        gate = _sp.run(
            [sys.executable, validator, "--mission-dir", MISSION_DIR,
             "--output", manifest, "--semantic"],
            capture_output=True, text=True,
        )
        # Gate exit codes: 0 = PASS, 1 = REJECT, 3 = NEEDS_REVIEW. Only a clean
        # PASS may route to PLANNING. NEEDS_REVIEW (e.g. an independent-model
        # UNSUPPORTED finding or a MEDIUM gap) is NOT a pass — the SSoT must be
        # corrected and re-gated, exactly like a REJECT for routing purposes.
        gate_pass = gate.returncode == 0
        if (result["status"] == "PASS") != gate_pass:
            verdict_word = {0: "PASS", 1: "REJECT", 3: "NEEDS_REVIEW"}.get(gate.returncode, "ERROR")
            _fail("FEATURE_AUTHORING envelope status='{}' contradicts the Feature Author "
                  "OUTPUT gate ({}, exit {}). Only a gate PASS may route to PLANNING; a gate "
                  "REJECT/NEEDS_REVIEW must not be reported as PASS.\n{}".format(
                      result["status"], verdict_word, gate.returncode, (gate.stdout + gate.stderr).strip()))

    # Extra routing rule for the PLANNING gate: the Planner OUTPUT gate is
    # re-run from disk here so a PASS/CONTINUE envelope cannot advance to CODING
    # unless the authoritative deterministic gate (validate_test_planner.py
    # --output) passes on the published results/test-plan.json. This mirrors the
    # FEATURE_AUTHORING gate: the engine trusts the machine-checked verdict, not
    # the LLM's claim. The SAME gate re-run enforces EVERY Planner OUTPUT check —
    # schema, step evidence, MO->check-create, snapshot/live, single-instance DN,
    # the sub-loop contracts, the Step-2 ownership/role checks, AND the Step-4
    # INDEPENDENT semantic evaluation (which reuses its input-bound result, so an
    # unchanged plan triggers NO duplicate model call, and whose advisory/
    # UNAVAILABLE findings stay non-blocking). A STOP envelope is allowed through
    # to the STOP terminal without gating (the planner declared inputs invalid /
    # §1.5 STOP). The gate's own env (SEMANTIC_EVAL_*) is inherited from this
    # process so the independent evaluator binds exactly as in the agent run.
    if cur == "PLANNING" and result["status"] != "STOP":
        import subprocess as _sp
        plan_out = _artifact_path("results/test-plan.json")
        if not os.path.exists(plan_out) or os.path.getsize(plan_out) == 0:
            _fail("Cannot leave PLANNING: results/test-plan.json missing/empty.")
        validator = os.path.join(
            os.path.dirname(WORKFLOW_DIR), "validation", "validate_test_planner.py")
        gate = _sp.run(
            [sys.executable, validator, "--mission-dir", MISSION_DIR,
             "--output", plan_out],
            capture_output=True, text=True,
        )
        # Exit 0 = PASS; non-zero = REJECT (a blocking deterministic OR semantic
        # failure). A PASS/CONTINUE envelope that contradicts a gate REJECT is
        # refused, even if the agent forged it.
        if gate.returncode != 0:
            _fail("PLANNING envelope status='{}' contradicts the Planner OUTPUT gate "
                  "(REJECT, exit {}). A blocking deterministic or independent-semantic "
                  "failure must prevent advancement to CODING.\n{}".format(
                      result["status"], gate.returncode, (gate.stdout + gate.stderr).strip()))

    # 3) Compute the next state deterministically.
    next_state = _compute_next_state(state, result)

    # 4) Verify the computed next state is an allowed transition.
    if next_state not in ALLOWED_TRANSITIONS.get(cur, []):
        _fail("Illegal transition {} -> {} (allowed: {}).".format(
            cur, next_state, ALLOWED_TRANSITIONS.get(cur, [])))

    # 5) Record and persist.
    state["agent_statuses"][cur] = result["status"]
    state["history"].append({
        "transition": state["transition_count"] + 1,
        "from": cur,
        "to": next_state,
        "status": result["status"],
        "iteration": state["iteration"],
        "agent": result["agent"],
        "artifacts": result["artifacts"],
        "at": _now(),
    })
    state["transition_count"] += 1

    # 6) Iteration accounting. An engineering iteration N starts ONLY when the
    # deterministic Fix Gate APPROVES a fix and loops back to CODING. The V5.0
    # semantic gate NO LONGER consumes an engineering iteration: semantic
    # evaluation is a VALIDATION layer, so a not-yet-positive semantic result
    # (UNAVAILABLE / review) RE-VALIDATES in place (SEMANTIC_EVALUATION self-loop)
    # bounded by the M validation-retry budget, and a genuine semantic REJECT
    # routes straight to RCA. Neither path touches N.
    if next_state == "CODING" and cur == "FIX_VALIDATION":
        state["iteration"] += 1
        if state["iteration"] > state["max_iterations"]:
            # Safety net; _compute_next_state already prevents this.
            next_state = "TICKET"
            state["current_state"] = next_state  # keep state consistent with the override

    # 6b) Semantic validation-retry accounting (M budget, NOT N). A semantic
    # self-loop consumes one validation retry; it never consumes an engineering
    # iteration. Reset the counter whenever we leave SEMANTIC_EVALUATION so each
    # fresh entry (from VERIFYING) starts with the full M budget.
    if cur == "SEMANTIC_EVALUATION" and next_state == "SEMANTIC_EVALUATION":
        state["semantic_retry"] = state.get("semantic_retry", 0) + 1
    elif next_state != "SEMANTIC_EVALUATION":
        state["semantic_retry"] = 0

    # 6d) Stage-2 WP-A: snapshot the PLANNING-approved authorization scope as the
    # engine-owned baseline whenever the engine ADMITS entry into CODING — from
    # PLANNING (first attempt) or from FIX_VALIDATION (an approved new iteration,
    # whose plan + allowed_mos were re-derived). This is the ONLY authorized point
    # the baseline is (re)written; the CODING-exit check compares the live
    # allowed_mos.json against it. Feature-independent (hashes bytes only).
    if next_state == "CODING" and cur in ("PLANNING", "FIX_VALIDATION"):
        _snapshot_allowed_mos_baseline(state)

    # 6c) Feature-correction accounting (A). A FEATURE_MD root cause routes RCA
    # back to FEATURE_AUTHORING for a re-run: the single source of truth was
    # wrong, so re-author it, re-plan, re-code. A confirmed feature.md correction
    # is now treated like an engineering fix — it CONSUMES the shared engineering
    # budget N (MAX_ITERATIONS) exactly once here, the sole admission point of a
    # feature-corrected attempt (the subsequent FEATURE_AUTHORING -> PLANNING ->
    # CODING -> ANALYZING flow does NOT pass through FIX_VALIDATION, so §6 does
    # not double-count it; N is incremented again only when a later approved
    # coding fix loops FIX_VALIDATION -> CODING). On the transition we
    # (1) increment N (never reset it), (2) keep the legacy reauthor_reruns
    # counter updated for observability/backward compatibility only — it is NO
    # LONGER read for any routing decision — and (3) INVALIDATE every artifact
    # derived from the old feature.md so the new SSoT cannot collide with stale
    # downstream state (_invalidate_derived_artifacts is unchanged).
    if cur == "RCA" and next_state == "FEATURE_AUTHORING":
        state["iteration"] += 1
        state["reauthor_reruns"] = state.get("reauthor_reruns", 0) + 1  # legacy/observability only
        _invalidate_derived_artifacts()
        if state["iteration"] > state["max_iterations"]:
            # Safety net; _compute_next_state already prevents this (it < max_it
            # gates the FEATURE_AUTHORING route). Mirror the §6 Fix-path guard so
            # the shared budget is never exceeded even on an unexpected state.
            next_state = "TICKET"
            state["current_state"] = next_state  # keep state consistent with the override

    # 6d) Evidence-recovery re-execution accounting (B). A RECOVERABLE missing/
    # incomplete execution-evidence problem routes RCA directly back to CODING to
    # re-execute and re-collect. Like the FEATURE_MD re-run, this is treated as an
    # engineering attempt: it CONSUMES the shared engineering budget N exactly once
    # here (the sole admission point of an evidence-recovery attempt — the
    # subsequent CODING -> ANALYZING flow does NOT pass through FIX_VALIDATION, so
    # §6 does not double-count it). This is the ONLY place RCA may increment N for a
    # re-execution; the Fix path (§6) still owns FIX_VALIDATION -> CODING.
    if cur == "RCA" and next_state == "CODING":
        state["iteration"] += 1
        if state["iteration"] > state["max_iterations"]:
            # Safety net; _compute_next_state already prevents this (it < max_it
            # gates the CODING re-execution route). Mirror the §6/§6c guards.
            next_state = "TICKET"
            state["current_state"] = next_state

    # 6e) Evidence-recovery LINEAGE marker. #2 (analyzer PASS the Verifier could
    # not confirm RELIABLE) and #5 (INCONCLUSIVE) are UNACCEPTED / INSUFFICIENT
    # EVIDENCE, never a feature FAIL. When such a case leaves VERIFYING — whether
    # it enters RCA (budget remains) or goes straight to STOP (budget exhausted) —
    # we stamp the run so that, no matter how the lineage later terminates (STOP on
    # exhaustion, or TICKET after an unrecoverable RCA), _derive_verdict can keep
    # the terminal verdict INCONCLUSIVE rather than mis-reading it as FAIL
    # (requirement #3). The marker is CLEARED the moment a genuine analyzer FAIL
    # leaves VERIFYING (real evidence of a feature failure now exists), so the
    # normal FAIL path is preserved when a true failure is established. It is
    # advisory only — it never creates a PASS and never blocks a transition.
    if cur == "VERIFYING" and next_state in ("RCA", "STOP"):
        if _read_verifier_pass_not_accepted() or _read_verifier_inconclusive():
            state["evidence_recovery_lineage"] = True
        else:
            # A genuine analyzer FAIL leaving VERIFYING clears the marker: the FAIL
            # path must apply from here on.
            state["evidence_recovery_lineage"] = False

    # 7) Terminal handling.
    state["current_state"] = next_state
    if next_state in TERMINAL_STATES:
        state["terminated"] = True
        # Derive verdict from the path actually taken.
        state["verdict"] = _derive_verdict(state)

    _save_state(state)
    _checkpoint(state)

    _ok("ADVANCE ok: {} --[{}]--> {} (iteration {}/{})".format(
        cur, result["status"], next_state, state["iteration"], state["max_iterations"]))
    _print_next(state)


def _derive_verdict(state):
    statuses = state["agent_statuses"]
    # PASS is owned by the VERIFYING gate (analyzer PASS confirmed RELIABLE),
    # then INDEPENDENTLY ACCEPTED by the V5.0 SEMANTIC_EVALUATION gate
    # (route=ACCEPT_PASS), and finally confirmed by a passing REPORTING step. A
    # VERIFYING PASS that the semantic gate did NOT accept never reaches REPORTING
    # (it loops to CODING or routes to RCA/TICKET), so VERIFYING==PASS alone is no
    # longer sufficient — REPORTING is the authoritative accepted-PASS signal.
    if statuses.get("REPORTING") == "PASS":
        return "PASS"
    # A rejected/unaccepted Analyzer PASS terminates at STOP from VERIFYING or
    # SEMANTIC_EVALUATION (the Verifier could not confirm it RELIABLE, or the semantic
    # layer could not ACCEPT it after permitted retries). This is UNACCEPTED EVIDENCE,
    # NOT a feature failure: the verdict must be INCONCLUSIVE, never FAIL. It is
    # identified by the engine ending in STOP with a VERIFYING/SEMANTIC_EVALUATION
    # CONTINUE status and NO failure-path status recorded (no TICKET/RCA/FIX_VALIDATION).
    # Checked BEFORE the FAIL branches so an unaccepted PASS can never be read as FAIL.
    if (state.get("current_state") == "STOP"
            and (statuses.get("VERIFYING") == "CONTINUE"
                 or statuses.get("SEMANTIC_EVALUATION") == "CONTINUE")
            and "TICKET" not in statuses
            and statuses.get("RCA") != "STOP"
            and statuses.get("FIX_VALIDATION") != "STOP"):
        return "INCONCLUSIVE"
    # Evidence-recovery lineage (#2 PASS-not-RELIABLE / #5 INCONCLUSIVE). When the
    # run was stamped as an unaccepted/insufficient-evidence lineage (§6e) and NO
    # genuine feature failure was ever established (the marker would have been
    # cleared on a later verified analyzer FAIL), the terminal outcome is
    # INCONCLUSIVE even if it reached TICKET after an unrecoverable/exhausted RCA.
    # Missing evidence must NOT become a feature FAIL (requirement #3). This is
    # checked BEFORE the FAIL branches; it does NOT fire once the marker is cleared
    # (a real FAIL was verified), so the normal FAIL path is fully preserved. A
    # confirmed FEATURE_BUG RCA (RCA==STOP with a feature-bug report) is a genuine
    # failure, not an evidence gap, so it is excluded here and falls through to FAIL.
    if (state.get("evidence_recovery_lineage") is True
            and statuses.get("RCA") != "STOP"
            and statuses.get("FIX_VALIDATION") != "STOP"):
        return "INCONCLUSIVE"
    if "TICKET" in statuses or statuses.get("RCA") == "STOP":
        return "FAIL"
    # A deterministic Fix Gate rejection hard-stops the loop and tickets the
    # rejection: that is a FAIL (the test failed and the proposed fix was not
    # safe to apply), not an inconclusive outcome.
    if state.get("agent_statuses", {}).get("FIX_VALIDATION") == "STOP":
        return "FAIL"
    if (statuses.get("FEATURE_AUTHORING") == "STOP"
            or statuses.get("PLANNING") == "STOP"
            or statuses.get("CODING") == "STOP"):
        return "STOP"
    return "INCONCLUSIVE"


def cmd_gate(args):
    """Evaluate the reliability gate.

    Overall reliability is a GATE, not an average. Each dimension is tracked
    independently and ALL must be satisfied for an overall-PASS.
    """
    state = _load_state()
    rel = state.get("reliability", {})

    # Dimensions are derived deterministically from recorded agent statuses and
    # artifact presence. (Independent dimensions -> gate.)
    statuses = state["agent_statuses"]

    dims = {}
    # Workflow integrity: every transition taken was legal (true by construction,
    # since illegal transitions are rejected before persistence).
    dims["workflow_integrity"] = "PASS" if state["history"] else "UNKNOWN"
    # Execution integrity: coder completed and analyzer ran.
    dims["execution_integrity"] = (
        "PASS" if statuses.get("CODING") in ("CONTINUE", "PASS") and "ANALYZING" in statuses
        else "FAIL"
    )
    # Evidence completeness: results.json exists and is non-empty.
    rj = _artifact_path("results/results.json")
    dims["evidence_completeness"] = (
        "PASS" if os.path.exists(rj) and os.path.getsize(rj) > 0 else "FAIL"
    )
    # Analysis reliability: analyzer produced a terminal verdict AND the
    # deterministic Verifier gate was run for it (the Analyzer's conclusion was
    # independently checked, not merely asserted).
    dims["analysis_reliability"] = (
        "PASS" if statuses.get("ANALYZING") in ("PASS", "CONTINUE") and "VERIFYING" in statuses
        else "UNKNOWN"
    )
    # Contract verification: the Verifier confirmed the Analyzer's conclusion is
    # sufficiently supported by the test contract + cited evidence. This dimension
    # is owned by the deterministic reliability verdict on disk, NOT by mere plan
    # presence: it is PASS only when the verifier found the result RELIABLE (and
    # a test plan exists). UNRELIABLE / INCONCLUSIVE / missing -> not PASS.
    tp = _artifact_path("results/test-plan.json")
    vo = _artifact_path("results/test-verifier-output.json")
    plan_ok = os.path.exists(tp) and os.path.getsize(tp) > 0
    reliable = False
    if os.path.exists(vo) and os.path.getsize(vo) > 0:
        try:
            with open(vo) as vf:
                reliable = json.load(vf).get("verification_status") == "RELIABLE"
        except Exception:  # noqa: BLE001
            reliable = False
    dims["contract_verification"] = "PASS" if (plan_ok and reliable) else "UNKNOWN"

    rel.update(dims)
    state["reliability"] = rel
    _save_state(state)

    overall = "PASS" if all(v == "PASS" for v in dims.values()) else "NOT_PASS"
    print(json.dumps({"overall_reliability": overall, "dimensions": dims}, indent=2))
    if overall != "PASS":
        sys.exit(1)


def cmd_resume(args):
    state = _load_state()
    print("RESUME from last valid checkpoint:")
    _print_next(state)


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description="Deterministic workflow FSM control plane")
    p.add_argument(
        "--mission-dir",
        default=None,
        help="Mission directory where state/, results/ and the AgentResult "
             "envelope live. Overrides the MISSION_DIR env var. If neither is "
             "set, defaults to the parent of this engine's directory (legacy "
             "in-mission layout).",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("init")
    pi.add_argument("--max-iterations", type=int, required=True)
    pi.add_argument("--workflow-id", default="PMM_Test2")
    pi.add_argument("--max-validation-retries", type=int, default=5,
                    help="M: semantic/validation retry budget (TOTAL attempts = initial + retries; does NOT consume an engineering iteration N).")
    pi.add_argument("--max-reauthor-reruns", type=int, default=1,
                    help="Max full SSoT re-runs (RCA FEATURE_MD -> FEATURE_AUTHORING). Its OWN "
                         "budget: NOT an engineering iteration N and NOT a validation retry M.")
    pi.set_defaults(func=cmd_init)

    pc = sub.add_parser("current")
    pc.set_defaults(func=cmd_current)

    pa = sub.add_parser("advance")
    pa.add_argument("--from", dest="from_state", required=True)
    pa.add_argument("--result", required=True,
                    help="path (relative to mission dir) to AgentResult envelope JSON")
    pa.set_defaults(func=cmd_advance)

    pg = sub.add_parser("gate")
    pg.set_defaults(func=cmd_gate)

    pr = sub.add_parser("resume")
    pr.set_defaults(func=cmd_resume)

    ps = sub.add_parser(
        "stamp-metrics",
        help="F2: stamp the live workflow identity (workflow_id/started_at) into "
             "results/metrics.json from the persisted state. Idempotent; only "
             "those two fields are touched.")
    ps.set_defaults(func=cmd_stamp_metrics)

    args = p.parse_args()
    _resolve_paths(args.mission_dir)
    args.func(args)


if __name__ == "__main__":
    main()
