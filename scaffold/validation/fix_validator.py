#!/usr/bin/env python3
"""
Fix Validator input/output validator (Deterministic Fix Gate).

Purpose
-------
The Fix Validator is a DETERMINISTIC ENGINEERING-CONFIDENCE GATE between the RCA Analyzer and the
next Test Coder iteration. The RCA Analyzer may PROPOSE a fix, but it does NOT have authority to
APPLY it. This gate decides whether the proposed change is SAFE to enter the retry loop. The core
principle:

        RCA proposes  ->  Fix Validator authorizes  ->  Coder applies  ->  Analyzer proves it worked.

This is NOT an LLM agent: no prompt, no constraints/context, no generative reasoning. It does NOT
decide whether the RCA was correct — that stays with the evidence-backed RCA process. It answers
only: "Is changing these MO/parameters allowed, bounded, non-oscillating, and actually tied to the
RCA suggestion?"

An APPROVED result means ONLY that the change satisfies the deterministic safety boundaries. It does
NOT mean the fix is proven correct — the subsequent Test Coder execution and Test Analyzer
independently determine whether the fix resolves the failure.

  INPUT gate (run BEFORE the gate renders APPROVED/REJECTED):
    - RCA output exists on disk, is schema-shaped, status=CONTINUE, has >=1 fix_suggestions[]
    - each fix suggestion references the failure or an existing hypothesis id
    - the immutable original plan exists (drift baseline)
    - the previous iteration plan exists when iteration>2 (oscillation baseline)
    - the current/proposed plan exists
    - orchestrator-owned limits present; environment_state is live/coder (never snapshot)
    -> emits INPUT_VALID or INPUT_INVALID(reason). On INPUT_INVALID the gate REJECTS deterministically
       (FIX_VALIDATOR_INPUT_INVALID) rather than inferring missing information.

  OUTPUT gate (run AFTER the structured decision is produced):
    The gate checks the four deterministic checks are internally consistent and, when the reference
    artifacts are supplied, that the decision is grounded:
      * Check 1 Change-Delta: changed_parameters counts DISTINCT (MO,parameter) tuples (NOT markdown
        lines); PASS iff <= max_allowed_param_changes. With --original the delta is recomputed from
        the immutable plan and compared.
      * Check 2 Oscillation: PASS iff oscillation_count <= threshold. With --previous the toggle
        (A->B->A) is recomputed.
      * Check 3 Static MO rules: PASS iff violations empty (rules from MO knowledge, not invented).
      * Check 4 Fix consistency: PASS iff every change maps to an RCA fix suggestion. With --rca the
        referenced MO/parameter set is recomputed.
      * status=APPROVED iff ALL four checks PASS; any FAIL forces REJECTED; status==decision.status.
    -> emits PASS or a list of violations.

Usage
-----
  python3 fix_validator.py --input  fix-validator-input.json  [--iteration 2]
  python3 fix_validator.py --output results/fix-validator-output.json [--iteration 2] \
      [--rca results/test-rca-analyzer-output.json] \
      [--original original_test_plan.json] [--previous previous_iteration_plan_1.json]

Exit codes: 0 = all requested validations passed, 1 = at least one failed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    print("ERROR: jsonschema is required (pip install jsonschema).", file=sys.stderr)
    sys.exit(2)

HERE = Path(__file__).resolve().parent
# Default mission dir for the legacy in-mission layout is HERE.parent; the
# shared-scaffold layout passes --mission-dir "$MISSION_DIR" (as with fsm.py and
# the other validators). All mission-relative paths resolve against MISSION_DIR.
MISSION_DIR = HERE.parent
INPUT_SCHEMA = HERE / "fix-validator-input-schema.json"
OUTPUT_SCHEMA = HERE / "fix-validator-output-schema.json"


# --------------------------------------------------------------------------- #
# Static MO rules (deterministic — sourced from mission MO knowledge/constraints,
# NOT invented by the gate at runtime). Each rule inspects normalized (mo,param,value)
# tuples of the PROPOSED plan and returns a violation detail or None.
# --------------------------------------------------------------------------- #
def _rule_pcell_not_barred(config: dict, roles: dict | None = None) -> list[dict]:
    """RULE-PCELL-NOT-BARRED: the PCell must not be cellBarred=BARRED.

    Feature-independent: the PCell is identified by its plan role in
    allowed_mos.json (role == "PCell"), NOT by any cell-name suffix. The name
    suffix is not a reliable role indicator and differs per mission. When no role
    map is available the rule cannot attribute a barring to the PCell and emits no
    violation (it never guesses the role from the MO name).
    """
    out = []
    roles = roles or {}
    for (mo, param), value in config.items():
        if param.lower() == "cellbarred" and str(value).upper() in ("BARRED", "0"):
            if _role_of(mo, roles) == "PCELL":
                out.append({
                    "rule_id": "RULE-PCELL-NOT-BARRED",
                    "mo": mo,
                    "parameter": param,
                    "detail": f"Proposed plan sets PCell {mo} cellBarred={value}; the PCell must not be barred during the test.",
                })
    return out


STATIC_MO_RULES = [_rule_pcell_not_barred]


def _role_of(mo: str, roles: dict) -> str | None:
    """Resolve an MO's uppercased plan role from a {mo_id: role} map (from allowed_mos).

    Matches exactly or on the MO-family prefix either direction, mirroring the
    Command Security Validator's scope matching.
    """
    mo = (mo or "").strip()
    for allowed_id, role in roles.items():
        if mo == allowed_id or mo.startswith(allowed_id) or allowed_id.startswith(mo):
            return role.upper() if isinstance(role, str) else None
    return None


def _load_roles(allowed_mos_path: str | None) -> dict:
    """Build {mo_id: role} from allowed_mos.json. Returns {} when unavailable."""
    data, _ = _load_optional(allowed_mos_path, "allowed_mos")
    if not isinstance(data, dict):
        return {}
    roles: dict = {}
    for entry in data.get("mos", []) or []:
        if isinstance(entry, dict) and entry.get("mo_id") and entry.get("role"):
            roles[entry["mo_id"]] = entry["role"]
    return roles


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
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
    return p if p.is_absolute() else (MISSION_DIR / rel).resolve()


def _load_optional(rel_or_path: str | None, label: str) -> tuple[dict | None, str | None]:
    if not rel_or_path:
        return None, None
    resolved = _resolve(rel_or_path)
    if not resolved.exists():
        return None, f"{label} does not exist on disk -> {rel_or_path}"
    try:
        return _load_json(resolved), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"{label} not readable/parseable -> {rel_or_path}: {exc}"


# --- Plan normalization: (MO, parameter) -> value -------------------------- #
# The gate compares STRUCTURED (MO, parameter, value) tuples, never raw markdown
# lines. It derives them from the planner output object (test-plan.json), whose
# mo_dependencies name the (MO, attribute) pairs the plan controls and whose
# test_steps carry the concrete set-values.
_VALUE_TOKEN = re.compile(
    r"(?:set|to|=)\s+([A-Za-z0-9_]+)\b", re.IGNORECASE
)


def _normalize_plan(plan: dict) -> dict:
    """Return {(mo, parameter): value_string_or_None} for a planner-output plan.

    Deterministic extraction:
      - every mo_dependencies[] entry contributes an (mo_name, attribute) key
      - the value is taken from the referenced check_and_create step's action text
        by scanning for a controlled attribute assignment; when no explicit value
        is parseable the value is None (still a tracked parameter).
    """
    config: dict = {}
    steps = {s.get("step_id"): s for s in (plan.get("test_steps") or []) if isinstance(s, dict)}
    for dep in plan.get("mo_dependencies") or []:
        if not isinstance(dep, dict):
            continue
        mo = (dep.get("mo_name") or "").strip()
        param = (dep.get("attribute") or "").strip()
        if not mo or not param:
            continue
        value = None
        step = steps.get(dep.get("check_and_create_step_id"))
        if step:
            action = f"{step.get('action', '')} {step.get('expected_result', '')}"
            # look for '<param> ... <VALUE>' or 'set <param> to <VALUE>'
            m = re.search(
                rf"{re.escape(param)}\D{{0,40}}?\b(BARRED|NOT_BARRED|NONE|ALL|UNLOCKED|LOCKED|\d+)\b",
                action, re.IGNORECASE,
            )
            if m:
                value = m.group(1).upper() if not m.group(1).isdigit() else m.group(1)
        config[(mo, param)] = value
    return config


def _delta(original: dict, proposed: dict) -> list[dict]:
    """Distinct (MO, parameter) changes between two normalized configs."""
    changes = []
    keys = set(original) | set(proposed)
    for key in sorted(keys):
        mo, param = key
        o = original.get(key)
        p = proposed.get(key)
        if key not in original:
            changes.append({"mo": mo, "parameter": param, "original": None, "proposed": p, "change_type": "ADD"})
        elif key not in proposed:
            changes.append({"mo": mo, "parameter": param, "original": o, "proposed": None, "change_type": "REMOVE"})
        elif o != p:
            changes.append({"mo": mo, "parameter": param, "original": o, "proposed": p, "change_type": "MODIFY"})
    return changes


def _rca_referenced_params(rca: dict) -> set[str]:
    """Lowercased attribute/MO tokens the RCA fix suggestions & root cause name."""
    pool: set[str] = set()
    texts: list[str] = []
    for fs in rca.get("fix_suggestions") or []:
        if isinstance(fs, dict):
            texts.append(f"{fs.get('action', '')} {fs.get('reason', '')} {fs.get('expected_effect', '')}")
    rc = rca.get("root_cause") or {}
    texts.append(rc.get("description", ""))
    for text in texts:
        for tok in re.findall(r"[A-Za-z][A-Za-z0-9_]{3,}", text):
            pool.add(tok.lower())
    return pool


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path, iteration: int | None) -> tuple[str, list[str]]:
    data = _load_json(input_path)
    errors = _schema_errors(data, INPUT_SCHEMA)

    cur_iter = iteration if iteration is not None else data.get("iteration")
    if cur_iter is not None and cur_iter <= 1:
        errors.append(f"[input] iteration {cur_iter} <= 1: a fix can only exist after a prior failed iteration")

    # --- RCA output: exists, status=CONTINUE, has >=1 fix suggestion referencing failure/hypothesis ---
    fs = data.get("fix_suggestion", {}) or {}
    rca_path = fs.get("source")
    if not rca_path:
        errors.append("[input] fix_suggestion.source missing -> no RCA fix to validate (FIX_VALIDATOR_INPUT_INVALID)")
    else:
        rca, rca_err = _load_optional(rca_path, "RCA output")
        if rca_err:
            errors.append(f"[input] {rca_err}")
        elif rca is not None:
            if rca.get("status") != "CONTINUE":
                errors.append(f"[input] RCA status '{rca.get('status')}' != CONTINUE -> no fixable suggestion to gate")
            suggestions = rca.get("fix_suggestions") or []
            if not suggestions:
                errors.append("[input] RCA output has no fix_suggestions[] -> nothing to authorize")
            else:
                hyp_ids = {h.get("id") for h in (rca.get("hypotheses") or []) if isinstance(h, dict)}
                for i, s in enumerate(suggestions):
                    ref = (s.get("references") or "").strip() if isinstance(s, dict) else ""
                    if not ref:
                        errors.append(f"[input] fix_suggestions[{i}] has no 'references' (must cite failure or a hypothesis id)")
                    elif ref.lower() != "failure" and ref not in hyp_ids:
                        errors.append(f"[input] fix_suggestions[{i}].references '{ref}' is neither 'failure' nor an existing hypothesis id {sorted(hyp_ids)}")
            fi = fs.get("from_iteration")
            if fi is not None and rca.get("iteration") is not None and rca.get("iteration") != fi:
                errors.append(f"[input] declared fix_suggestion.from_iteration {fi} != RCA output iteration {rca.get('iteration')}")

    # --- plan artifacts on disk ---
    for key, label, required in (
        ("original_test_plan", "immutable original plan", True),
        ("current_test_plan", "current/proposed plan", True),
        ("previous_iteration_plan", "previous iteration plan", False),
    ):
        section = data.get(key)
        if section is None:
            if required:
                errors.append(f"[input] {key} missing")
            elif cur_iter is not None and cur_iter > 2:
                errors.append(f"[input] {key} missing but iteration {cur_iter} > 2 requires an oscillation baseline")
            continue
        p = section.get("path")
        if not p:
            errors.append(f"[input] {key}.path missing")
        else:
            resolved = _resolve(p)
            if not resolved.exists():
                errors.append(f"[input] {label} does not exist on disk -> {p}")
            elif not os.access(resolved, os.R_OK):
                errors.append(f"[input] {label} not readable -> {p}")

    # --- environment state: live/coder, exists ---
    env = data.get("environment_state", {}) or {}
    if env.get("source") == "snapshot":
        errors.append("[input] environment_state.source=snapshot is forbidden (snapshots are never live truth)")
    env_path = env.get("path")
    if env_path:
        resolved = _resolve(env_path)
        if not resolved.exists():
            errors.append(f"[input] environment_state does not exist on disk -> {env_path}")

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def validate_output(
    output_path: Path,
    iteration: int | None,
    rca_arg: str | None,
    original_arg: str | None,
    previous_arg: str | None,
    allowed_mos_arg: str | None = None,
) -> tuple[str, list[str]]:
    data = _load_json(output_path)
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    status = data.get("status")
    checks = data.get("checks", {}) or {}
    decision = data.get("decision", {}) or {}

    cur_iter = iteration if iteration is not None else data.get("iteration")
    if cur_iter is not None and data.get("iteration") != cur_iter:
        errors.append(f"[semantic] output iteration {data.get('iteration')} != current iteration {cur_iter}")

    cd = checks.get("change_delta", {}) or {}
    osc = checks.get("oscillation", {}) or {}
    smr = checks.get("static_mo_rules", {}) or {}
    fc = checks.get("fix_consistency", {}) or {}

    # --- per-check internal consistency (status <-> counts/violations) ---
    if cd:
        changed = cd.get("changed_parameters")
        allowed = cd.get("maximum_allowed")
        if isinstance(changed, int) and isinstance(allowed, int):
            expect = "PASS" if changed <= allowed else "FAIL"
            if cd.get("status") != expect:
                errors.append(f"[semantic] change_delta.status={cd.get('status')} but {changed} changes vs max {allowed} implies {expect}")
        # changed_parameters must equal the number of distinct (MO,parameter) changes listed
        listed = cd.get("changes")
        if isinstance(listed, list) and isinstance(changed, int) and len(listed) != changed:
            errors.append(f"[semantic] change_delta.changed_parameters={changed} != number of listed (MO,parameter) changes {len(listed)} (count tuples, not lines)")

    if osc:
        count = osc.get("oscillation_count")
        thr = osc.get("threshold")
        if isinstance(count, int) and isinstance(thr, int):
            expect = "PASS" if count <= thr else "FAIL"
            if osc.get("status") != expect:
                errors.append(f"[semantic] oscillation.status={osc.get('status')} but count {count} vs threshold {thr} implies {expect}")

    if smr:
        viol = smr.get("violations")
        if isinstance(viol, list):
            expect = "PASS" if len(viol) == 0 else "FAIL"
            if smr.get("status") != expect:
                errors.append(f"[semantic] static_mo_rules.status={smr.get('status')} but {len(viol)} violations implies {expect}")

    if fc:
        unmatched = fc.get("unmatched_changes")
        if isinstance(unmatched, list):
            expect = "PASS" if len(unmatched) == 0 else "FAIL"
            if fc.get("status") != expect:
                errors.append(f"[semantic] fix_consistency.status={fc.get('status')} but {len(unmatched)} unmatched changes implies {expect}")

    # --- overall decision consistency: APPROVED iff all four checks PASS ---
    check_statuses = [cd.get("status"), osc.get("status"), smr.get("status"), fc.get("status")]
    all_pass = all(s == "PASS" for s in check_statuses)
    expected_status = "APPROVED" if all_pass else "REJECTED"
    if status != expected_status:
        errors.append(f"[semantic] status={status} but the four checks imply {expected_status} (APPROVED iff all four checks PASS)")
    if decision.get("status") != status:
        errors.append(f"[semantic] decision.status={decision.get('status')} != top-level status={status}")

    # --- cross-check Check 1 against the IMMUTABLE original plan ---
    original, o_err = _load_optional(original_arg, "immutable original plan")
    current, _ = _load_optional("results/test-plan.json", "current plan")
    if original_arg and o_err:
        errors.append(f"[semantic] {o_err}")
    if original is not None and current is not None:
        recomputed = _delta(_normalize_plan(original), _normalize_plan(current))
        if isinstance(cd.get("changed_parameters"), int) and len(recomputed) != cd.get("changed_parameters"):
            errors.append(
                f"[semantic] change_delta.changed_parameters={cd.get('changed_parameters')} but recomputed "
                f"(MO,parameter) delta from the immutable original plan is {len(recomputed)}"
            )

    # --- cross-check Check 2 against the previous iteration plan ---
    previous, p_err = _load_optional(previous_arg, "previous iteration plan")
    if previous_arg and p_err:
        errors.append(f"[semantic] {p_err}")
    if previous is not None and current is not None and original is not None:
        prev_cfg = _normalize_plan(previous)
        cur_cfg = _normalize_plan(current)
        orig_cfg = _normalize_plan(original)
        toggles = 0
        for key in set(cur_cfg) & set(prev_cfg) & set(orig_cfg):
            # A->B->A: current returns to the value used before the previous change
            if cur_cfg[key] == orig_cfg[key] and prev_cfg[key] != orig_cfg[key] and cur_cfg[key] is not None:
                toggles += 1
        if isinstance(osc.get("oscillation_count"), int) and toggles > osc.get("oscillation_count"):
            errors.append(
                f"[semantic] oscillation.oscillation_count={osc.get('oscillation_count')} but recomputed toggles "
                f"(orig->prev->current A->B->A) is {toggles}"
            )

    # --- cross-check Check 3: recompute static MO rules on the proposed plan ---
    if current is not None:
        cur_cfg = _normalize_plan(current)
        roles = _load_roles(allowed_mos_arg or "results/allowed_mos.json")
        recomputed_viol = []
        for rule in STATIC_MO_RULES:
            recomputed_viol.extend(rule(cur_cfg, roles))
        if recomputed_viol and smr.get("status") == "PASS":
            ids = sorted({v["rule_id"] for v in recomputed_viol})
            errors.append(f"[semantic] static_mo_rules.status=PASS but recomputed rule violations exist: {ids}")

    # --- cross-check Check 4 against the RCA fix suggestion ---
    rca, r_err = _load_optional(rca_arg, "RCA output")
    if rca_arg and r_err:
        errors.append(f"[semantic] {r_err}")
    if rca is not None and original is not None and current is not None:
        pool = _rca_referenced_params(rca)
        recomputed = _delta(_normalize_plan(original), _normalize_plan(current))
        truly_unmatched = []
        for ch in recomputed:
            param = ch["parameter"].lower()
            mo_tokens = {t.lower() for t in re.findall(r"[A-Za-z][A-Za-z0-9_]{3,}", ch["mo"])}
            if param not in pool and not (mo_tokens & pool):
                truly_unmatched.append(ch)
        if truly_unmatched and fc.get("status") == "PASS":
            names = [f"{c['mo']}.{c['parameter']}" for c in truly_unmatched]
            errors.append(f"[semantic] fix_consistency.status=PASS but these changes are not attributable to the RCA suggestion: {names}")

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
    ap = argparse.ArgumentParser(description="Validate deterministic Fix Validator input and/or output.")
    ap.add_argument("--mission-dir", type=Path, default=None,
                    help="Mission directory that mission-relative paths resolve against. "
                         "Shared-scaffold layout passes $MISSION_DIR (as with fsm.py). "
                         "Defaults to the parent of this validator's directory (legacy layout).")
    ap.add_argument("--input", type=Path, help="Path to fix-validator-input.json")
    ap.add_argument("--output", type=Path, help="Path to the fix validator's structured decision JSON")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--rca", type=str, help="Path to the RCA output for the Fix-to-RCA consistency cross-check.")
    ap.add_argument("--original", type=str, help="Path to the immutable original_test_plan.json for the Change-Delta cross-check.")
    ap.add_argument("--previous", type=str, help="Path to previous_iteration_plan_{n}.json for the Oscillation cross-check.")
    ap.add_argument("--allowed-mos", dest="allowed_mos", type=str,
                    help="Path to allowed_mos.json for role-driven static MO rules "
                         "(defaults to results/allowed_mos.json). The PCell is identified by its "
                         "plan role here, never by a cell-name suffix.")
    args = ap.parse_args()

    if args.mission_dir is not None:
        global MISSION_DIR
        MISSION_DIR = args.mission_dir.resolve()

    if not args.input and not args.output:
        ap.error("provide --input and/or --output")

    ok = True
    try:
        if args.input:
            status, errs = validate_input(args.input, args.iteration)
            _report("INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(args.output, args.iteration, args.rca, args.original, args.previous, args.allowed_mos)
            _report("OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
