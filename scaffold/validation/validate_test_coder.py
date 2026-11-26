#!/usr/bin/env python3
"""
Test Coder input/output validator.

Purpose
-------
The Test Coder is the FIRST agent that can actually modify the live environment, so it needs
very strong input validation and evidence-based output validation.

  INPUT gate (run BEFORE the coder touches the environment):
    - test plan exists, readable, non-empty, schema-valid (test-planner-output-schema.json)
    - plan belongs to the CURRENT iteration
    - required steps exist in the plan
    - required MOs identified and syntactically valid
    - required environment variables exist ($MOSHELL_HOST/$MOSHELL_USER/$MOSHELL_PASSWORD/
      $RDT_HOST/$RDT_USER/$RDT_PASSWORD/$NODE_IP) -- presence probed live with --check-env
    - environment reachable: moshell + rdt connection, node reachable, UE available,
      live MO state readable, required cell available
    -> emits INPUT_VALID or INPUT_INVALID(reason)

  OUTPUT gate (run AFTER the coder finishes an iteration):
    - strict JSON-schema structural validation (types, arrays, no unexpected fields, enums)
    - semantic / ENGINEERING validation:
        * every planned step has an execution status         (Planned Step -> Executed?)
        * every executed step has evidence that actually exists (Executed -> Evidence exists?)
        * every environment modification has before AND after state
        * at least one log file was actually generated (and exists on disk if reachable)
        * every artifact path exists on disk
        * iteration matches
    -> emits PASS or a list of violations

Design notes
------------
- Uses `jsonschema` (present in this environment). Mirrors validate_test_planner.py.
- --check-env probes the real environment variables for presence (never prints secret values).
  Live connectivity probing (moshell/rdt/node/UE) is asserted in the input instance because it
  requires network access from the execution host; --check-env still cross-checks the env vars.
- On failure the recommended controller behavior is: for INPUT_INVALID -> STOP (do not modify
  the environment); for output REJECT -> retry the coder with the returned violation list, up to
  N times, else STOP.

Usage
-----
  python3 validate_test_coder.py --input  test-coder-input.json [--iteration 1] [--check-env]
  python3 validate_test_coder.py --output <coder_output.json> [--iteration 1]

Exit codes: 0 = all requested validations passed, 1 = at least one failed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    print("ERROR: jsonschema is required (pip install jsonschema).", file=sys.stderr)
    sys.exit(2)

HERE = Path(__file__).resolve().parent
# Base directory that relative paths (plan, logs, artifacts) resolve against.
# Legacy in-mission layout: default HERE.parent. Shared-scaffold layout: the
# caller MUST pass --mission-dir "$MISSION_DIR" (as with fsm.py). Default kept
# for backward compatibility.
MISSION_DIR = HERE.parent
INPUT_SCHEMA = HERE / "test-coder-input-schema.json"
OUTPUT_SCHEMA = HERE / "test-coder-output-schema.json"
PLAN_SCHEMA = HERE / "test-planner-output-schema.json"

REQUIRED_ENV_VARS = [
    "MOSHELL_HOST",
    "MOSHELL_USER",
    "MOSHELL_PASSWORD",
    "RDT_HOST",
    "RDT_USER",
    "RDT_PASSWORD",
    "NODE_IP",
]


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _schema_errors(instance: dict, schema_path: Path) -> list[str]:
    schema = _load_json(schema_path)
    validator = Draft202012Validator(schema)
    out = []
    for err in sorted(validator.iter_errors(instance), key=lambda e: list(e.path)):
        loc = "/".join(str(p) for p in err.path) or "<root>"
        out.append(f"[schema] {loc}: {err.message}")
    return out


def _resolve(rel: str) -> Path:
    p = Path(rel)
    if p.is_absolute():
        return p
    return (MISSION_DIR / rel).resolve()


def _authoritative_plan(mission_dir: Path, iteration: int | None) -> tuple[dict | None, str | None]:
    """Resolve the authoritative execution plan for the CURRENT iteration.

    Default is results/test-plan.json (the plan the Coder INPUT gate already binds
    to this iteration). results/active_plan.json's embedded plan is used ONLY when
    it is provably FRESH for this iteration, established with EXISTING artifacts and
    NO new field:
      (a) active_plan.json is readable and embeds a plan under 'plan';
      (b) its plan.test_plan_id equals test-plan.json's test_plan_id (same lineage);
      (c) its revision > 1 (a deviation was committed), AND the deviation that
          produced it (last_deviation_id) maps to a results/deviation_history.jsonl
          record whose iteration == the current iteration. A revision>1 whose
          deviation belongs to a PRIOR iteration is STALE and is NOT used.
    On any ambiguity or unreadability of the active plan we fall back to
    test-plan.json. The step-ID universe is identical between the two (a deviation
    never creates a new step_id), so this choice never changes which steps must be
    covered; it only governs whether a step's deviation_overrides reflect a genuine
    CURRENT-iteration deviation. Feature-independent (no MO/cell/counter logic).

    Returns one of:
      (plan_dict, None)          authoritative plan resolved;
      (None, None)               NO plan artifact exists at all -> coverage is
                                 SKIPPED. In the real pipeline this is impossible:
                                 the FSM makes results/test-plan.json AND
                                 results/active_plan.json PLANNING-required artifacts
                                 and CODING is only reachable from PLANNING, so a
                                 plan always exists at CODING exit. Treating a total
                                 absence as 'skip' (not REJECT) avoids breaking
                                 standalone/unit use of this validator without
                                 weakening the production guarantee.
      (None, reason)             a plan artifact is PRESENT but unreadable/corrupt
                                 -> fail closed (REJECT); the caller records it.
                                 A tamper/corruption of the plan during CODING must
                                 not silently disable coverage."""
    tp_path = mission_dir / "results" / "test-plan.json"
    ap_path = mission_dir / "results" / "active_plan.json"
    tp_present = tp_path.exists() and tp_path.stat().st_size > 0
    ap_present = ap_path.exists() and ap_path.stat().st_size > 0

    # No plan artifact at all: not this validator's job to invent one; the FSM
    # PLANNING required-artifact gate guarantees presence before CODING in production.
    if not tp_present and not ap_present:
        return None, None

    base_plan: dict | None = None
    base_id = None
    base_unreadable = False
    if tp_present:
        try:
            base_plan = _load_json(tp_path)
            base_id = base_plan.get("test_plan_id")
        except (OSError, json.JSONDecodeError):
            base_unreadable = True

    if ap_present:
        try:
            active = _load_json(ap_path)
        except (OSError, json.JSONDecodeError):
            active = None
        if isinstance(active, dict):
            embedded = active.get("plan")
            revision = active.get("revision")
            if (isinstance(embedded, dict)
                    and isinstance(revision, int) and revision > 1
                    and (base_id is None or embedded.get("test_plan_id") == base_id)
                    and _deviation_is_current_iteration(mission_dir, active.get("last_deviation_id"), iteration)):
                return embedded, None

    if base_plan is not None:
        return base_plan, None
    if base_unreadable:
        return None, ("results/test-plan.json is present but unreadable/corrupt; the "
                      "authoritative plan is required to verify execution coverage")
    # active_plan present but not usable as authoritative and no base plan readable.
    return None, ("no readable authoritative plan (results/test-plan.json absent, "
                  "results/active_plan.json not usable); cannot verify execution coverage")


def _deviation_is_current_iteration(mission_dir: Path, deviation_id, iteration: int | None) -> bool:
    """True iff `deviation_id` resolves to a results/deviation_history.jsonl record
    whose iteration == `iteration`. Fails closed (False) on any missing id / missing
    or unreadable history / iteration mismatch, so a stale prior-iteration revision
    is never treated as fresh. When `iteration` is None (not supplied) we cannot
    prove freshness and return False (conservative -> fall back to test-plan.json)."""
    if not deviation_id or iteration is None:
        return False
    hp = mission_dir / "results" / "deviation_history.jsonl"
    if not hp.exists():
        return False
    try:
        for line in hp.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("deviation_id") == deviation_id:
                return rec.get("iteration") == iteration
    except OSError:
        return False
    return False


def _plan_step_coverage_violations(data: dict, plan: dict | None,
                                   plan_error: str | None) -> list[str]:
    """Verify every required step in the AUTHORITATIVE plan has a recorded disposition
    in the Coder's execution.steps[], using ONLY existing fields (step_id,
    execution_status, evidence_ref) and the existing execution_evidence[] structure.

    Rules (feature-independent; no MO/cell/counter/command logic):
      * The authoritative plan must be readable (else a single fail-closed violation).
      * Every plan test_steps[].step_id MUST appear in execution.steps[] with a
        disposition -> an ABSENT step is a silent omission (REJECT). This is the core
        Stage-1 gap: a required step the Coder simply never ran/recorded.
      * SUCCESS / FAILED keep the EXISTING engineering rules already enforced in
        validate_output (executed=true + resolving evidence_ref); they are NOT
        re-checked here. A genuine FAILED step with evidence remains reportable.
      * A SKIPPED step MUST carry a resolving evidence_ref that points to an
        execution_evidence[] entry FOR THE SAME step_id (reusing the existing
        evidence structure) — i.e. the skip is an EVIDENCED decision (e.g. a trusted
        read-back showed the step's precondition already held), not a silent drop.
        A missing/dangling evidence_ref on a SKIPPED step is a REJECT.

    IMPORTANT (documented limitation, per approved design): a resolving evidence_ref
    on a SKIPPED step proves the skip was an EVIDENCED decision; it does NOT prove the
    skip was SEMANTICALLY justified (that the evidence's meaning authorizes not doing
    the step). Semantic skip-consequence correctness is enforced DOWNSTREAM and
    independently by the Analyzer (mandatory pass-criterion satisfied + evidenced),
    the Verifier (RELIABLE requires every plan pass criterion VERIFIED; a failed
    mandatory claim forces UNRELIABLE), and the Semantic Evaluator (unsupported
    mandatory claim -> reject). This check is a BOUNDED early catch for omission and
    unevidenced skips, NOT a semantic skip-justification engine. A SKIPPED disposition
    is NOT treated as evidence of an unauthorized deviation; actual plan deviations
    keep their existing authorization (the deviation gate + plan-integrity), which is
    untouched here."""
    out: list[str] = []
    if plan is None:
        # (None, None) => no plan artifact exists at all: coverage is SKIPPED (the
        # FSM PLANNING required-artifact gate guarantees a plan before CODING in
        # production; a total absence only happens in standalone/unit use and must
        # not break it). (None, reason) => a plan is PRESENT but unreadable/corrupt:
        # fail closed with the reason (a tamper must not silently disable coverage).
        if plan_error:
            out.append(f"[coverage] {plan_error}")
        return out

    plan_steps = plan.get("test_steps") or []
    plan_ids = [s.get("step_id") for s in plan_steps
                if isinstance(s, dict) and s.get("step_id")]

    execution = data.get("execution", {}) or {}
    coder_steps = {s.get("step_id"): s for s in (execution.get("steps") or [])
                   if isinstance(s, dict) and s.get("step_id")}
    evidence = data.get("execution_evidence", []) or []
    # Map evidence id -> its step_id so a SKIPPED step's evidence_ref can be checked
    # to resolve AND to belong to the SAME step (existing fields only).
    evidence_step_by_id = {e.get("id"): e.get("step_id")
                           for e in evidence if isinstance(e, dict) and e.get("id")}

    for pid in plan_ids:
        s = coder_steps.get(pid)
        if s is None:
            out.append(
                f"[coverage] authoritative plan step '{pid}' has NO disposition in "
                "execution.steps[] (required plan step not executed/recorded — silent omission)"
            )
            continue
        status = s.get("execution_status")
        if status == "SKIPPED":
            ref = s.get("evidence_ref")
            if not ref or ref not in evidence_step_by_id:
                out.append(
                    f"[coverage] plan step '{pid}' is SKIPPED but its evidence_ref "
                    f"'{ref}' does not resolve to an execution_evidence[] entry "
                    "(a skip must be an evidenced decision, not a silent drop)"
                )
            elif evidence_step_by_id.get(ref) != pid:
                out.append(
                    f"[coverage] plan step '{pid}' is SKIPPED but its evidence_ref "
                    f"'{ref}' belongs to step '{evidence_step_by_id.get(ref)}', not "
                    f"step '{pid}' (skip evidence must be associated with the same step)"
                )
        # SUCCESS / FAILED dispositions are covered by validate_output's existing
        # executed->evidence rules; not duplicated here.
    return out


def _read_env(mission_dir: Path) -> dict:
    """Minimal mission.env reader (presence of THROUGHPUT_KNOWLEDGE / LOG_PROFILE
    only; never prints or returns secrets). Returns {} when absent/unreadable."""
    env: dict = {}
    envp = mission_dir / "mission.env"
    if not envp.exists():
        return env
    try:
        for line in envp.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, _, v = s.partition("=")
            env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        return {}
    return env


def _throughput_mission(mission_dir: Path) -> bool:
    """Return True when this mission's REQUIREMENT inventory expresses a PM-counter
    throughput measurement intent (the single, metadata-driven signal — NOT the
    presence of a results/pm_samples/ directory, so a missing/empty dir can never
    make the obligation disappear). Reuses the shared, fail-closed intent detector
    (throughput_knowledge.detect_requirement). Feature-independent.

    Fail-safe: if the detector or inventory is unavailable we return False (no new
    obligation is imposed) EXCEPT when the detector raises a hard override error,
    which is surfaced to the caller as a real violation elsewhere; here a missing
    inventory simply yields no throughput obligation."""
    try:
        import throughput_knowledge as TK  # local to validation dir (on sys.path via HERE)
    except ImportError:
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        try:
            import throughput_knowledge as TK  # noqa: F811
        except ImportError:
            return False
    env = _read_env(mission_dir)
    try:
        det = TK.detect_requirement(
            mission_dir / "validation" / "feature-requirements.json",
            explicit_override=env.get("THROUGHPUT_KNOWLEDGE"),
            log_profile=env.get("LOG_PROFILE"),
        )
    except TK.ThroughputKnowledgeError:
        # A hard override error (e.g. unknown id) is a mission-config problem the
        # throughput-knowledge gate owns; do not double-report it here. Treat as
        # "not a throughput obligation for the traffic_window purpose".
        return False
    return bool(det.get("required"))


def _traffic_window_violations(data: dict, throughput_required: bool) -> list[str]:
    """Enforce the traffic_window contract.

    - Non-throughput missions: no obligation. If absent -> no violation. If present
      it is still structurally type-checked by the schema (numbers), and we apply
      the ordering/finiteness check so a present-but-garbage window is caught, but
      we never REQUIRE it.
    - Throughput missions: traffic_window is REQUIRED and must carry numeric, finite
      start_epoch and end_epoch with start_epoch < end_epoch. These are the actual
      observed traffic epochs the Analyzer aligns PM samples to.
    """
    import math

    out: list[str] = []
    tw = data.get("traffic_window")

    if tw is None:
        if throughput_required:
            out.append(
                "[semantic] traffic_window is required for a PM-counter throughput mission "
                "(record the ACTUAL observed traffic {start_epoch,end_epoch} so the Analyzer "
                "can traffic-align the PM-counter throughput; prose epochs in notes are not read)"
            )
        return out

    if not isinstance(tw, dict):
        out.append("[semantic] traffic_window must be an object with numeric start_epoch/end_epoch")
        return out

    s = tw.get("start_epoch")
    e = tw.get("end_epoch")
    s_ok = isinstance(s, (int, float)) and not isinstance(s, bool) and math.isfinite(float(s))
    e_ok = isinstance(e, (int, float)) and not isinstance(e, bool) and math.isfinite(float(e))
    if not s_ok:
        out.append("[semantic] traffic_window.start_epoch must be a finite number (observed epoch seconds)")
    if not e_ok:
        out.append("[semantic] traffic_window.end_epoch must be a finite number (observed epoch seconds)")
    if s_ok and e_ok and not (float(s) < float(e)):
        out.append(
            f"[semantic] traffic_window must satisfy start_epoch < end_epoch "
            f"(got start_epoch={s}, end_epoch={e})"
        )
    return out


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path, iteration: int | None, check_env: bool) -> tuple[str, list[str]]:
    """Return ("INPUT_VALID", []) or ("INPUT_INVALID", [reasons...])."""
    data = _load_json(input_path)
    errors = _schema_errors(data, INPUT_SCHEMA)

    # --- Test plan: real filesystem + schema-valid + current iteration ---
    plan = data.get("test_plan", {}) or {}
    plan_rel = plan.get("path")
    plan_data = None
    if not plan_rel:
        errors.append("[input] test_plan.path missing -> cannot validate plan")
    else:
        resolved = _resolve(plan_rel)
        if not resolved.exists():
            errors.append(f"[input] test_plan does not exist on disk -> {plan_rel}")
        elif not os.access(resolved, os.R_OK):
            errors.append(f"[input] test_plan not readable -> {plan_rel}")
        elif resolved.stat().st_size == 0:
            errors.append(f"[input] test_plan is empty -> {plan_rel}")
        else:
            try:
                plan_data = _load_json(resolved)
            except json.JSONDecodeError as exc:
                errors.append(f"[input] test_plan is not valid JSON -> {exc}")
            if plan_data is not None:
                plan_schema_errs = _schema_errors(plan_data, PLAN_SCHEMA)
                for e in plan_schema_errs:
                    errors.append(f"[input] test_plan schema-invalid: {e}")

    # current iteration check
    cur_iter = iteration if iteration is not None else data.get("iteration")
    if cur_iter is not None:
        declared = plan.get("iteration")
        if declared is not None and declared != cur_iter:
            errors.append(
                f"[input] test_plan iteration {declared} != current iteration {cur_iter} "
                "(plan is not from the current iteration)"
            )
        if data.get("iteration") is not None and data.get("iteration") != cur_iter:
            errors.append(
                f"[input] declared iteration {data.get('iteration')} != current iteration {cur_iter}"
            )

    # --- Required steps exist in the plan ---
    plan_step_ids = set()
    if plan_data is not None:
        plan_step_ids = {s.get("step_id") for s in plan_data.get("test_steps", []) or [] if isinstance(s, dict)}
    for i, req in enumerate(data.get("required_steps", []) or []):
        sid = req.get("step_id")
        if plan_data is not None and sid not in plan_step_ids:
            errors.append(f"[input] required_steps[{i}] step '{sid}' not present in test plan test_steps")

    # --- Required MOs: identified in the plan's mo_dependencies (if plan readable) ---
    if plan_data is not None:
        plan_mo_names = {m.get("mo_name") for m in plan_data.get("mo_dependencies", []) or [] if isinstance(m, dict)}
        for i, mo in enumerate(data.get("required_mos", []) or []):
            name = mo.get("mo_name")
            if name not in plan_mo_names:
                errors.append(
                    f"[input] required_mos[{i}] '{name}' not found in test plan mo_dependencies "
                    "(MO must be identified by the plan, not invented)"
                )

    # --- Environment variables presence ---
    env_block = data.get("environment_variables", {}) or {}
    for var in REQUIRED_ENV_VARS:
        node = env_block.get(var)
        if not isinstance(node, dict):
            errors.append(f"[input] environment_variables.{var} missing")
            continue
        if node.get("set") is not True or node.get("non_empty") is not True:
            errors.append(f"[input] environment_variables.{var} not set / empty")
        if check_env:
            live = os.environ.get(var)
            if live is None or live.strip() == "":
                errors.append(f"[input] env var ${var} is not set / empty in the live environment")

    # --- Environment probe: everything must be reachable BEFORE changes ---
    probe = data.get("environment_probe", {}) or {}
    probe_flags = [
        "moshell_connection",
        "rdt_connection",
        "node_reachable",
        "ue_available",
        "live_mo_state_available",
        "required_cell_available",
    ]
    for flag in probe_flags:
        if probe.get(flag) is not True:
            errors.append(f"[input] environment_probe.{flag} is not true -> coder must NOT modify the environment")
    # aggregate flag must be consistent with the individual probes
    if probe.get("environment_valid") is True and any(probe.get(f) is not True for f in probe_flags):
        errors.append("[input] environment_probe.environment_valid=true but at least one probe is false (inconsistent)")

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def validate_output(output_path: Path, iteration: int | None) -> tuple[str, list[str]]:
    """Return ("PASS", []) or ("REJECT", [violations...])."""
    data = _load_json(output_path)
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    execution = data.get("execution", {}) or {}
    steps = execution.get("steps", []) or []
    evidence = data.get("execution_evidence", []) or []
    evidence_ids = {e.get("id") for e in evidence if isinstance(e, dict)}

    # iteration match
    cur_iter = iteration if iteration is not None else data.get("iteration")
    if cur_iter is not None and data.get("iteration") != cur_iter:
        errors.append(f"[semantic] output iteration {data.get('iteration')} != current iteration {cur_iter}")

    # steps_executed consistency
    executed_count = sum(1 for s in steps if isinstance(s, dict) and s.get("executed") is True)
    declared = execution.get("steps_executed")
    if declared is not None and declared != executed_count:
        errors.append(
            f"[semantic] execution.steps_executed={declared} but {executed_count} steps have executed=true"
        )

    # 1 + 2. ENGINEERING validation: Planned Step -> Executed? -> Evidence exists?
    for s in steps:
        if not isinstance(s, dict):
            continue
        sid = s.get("step_id", "?")
        if s.get("planned") is not True:
            errors.append(f"[semantic] step {sid}: not marked planned (coder must not invent steps)")
        if "execution_status" not in s:
            errors.append(f"[semantic] step {sid}: missing execution_status (every planned step needs one)")
        # Evidence must exist for anything that actually ran.
        if s.get("executed") is True:
            ref = s.get("evidence_ref")
            if not ref or ref not in evidence_ids:
                errors.append(
                    f"[semantic] step {sid}: executed=true but evidence_ref '{ref}' has no matching "
                    "execution_evidence[] entry (no execution confidence)"
                )
        # A SUCCESS status with executed=false is contradictory.
        if s.get("execution_status") == "SUCCESS" and s.get("executed") is not True:
            errors.append(f"[semantic] step {sid}: execution_status=SUCCESS but executed is not true")

    # Evidence entries must reference a real command + output and a known step.
    plan_step_ids = {s.get("step_id") for s in steps if isinstance(s, dict)}
    for i, e in enumerate(evidence):
        if not isinstance(e, dict):
            continue
        if e.get("step_id") not in plan_step_ids:
            errors.append(f"[semantic] execution_evidence[{i}] step_id '{e.get('step_id')}' has no matching executed step")

    # 3. Every environment change has before AND after state.
    for i, ch in enumerate(data.get("environment_changes", []) or []):
        if not isinstance(ch, dict):
            continue
        if not (ch.get("before") or "").strip():
            errors.append(f"[semantic] environment_changes[{i}] ({ch.get('mo_name')}): missing before-state")
        if not (ch.get("after") or "").strip():
            errors.append(f"[semantic] environment_changes[{i}] ({ch.get('mo_name')}): missing after-state")
        if ch.get("step_id") not in plan_step_ids:
            errors.append(
                f"[semantic] environment_changes[{i}] references step '{ch.get('step_id')}' not in execution.steps"
            )

    # 4. At least one log generated (and exists on disk when path is resolvable).
    logs = data.get("logs", []) or []
    generated_logs = [l for l in logs if isinstance(l, dict) and l.get("generated") is True]
    if not generated_logs:
        errors.append("[semantic] no log file was generated (logs[].generated must be true for at least one log)")
    for i, l in enumerate(logs):
        if not isinstance(l, dict):
            continue
        if l.get("generated") is True:
            resolved = _resolve(l.get("path", ""))
            if not resolved.exists():
                errors.append(f"[semantic] logs[{i}] marked generated but file does not exist on disk -> {l.get('path')}")

    # 5. Every artifact path exists on disk.
    for i, a in enumerate(data.get("artifacts", []) or []):
        if not isinstance(a, dict):
            continue
        resolved = _resolve(a.get("path", ""))
        if not resolved.exists():
            errors.append(f"[semantic] artifacts[{i}] path does not exist on disk -> {a.get('path')}")

    # status sanity
    if data.get("status") not in ("PASS", "CONTINUE", "STOP"):
        errors.append("[semantic] status must be one of PASS | CONTINUE | STOP")

    # Authoritative plan-step coverage (Stage-2B): every required step in the
    # CURRENT iteration's authoritative plan must have a recorded disposition, and a
    # SKIPPED step must carry a resolving same-step evidence_ref. This re-runs at the
    # engine's CODING-exit boundary (fsm.py _enforce_output_gate) so a silent omission
    # of a required plan step is caught early, instead of only surfacing after a full
    # analyze->verify->RCA cycle. Feature-independent; semantic skip-justification is
    # intentionally NOT asserted here (enforced downstream by the Analyzer/Verifier/
    # Semantic gates on the mandatory pass criteria).
    _plan, _plan_err = _authoritative_plan(MISSION_DIR, cur_iter)
    errors.extend(_plan_step_coverage_violations(data, _plan, _plan_err))

    # Traffic-window contract (W1.4): a PM-counter throughput mission MUST record
    # the ACTUAL observed traffic window as a machine-readable object so the
    # Analyzer's existing traffic-alignment (generate_test_analyzer_input.
    # _traffic_window_epochs -> pm_throughput.compute) actually fires instead of
    # silently averaging over the whole collection. Detection is driven by the
    # requirement inventory (throughput_knowledge intent), NOT by the presence of a
    # results/pm_samples/ directory, so a missing dir cannot bypass the obligation.
    errors.extend(_traffic_window_violations(data, _throughput_mission(MISSION_DIR)))

    if errors:
        return "REJECT", errors
    return "PASS", []


# --------------------------------------------------------------------------- #
def _report(title: str, status: str, errors: list[str]) -> None:
    print(f"=== {title}: {status} ===")
    if errors:
        for e in errors:
            print(f"  - {e}")
    else:
        print("  (no violations)")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate Test Coder input and/or output.")
    ap.add_argument("--input", type=Path, help="Path to test-coder-input.json")
    ap.add_argument("--output", type=Path, help="Path to the coder's structured output JSON")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--check-env", action="store_true",
                    help="Also probe the live environment variables for presence (never prints secrets).")
    ap.add_argument(
        "--mission-dir",
        type=Path,
        default=None,
        help="Base directory that relative paths resolve against. Required under the "
        "shared-scaffold layout (pass $MISSION_DIR, as with fsm.py). Defaults to the "
        "validator's parent dir for the legacy in-mission layout.",
    )
    args = ap.parse_args()

    if args.mission_dir is not None:
        global MISSION_DIR
        MISSION_DIR = args.mission_dir.resolve()

    if not args.input and not args.output:
        ap.error("provide --input and/or --output")

    ok = True
    try:
        if args.input:
            status, errs = validate_input(args.input, args.iteration, args.check_env)
            _report("INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(args.output, args.iteration)
            _report("OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
