#!/usr/bin/env python3
"""
Test Analyzer input/output validator.

Purpose
-------
The Test Analyzer renders the PASS/FAIL verdict for the whole test, so this is where the
strongest engineering-confidence validation lives. The core rule is:

        No evidence  ->  No PASS.

  INPUT gate (run BEFORE the analyzer renders a verdict):
    - test execution completed (coder finished this iteration)
    - expected log exists, readable, non-empty          (verified on disk)
    - log belongs to the correct node (NODE_GNB_ID)     (filename / declared id)
    - log belongs to the current iteration
    - log contains the required time window (covers traffic)
    - required test conditions were actually established (as declared in the input's
      test_conditions[]; e.g. required MO attribute values, cell/frequency setup, power deltas)
    - traffic was actually running
    -> emits INPUT_VALID or INPUT_INVALID(reason)

  OUTPUT gate (run AFTER the analyzer produces its structured verdict):
    - STRUCTURAL validation (JSON schema): valid JSON, all fields present, correct types,
      enum values valid, arrays are arrays, no unexpected fields.
    - SEMANTIC validation (does it make engineering sense?):
        * every satisfied MANDATORY claim has >= 1 evidence record       (No evidence -> No PASS)
        * a PASS verdict requires every mandatory pass criterion satisfied AND evidenced
        * status <-> verdict consistency (PASS<->PASS, CONTINUE<->FAIL)
        * every evidence record names a source + location + observation
        * HIGH confidence is not claimed when evidence is missing
    -> emits PASS or a list of violations

Structural vs Semantic (made explicit)
--------------------------------------
    {"status": "PASS", "claims": [{"claim": "...", "result": true, "evidence": []}]}
  may pass a loose JSON check, but the SEMANTIC validator REJECTS it:
    "PASS verdict requires >=1 evidence record for every mandatory pass criterion."
  This is how we move from LLM confidence to engineering confidence.

Usage
-----
  python3 validate_test_analyzer.py --input  test-analyzer-input.json  [--iteration 1] [--node-gnb-id 1517115]
  python3 validate_test_analyzer.py --output <analyzer_output.json>    [--iteration 1]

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
# Base dir that relative paths (log, coder output) resolve against. Legacy
# in-mission default = HERE.parent; shared-scaffold layout passes --mission-dir
# "$MISSION_DIR" (as with fsm.py). Default kept for backward compatibility.
MISSION_DIR = HERE.parent
INPUT_SCHEMA = HERE / "test-analyzer-input-schema.json"
OUTPUT_SCHEMA = HERE / "test-analyzer-output-schema.json"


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


def _valid_evidence(ev: dict) -> bool:
    """A well-formed Analyzer evidence record (source + location + observation).
    Module-level so the OUTPUT semantic checks AND the F3 evidence_coverage
    reference-resolution check share ONE definition (No evidence -> No PASS)."""
    return (
        isinstance(ev, dict)
        and bool((ev.get("source") or "").strip())
        and bool((ev.get("location") or "").strip())
        and bool((ev.get("observation") or "").strip())
    )


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path, iteration: int | None, node_gnb_id: str | None) -> tuple[str, list[str]]:
    """Return ("INPUT_VALID", []) or ("INPUT_INVALID", [reasons...])."""
    data = _load_json(input_path)
    errors = _schema_errors(data, INPUT_SCHEMA)

    cur_iter = iteration if iteration is not None else data.get("iteration")

    # --- test execution completed ---
    te = data.get("test_execution", {}) or {}
    if te.get("completed") is not True:
        errors.append("[input] test_execution.completed is not true -> analyzer must not run before execution finishes")
    coder_path = te.get("coder_output_path")
    if coder_path:
        resolved = _resolve(coder_path)
        if not resolved.exists():
            errors.append(f"[input] coder output does not exist on disk -> {coder_path}")

    # --- expected log on disk: exists / readable / non-empty ---
    log = data.get("log", {}) or {}
    log_rel = log.get("path")
    if not log_rel:
        errors.append("[input] log.path missing -> cannot validate log")
    else:
        resolved = _resolve(log_rel)
        if not resolved.exists():
            errors.append(f"[input] expected log does not exist on disk -> {log_rel}")
        elif not os.access(resolved, os.R_OK):
            errors.append(f"[input] log not readable -> {log_rel}")
        elif resolved.stat().st_size == 0:
            errors.append(f"[input] log is empty -> {log_rel}")

    # --- correct node ---
    expected_node = node_gnb_id
    declared_node = log.get("node_gnb_id")
    if expected_node and declared_node and str(declared_node) != str(expected_node):
        errors.append(f"[input] log node_gnb_id '{declared_node}' != expected '{expected_node}' (log belongs to a different node)")
    if expected_node and log_rel and str(expected_node) not in log_rel:
        errors.append(f"[input] log filename '{log_rel}' does not contain expected node id '{expected_node}'")

    # --- correct iteration ---
    if cur_iter is not None:
        if log.get("iteration") is not None and log.get("iteration") != cur_iter:
            errors.append(f"[input] log iteration {log.get('iteration')} != current iteration {cur_iter}")
        if data.get("iteration") is not None and data.get("iteration") != cur_iter:
            errors.append(f"[input] declared iteration {data.get('iteration')} != current iteration {cur_iter}")

    # --- time window covers traffic ---
    tw = log.get("time_window", {}) or {}
    if tw.get("covers_traffic") is not True:
        errors.append("[input] log time_window.covers_traffic is not true -> a verdict about behavior during traffic is unsupported")

    # --- time window covers attach (RAC/call-flow profiles only) ---
    # The generator emits covers_attach ONLY for attach-requiring profiles
    # (everything except THROUGHPUT_SHORT). When present it must be true: a trace
    # that opened mid-traffic (after the attach) misses the attach/SCell decision
    # and cannot support a verdict about that decision. Throughput profiles omit
    # the key entirely, so this check is inert for them.
    if "covers_attach" in tw and tw.get("covers_attach") is not True:
        errors.append(
            "[input] log time_window.covers_attach is not true -> the trace opened after "
            "attach (or attach does not precede traffic), so the attach/SCell decision was "
            "not captured. Re-collect with the trace running BEFORE the UE attaches "
            "(RAC/call-flow profile)."
        )

    # --- required test conditions established ---
    conditions = data.get("test_conditions", []) or []
    for i, c in enumerate(conditions):
        if not isinstance(c, dict):
            continue
        if c.get("established") is not True:
            errors.append(f"[input] test_conditions[{i}] '{c.get('condition')}' not established -> precondition for a valid verdict")

    # --- traffic actually ran ---
    traffic = data.get("traffic", {}) or {}
    if traffic.get("ran") is not True:
        errors.append("[input] traffic.ran is not true -> a verdict about traffic behavior is meaningless without traffic")

    # --- aggregate log_validation consistency ---
    lv = data.get("log_validation", {}) or {}
    for flag in ("exists", "readable", "correct_node", "correct_iteration", "required_events_present"):
        if lv.get(flag) is not True:
            errors.append(f"[input] log_validation.{flag} is not true")
    # covers_attach is present (and required) only for attach-requiring (RAC) profiles.
    if "covers_attach" in lv and lv.get("covers_attach") is not True:
        errors.append("[input] log_validation.covers_attach is not true (RAC/call-flow trace must cover the attach)")

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def _load_plan_evidence_requirements(plan_path: Path | None) -> list | None:
    """Return the promoted plan's evidence_requirements[] (authoritative inventory),
    or None when the plan is absent/unreadable (treated as 'no plan-derived contract
    available' — the coverage block is then not REQUIRED, preserving legacy behavior)."""
    p = plan_path if plan_path is not None else _resolve("results/test-plan.json")
    try:
        if not p.exists() or p.stat().st_size == 0:
            return None
        plan = _load_json(p)
    except (OSError, json.JSONDecodeError):
        return None
    er = plan.get("evidence_requirements")
    return er if isinstance(er, list) else None


def _inventory_is_obligations() -> bool:
    """True iff validation/feature-requirements.json declares inventory_mode=OBLIGATIONS.
    Reuses the SAME explicit mode switch the Feature Author gate validates (and whose
    anti-silent-downgrade protection lives in validate_feature_author.py). Any
    missing/unreadable inventory or non-OBLIGATIONS mode -> False (legacy-compatible:
    the new evidence_coverage contract is then NOT required)."""
    try:
        inv_path = _resolve("validation/feature-requirements.json")
        if not inv_path.exists() or inv_path.stat().st_size == 0:
            return False
        inv = _load_json(inv_path)
    except (OSError, json.JSONDecodeError):
        return False
    return str(inv.get("inventory_mode", "LEGACY")).upper() == "OBLIGATIONS"


def _input_window_signals() -> dict:
    """Read the INPUT-gate window signals already written to
    validation/test-analyzer-input.json (covers_attach / covers_traffic), if present.
    These are REUSED (never recomputed) for the applicable negative-window check. A
    missing/unreadable input file yields {} (no applicable signal -> structural-only)."""
    try:
        ip = _resolve("validation/test-analyzer-input.json")
        if not ip.exists() or ip.stat().st_size == 0:
            return {}
        data = _load_json(ip)
    except (OSError, json.JSONDecodeError):
        return {}
    lv = (data.get("log_validation") or {})
    tw = (lv.get("time_window") or {}) if isinstance(lv, dict) else {}
    sig = {}
    if "covers_attach" in lv:
        sig["covers_attach"] = lv.get("covers_attach")
    if "covers_attach" in tw:
        sig.setdefault("covers_attach", tw.get("covers_attach"))
    if "covers_traffic" in tw:
        sig["covers_traffic"] = tw.get("covers_traffic")
    return sig


def _validate_evidence_coverage(data: dict, claims: list, verdict: str,
                                plan_path: Path | None) -> list[str]:
    """Deterministic F3 checks for the evidence_coverage block.

    Enforces ONLY machine-checkable structure/consistency (NOT the semantic meaning
    of any evidence record, which stays the Analyzer's judgment, independently
    challenged by the Verifier / semantic gate):
      * complete ER coverage: one entry per plan evidence_requirements[i], er_id==ER<i>,
        indices 0..n-1 present, no duplicates, none extra;
      * every evidence_ref resolves to a real, well-formed claims[].evidence[] record;
      * collected/sufficient consistency (collected=false -> empty refs & sufficient=false;
        collected=true -> >=1 valid ref; sufficient=true -> collected=true);
      * NEGATIVE sufficiency requires window_valid=true, and when an applicable INPUT-gate
        window signal exists on disk it must not contradict window_valid.
    Returns a list of violation strings (empty = ok)."""
    errors: list[str] = []
    reqs = _load_plan_evidence_requirements(plan_path)
    cov = data.get("evidence_coverage")

    # INCONCLUSIVE: no analysis was possible -> coverage must be absent/empty (mirrors
    # the empty-claims rule). Nothing else to check.
    if verdict == "INCONCLUSIVE":
        if cov:
            errors.append("[coverage] verdict=INCONCLUSIVE must not carry evidence_coverage (no analysis was possible)")
        return errors

    obligations_mode = _inventory_is_obligations()

    # Gating (Option a): REQUIRED only for OBLIGATIONS missions that have a plan
    # inventory. Genuine LEGACY missions (or no plan available) keep prior behavior:
    # the block is optional and, if absent, no plan-derived completeness is enforced.
    if reqs is None:
        if cov:
            # A coverage block was provided but no plan inventory is resolvable: we can
            # still structurally validate refs below, but cannot check ER completeness.
            reqs = None
        elif obligations_mode:
            errors.append("[coverage] OBLIGATIONS mission but results/test-plan.json evidence_requirements[] "
                          "could not be read to enforce evidence_coverage")
            return errors
        else:
            return errors  # legacy: nothing to enforce

    if cov is None:
        if obligations_mode and reqs is not None:
            errors.append("[coverage] OBLIGATIONS mission requires an evidence_coverage entry per plan "
                          "evidence_requirements[]; none was provided")
        return errors  # legacy or no-obligations: optional

    if not isinstance(cov, list):
        errors.append("[coverage] evidence_coverage must be a list")
        return errors

    # --- reference resolution + per-entry consistency ---
    window = _input_window_signals()
    seen_ids: dict[str, int] = {}
    for idx, e in enumerate(cov):
        if not isinstance(e, dict):
            errors.append(f"[coverage] entry[{idx}] is not an object")
            continue
        eid = e.get("er_id")
        ri = e.get("requirement_index")
        collected = e.get("collected")
        sufficient = e.get("sufficient")
        polarity = e.get("polarity", "POSITIVE")
        window_valid = e.get("window_valid")
        refs = e.get("evidence_refs") or []

        if eid in seen_ids:
            errors.append(f"[coverage] duplicate er_id '{eid}' (entries {seen_ids[eid]} and {idx})")
        seen_ids[eid] = idx

        # er_id must equal 'ER'+requirement_index
        if isinstance(ri, int) and eid != f"ER{ri}":
            errors.append(f"[coverage] entry[{idx}] er_id '{eid}' != 'ER{ri}' (must match requirement_index)")

        # reference resolution (explicit indices, never fuzzy text)
        for r in refs:
            ci = r.get("claim_index")
            ei = r.get("evidence_index")
            if not (isinstance(ci, int) and 0 <= ci < len(claims)):
                errors.append(f"[coverage] {eid}: evidence_ref claim_index {ci} out of range")
                continue
            ev_list = (claims[ci].get("evidence") or []) if isinstance(claims[ci], dict) else []
            if not (isinstance(ei, int) and 0 <= ei < len(ev_list)):
                errors.append(f"[coverage] {eid}: evidence_ref evidence_index {ei} out of range for claim {ci}")
                continue
            if not _valid_evidence(ev_list[ei]):
                errors.append(f"[coverage] {eid}: evidence_ref ({ci},{ei}) points at an invalid evidence record "
                              "(needs source+location+observation)")

        # collected/sufficient consistency
        if collected is False and refs:
            errors.append(f"[coverage] {eid}: collected=false but evidence_refs is non-empty")
        if collected is False and sufficient is True:
            errors.append(f"[coverage] {eid}: sufficient=true requires collected=true")
        if collected is True and not refs:
            errors.append(f"[coverage] {eid}: collected=true requires >=1 evidence_ref (file existence is not collection)")
        if sufficient is True and collected is not True:
            errors.append(f"[coverage] {eid}: sufficient=true requires collected=true")

        # negative-window rule
        if polarity == "NEGATIVE" and sufficient is True:
            if window_valid is not True:
                errors.append(f"[coverage] {eid}: NEGATIVE sufficient=true requires window_valid=true "
                              "(absence must be demonstrated over a valid observation window)")
            else:
                # Cross-check against an APPLICABLE on-disk window signal (reuse, not recompute).
                # If neither signal is present/applicable, window adequacy stays the Analyzer's judgment.
                applicable = [v for k, v in window.items() if k in ("covers_attach", "covers_traffic")]
                if applicable and all(v is False for v in applicable):
                    errors.append(f"[coverage] {eid}: window_valid=true contradicts the INPUT-gate window "
                                  f"signal(s) on disk ({window}) — the trace window does not cover the required phase")

    # --- complete ER coverage (only when the plan inventory is available) ---
    if reqs is not None:
        n = len(reqs)
        expected = {f"ER{i}" for i in range(n)}
        got = set(seen_ids.keys())
        missing = sorted(expected - got, key=lambda s: int(s[2:]))
        extra = sorted(got - expected)
        if missing:
            errors.append(f"[coverage] missing evidence_coverage entries for required ER ids: {missing}")
        if extra:
            errors.append(f"[coverage] evidence_coverage has entries for non-existent ER ids: {extra}")

    return errors


# --------------------------------------------------------------------------- #
# OUTPUT validation (continued)
# --------------------------------------------------------------------------- #
def validate_output(output_path: Path, iteration: int | None,
                    plan_path: Path | None = None) -> tuple[str, list[str]]:
    """Return ("PASS", []) or ("REJECT", [violations...])."""
    data = _load_json(output_path)

    # --- STRUCTURAL validation (schema) ---
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    # --- SEMANTIC validation (engineering sense) ---
    status = data.get("status")
    verdict = data.get("verdict")
    claims = data.get("claims", []) or []
    confidence = data.get("confidence", {}) or {}

    cur_iter = iteration if iteration is not None else data.get("iteration")
    if cur_iter is not None and data.get("iteration") != cur_iter:
        errors.append(f"[semantic] output iteration {data.get('iteration')} != current iteration {cur_iter}")

    # status <-> verdict consistency
    #   PASS         <-> status PASS
    #   FAIL         <-> status CONTINUE
    #   INCONCLUSIVE <-> status CONTINUE (evidence unavailable; routes to Verifier/RCA, never Report)
    if verdict == "PASS":
        if status != "PASS":
            errors.append(f"[semantic] verdict=PASS requires status=PASS (got status '{status}')")
    elif verdict in ("FAIL", "INCONCLUSIVE"):
        if status != "CONTINUE":
            errors.append(f"[semantic] verdict='{verdict}' requires status=CONTINUE (got status '{status}')")
    if status == "PASS" and verdict != "PASS":
        errors.append(f"[semantic] status '{status}' inconsistent with verdict '{verdict}' (status=PASS requires verdict=PASS)")

    # INCONCLUSIVE (evidence unavailable / analysis impossible) has its own rules:
    #   no claims (nothing could be analyzed), a stated reason, and non-HIGH confidence.
    #   It is NOT a feature FAIL and must never be presented as one.
    if verdict == "INCONCLUSIVE":
        if claims:
            errors.append("[semantic] verdict=INCONCLUSIVE must carry an empty claims[] (no analysis was possible)")
        if not (data.get("reason") or "").strip():
            errors.append("[semantic] verdict=INCONCLUSIVE requires a 'reason' explaining why evidence was unavailable")
        if confidence.get("level") == "HIGH":
            errors.append("[semantic] verdict=INCONCLUSIVE cannot carry HIGH confidence (evidence was unavailable)")
        # Skip the No-evidence->No-PASS and mandatory-claim checks: they do not apply when
        # no analysis was possible. Report early so an empty claims[] is not flagged below.
        errors += _validate_evidence_coverage(data, claims, verdict, plan_path)
        if errors:
            return "REJECT", errors
        return "PASS", []

    # Per-claim: No evidence -> No PASS. A satisfied MANDATORY claim needs >= 1 evidence record.
    mandatory_satisfied_and_evidenced = 0
    mandatory_total = 0
    for i, c in enumerate(claims):
        if not isinstance(c, dict):
            continue
        cid = c.get("claim", f"claim[{i}]")
        mandatory = c.get("mandatory", True)
        result = c.get("result")
        good_ev = [e for e in (c.get("evidence") or []) if _valid_evidence(e)]

        if mandatory:
            mandatory_total += 1
        # No evidence -> No PASS: a claim asserted true must be backed by evidence.
        if result is True and not good_ev:
            errors.append(f"[semantic] claim '{cid}': result=true but has no valid evidence record (No evidence -> No PASS)")
        if mandatory and result is True and good_ev:
            mandatory_satisfied_and_evidenced += 1

    # PASS verdict requires every mandatory claim satisfied AND evidenced.
    if verdict == "PASS":
        if mandatory_total == 0:
            errors.append("[semantic] PASS verdict but there are no mandatory claims to evidence")
        for i, c in enumerate(claims):
            if not isinstance(c, dict) or not c.get("mandatory", True):
                continue
            if c.get("result") is not True:
                errors.append(f"[semantic] PASS verdict but mandatory claim '{c.get('claim', i)}' result is not true")
            good_ev = [e for e in (c.get("evidence") or []) if _valid_evidence(e)]
            if not good_ev:
                errors.append(
                    f"[semantic] PASS verdict requires >=1 evidence record for mandatory claim "
                    f"'{c.get('claim', i)}' (No evidence -> No PASS)"
                )

    # Confidence sanity: HIGH confidence must not be claimed when evidence is missing.
    if confidence.get("level") == "HIGH":
        any_missing = any(
            (isinstance(c, dict) and c.get("result") is True and not [e for e in (c.get("evidence") or []) if _valid_evidence(e)])
            for c in claims
        )
        if any_missing:
            errors.append("[semantic] confidence.level=HIGH but at least one satisfied claim lacks evidence")

    if status not in ("PASS", "CONTINUE"):
        errors.append("[semantic] status must be one of PASS | CONTINUE")

    # F3: deterministic evidence_coverage checks (complete ER coverage, real refs,
    # collected/sufficient consistency, applicable negative-window). Reuses the plan's
    # authoritative evidence_requirements[] and the INPUT-gate window signals.
    errors += _validate_evidence_coverage(data, claims, verdict, plan_path)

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
    ap = argparse.ArgumentParser(description="Validate Test Analyzer input and/or output.")
    ap.add_argument("--input", type=Path, help="Path to test-analyzer-input.json")
    ap.add_argument("--output", type=Path, help="Path to the analyzer's structured verdict JSON")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--node-gnb-id", type=str, help="Expected node gNB id (mission NODE_GNB_ID).")
    ap.add_argument("--plan", type=Path, default=None,
                    help="Path to the promoted results/test-plan.json (F3 evidence_coverage "
                         "inventory). Defaults to <mission>/results/test-plan.json.")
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
            status, errs = validate_input(args.input, args.iteration, args.node_gnb_id)
            _report("INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(args.output, args.iteration, args.plan)
            _report("OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
