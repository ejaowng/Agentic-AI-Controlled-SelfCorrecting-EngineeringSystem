#!/usr/bin/env python3
"""
Test RCA Analyzer input/output validator.

Purpose
-------
RCA is inherently vulnerable to hallucination, so it gets the strictest evidence requirements.
Evidence is first-class and explicitly categorized:

    OBSERVED   - directly seen in a log/trace          ("SCell was configured during traffic")
    INFERRED   - deduced, not directly seen             ("the config may have resulted from MO X")
    CONFIRMED  - verified against the node / a change   ("MO X was changed at 10:32:15")
    UNKNOWN    - explicitly not established             ("whether the SW implementation caused it")

  INPUT gate:
    - failure actually occurred / analyzer said CONTINUE (verdict FAIL)
    - evidence exists (>=1 readable non-empty log)
    - failure belongs to the current iteration (execution + analyzer iteration match)
    - previous fix suggestion, if any, is identifiable (iteration > 1 -> from_iteration present)
    - test plan / execution / analyzer files exist and are readable; environment state captured live
    -> INPUT_VALID or INPUT_INVALID(reason)

  OUTPUT gate (STRUCTURAL schema + SEMANTIC rules):
    Rule 1  CONFIRMED root cause  -> must have CONFIRMED/OBSERVED evidence (not only INFERRED/UNKNOWN)
    Rule 2  INFERRED cause        -> cannot be presented as confirmed
                                     (a hypothesis backed only by INFERRED/UNKNOWN cannot be CONFIRMED;
                                      HIGH-confidence root cause cannot rest only on INFERRED/UNKNOWN)
    Rule 3  Fix suggestion        -> must reference the failure or an existing hypothesis id
    Rule 4  Feature-bug classify  -> requires stronger evidence (>=1 CONFIRMED root-cause evidence)
    Rule 5  STOP                  -> requires a final RCA report OR an explicit terminal reason
    Rule 6  originating_stage     -> FEATURE_MD attribution needs CONFIRMED/OBSERVED evidence, a
                                     non-LOW/UNKNOWN confidence, and a named feature_md_deficiency;
                                     FEATURE_BUG classification cannot coexist with a FEATURE_MD stage.
                                     (Keeps the feature.md quality metric trustworthy — no blame on inference.)
    -> PASS or a list of violations

Usage
-----
  python3 validate_test_rca_analyzer.py --input  test-rca-analyzer-input.json  [--iteration 1]
  python3 validate_test_rca_analyzer.py --output <rca_output.json>             [--iteration 1]

Exit codes: 0 = passed, 1 = failed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import memory_attention

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    print("ERROR: jsonschema is required (pip install jsonschema).", file=sys.stderr)
    sys.exit(2)

HERE = Path(__file__).resolve().parent
# Base dir that relative paths resolve against. Legacy in-mission default =
# HERE.parent; shared-scaffold layout passes --mission-dir "$MISSION_DIR".
MISSION_DIR = HERE.parent
INPUT_SCHEMA = HERE / "test-rca-analyzer-input-schema.json"
OUTPUT_SCHEMA = HERE / "test-rca-analyzer-output-schema.json"

# The ONE authoritative RCA output artifact. The FSM (_read_rca_originating_stage
# / _read_rca_recoverable_reexecution) and the downstream Fix Validator / Ticket
# Generator all read exactly this path, so the OUTPUT gate must reject any other
# filename: an RCA validated under a non-canonical name is invisible to the
# control plane and silently defeats FEATURE_MD / recoverable-re-execution routing.
CANONICAL_OUTPUT_NAME = "rca-output.json"

STRONG = {"CONFIRMED", "OBSERVED"}   # evidence that can support a fact
WEAK = {"INFERRED", "UNKNOWN"}       # evidence that cannot, on its own, confirm anything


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


def _categories(evidence: list) -> set[str]:
    return {e.get("category") for e in (evidence or []) if isinstance(e, dict)}


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path, iteration: int | None) -> tuple[str, list[str]]:
    data = _load_json(input_path)
    errors = _schema_errors(data, INPUT_SCHEMA)

    cur_iter = iteration if iteration is not None else data.get("iteration")

    def _check_file(label: str, node: dict, non_empty: bool = True) -> dict | None:
        rel = node.get("path")
        if not rel:
            errors.append(f"[input] {label}: missing path")
            return None
        resolved = _resolve(rel)
        if not resolved.exists():
            errors.append(f"[input] {label}: does not exist on disk -> {rel}")
            return None
        if not os.access(resolved, os.R_OK):
            errors.append(f"[input] {label}: not readable -> {rel}")
            return None
        if non_empty and resolved.stat().st_size == 0:
            errors.append(f"[input] {label}: empty -> {rel}")
        try:
            return _load_json(resolved)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None  # non-JSON (e.g., plan.md, .log) is fine here

    _check_file("test_plan", data.get("test_plan", {}) or {})
    te = data.get("test_execution", {}) or {}
    _check_file("test_execution", te, non_empty=False)
    analyzer = _check_file("analyzer_result", data.get("analyzer_result", {}) or {}, non_empty=False)

    # --- RCA entry is justified; status/verdict/trigger must all agree ---
    # RCA runs on three distinguishable cases, named by rca_trigger, each with its
    # OWN analyzer status+verdict (the Analyzer's real output, NEVER rewritten):
    #   ANALYZER_FAIL   <-> status CONTINUE, verdict FAIL          (genuine failure, legacy)
    #   PASS_UNRELIABLE <-> status PASS,     verdict PASS          (#2: a PASS the Verifier did not confirm RELIABLE)
    #   INCONCLUSIVE    <-> status CONTINUE, verdict INCONCLUSIVE  (#5: insufficient/unavailable evidence)
    # Condition #2's Analyzer output is genuinely status=PASS/verdict=PASS — it is
    # the VERIFIER that returned UNRELIABLE/CONTINUE. We therefore do NOT force the
    # analyzer status to CONTINUE; instead we bind the allowed (status, verdict)
    # pair to the trigger so an unaccepted PASS / an evidence gap can never be
    # silently conflated with a feature FAIL. A missing rca_trigger is the legacy
    # ANALYZER_FAIL contract. The actual Verifier result is cross-checked below.
    ar = data.get("analyzer_result", {}) or {}
    trig = data.get("rca_trigger", "ANALYZER_FAIL")
    _TRIGGER_EXPECT = {
        # trigger -> (expected analyzer status, expected analyzer verdict)
        "ANALYZER_FAIL":   ("CONTINUE", "FAIL"),
        "PASS_UNRELIABLE": ("PASS", "PASS"),
        "INCONCLUSIVE":    ("CONTINUE", "INCONCLUSIVE"),
    }
    expect = _TRIGGER_EXPECT.get(trig)
    if expect is None:
        errors.append(f"[input] rca_trigger '{trig}' is not one of ANALYZER_FAIL/PASS_UNRELIABLE/INCONCLUSIVE")
        exp_status = exp_verdict = None
    else:
        exp_status, exp_verdict = expect
        if ar.get("status") != exp_status:
            errors.append(
                f"[input] rca_trigger '{trig}' requires analyzer_result.status='{exp_status}' "
                f"(got '{ar.get('status')}')"
            )
        if ar.get("verdict") != exp_verdict:
            errors.append(
                f"[input] rca_trigger '{trig}' requires analyzer_result.verdict='{exp_verdict}' "
                f"(got '{ar.get('verdict')}') -> entry case and analyzer verdict must agree"
            )
    # cross-check the live analyzer file if it parsed
    if isinstance(analyzer, dict) and expect is not None:
        if analyzer.get("status") != exp_status or analyzer.get("verdict") != exp_verdict:
            errors.append(
                f"[input] analyzer file on disk disagrees with the declared RCA entry "
                f"(status={analyzer.get('status')}, verdict={analyzer.get('verdict')}, "
                f"rca_trigger={trig})"
            )

    # --- verify the REAL Verifier result for a non-FAIL entry (#2 / #5) ---
    # PASS_UNRELIABLE (#2) and INCONCLUSIVE (#5) are justified by the VERIFIER, not
    # the analyzer alone. Require the verifier_result block and confirm it on disk:
    #   #2: analyzer_verdict=PASS AND verification_status != RELIABLE (a PASS the
    #       Verifier did NOT confirm reliable — never an accepted PASS).
    #   #5: analyzer_verdict=INCONCLUSIVE AND verification_status=INCONCLUSIVE.
    if trig in ("PASS_UNRELIABLE", "INCONCLUSIVE"):
        vr = data.get("verifier_result")
        if not isinstance(vr, dict):
            errors.append(
                f"[input] rca_trigger '{trig}' requires a verifier_result block "
                "(the entry must be verified against the real Verifier output)"
            )
        else:
            vr_disk = _check_file("verifier_result", vr, non_empty=False)
            av = vr.get("analyzer_verdict")
            vs = vr.get("verification_status")
            if trig == "PASS_UNRELIABLE":
                if not (av == "PASS" and vs in ("UNRELIABLE", "INCONCLUSIVE")):
                    errors.append(
                        f"[input] rca_trigger PASS_UNRELIABLE requires verifier_result "
                        f"analyzer_verdict=PASS and verification_status in UNRELIABLE/INCONCLUSIVE "
                        f"(got analyzer_verdict={av}, verification_status={vs})"
                    )
            else:  # INCONCLUSIVE
                if not (av == "INCONCLUSIVE" and vs == "INCONCLUSIVE"):
                    errors.append(
                        f"[input] rca_trigger INCONCLUSIVE requires verifier_result "
                        f"analyzer_verdict=INCONCLUSIVE and verification_status=INCONCLUSIVE "
                        f"(got analyzer_verdict={av}, verification_status={vs})"
                    )
            # cross-check the verifier file on disk if it parsed
            if isinstance(vr_disk, dict):
                if (vr_disk.get("analyzer_verdict") != av
                        or vr_disk.get("verification_status") != vs):
                    errors.append(
                        f"[input] verifier file on disk disagrees with the declared verifier_result "
                        f"(disk analyzer_verdict={vr_disk.get('analyzer_verdict')}, "
                        f"verification_status={vr_disk.get('verification_status')})"
                    )

    # --- evidence exists: >=1 readable non-empty log ---
    logs = data.get("logs", []) or []
    for i, lg in enumerate(logs):
        if not isinstance(lg, dict):
            continue
        resolved = _resolve(lg.get("path", ""))
        if not resolved.exists():
            errors.append(f"[input] logs[{i}] does not exist on disk -> {lg.get('path')}")
        elif resolved.stat().st_size == 0:
            errors.append(f"[input] logs[{i}] is empty -> {lg.get('path')}")

    # --- failure belongs to the current iteration ---
    if cur_iter is not None:
        if te.get("iteration") is not None and te.get("iteration") != cur_iter:
            errors.append(f"[input] test_execution iteration {te.get('iteration')} != current iteration {cur_iter}")
        if ar.get("iteration") is not None and ar.get("iteration") != cur_iter:
            errors.append(f"[input] analyzer_result iteration {ar.get('iteration')} != current iteration {cur_iter}")
        if data.get("iteration") is not None and data.get("iteration") != cur_iter:
            errors.append(f"[input] declared iteration {data.get('iteration')} != current iteration {cur_iter}")

    # --- environment state captured live (never snapshot) ---
    env = data.get("environment_state", {}) or {}
    if env.get("source") == "snapshot":
        errors.append("[input] environment_state.source must not be 'snapshot' (RCA needs live state)")

    # --- previous fix suggestion, if any, is identifiable ---
    prev = data.get("previous_fix_suggestions")
    if cur_iter is not None and cur_iter > 1:
        if not isinstance(prev, dict):
            errors.append("[input] iteration > 1 but previous_fix_suggestions block is missing")
        elif prev.get("exists") is True:
            if not prev.get("path") or prev.get("from_iteration") is None:
                errors.append("[input] previous_fix_suggestions exists but is not identifiable (need path + from_iteration)")

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def validate_output(output_path: Path, iteration: int | None) -> tuple[str, list[str]]:
    # --- CANONICAL FILENAME (control-plane contract) ---
    # The RCA OUTPUT must be the one authoritative artifact the FSM reads
    # (results/rca-output.json). A validation request against any other name
    # (e.g. results/test-rca-analyzer-output.json) passes structural checks but
    # is never seen by the FSM, so FEATURE_MD / recoverable-re-execution routing
    # silently falls through to the default path. Reject it here, before loading.
    if output_path.name != CANONICAL_OUTPUT_NAME:
        return "REJECT", [
            f"[canonical] RCA output must be '{CANONICAL_OUTPUT_NAME}' "
            f"(got '{output_path.name}'). The FSM reads results/{CANONICAL_OUTPUT_NAME}; "
            "validating a differently-named file leaves the RCA invisible to the control "
            "plane and defeats FEATURE_MD / re-execution routing. Write the RCA to "
            f"results/{CANONICAL_OUTPUT_NAME} and re-run the OUTPUT gate."
        ]

    data = _load_json(output_path)

    # --- STRUCTURAL ---
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    cur_iter = iteration if iteration is not None else data.get("iteration")
    if cur_iter is not None and data.get("iteration") != cur_iter:
        errors.append(f"[semantic] output iteration {data.get('iteration')} != current iteration {cur_iter}")

    status = data.get("status")
    classification = data.get("classification")
    hypotheses = data.get("hypotheses", []) or []
    root_cause = data.get("root_cause", {}) or {}
    hyp_ids = {h.get("id") for h in hypotheses if isinstance(h, dict)}

    # --- Rule 1: CONFIRMED root cause must have CONFIRMED/OBSERVED evidence ---
    rc_cats = _categories(root_cause.get("evidence"))
    if root_cause.get("confidence") == "HIGH":
        if not (rc_cats & STRONG):
            errors.append(
                "[semantic] Rule 1: HIGH-confidence root_cause has no CONFIRMED/OBSERVED evidence "
                "(a confirmed root cause must be backed by fact, not inference)"
            )

    # --- Rule 2: INFERRED cannot be presented as confirmed ---
    # (a) a hypothesis marked CONFIRMED must have >=1 CONFIRMED/OBSERVED evidence record
    for h in hypotheses:
        if not isinstance(h, dict):
            continue
        if h.get("status") == "CONFIRMED":
            if not (_categories(h.get("evidence")) & STRONG):
                errors.append(
                    f"[semantic] Rule 2: hypothesis {h.get('id')} is CONFIRMED but has only "
                    "INFERRED/UNKNOWN evidence (inference presented as fact)"
                )
    # (b) a HIGH/MEDIUM root cause cannot rest only on INFERRED/UNKNOWN evidence
    if root_cause.get("confidence") in ("HIGH", "MEDIUM") and rc_cats and not (rc_cats & STRONG):
        errors.append(
            f"[semantic] Rule 2: root_cause confidence {root_cause.get('confidence')} rests only on "
            "INFERRED/UNKNOWN evidence -> downgrade confidence or add CONFIRMED/OBSERVED evidence"
        )
    # (c) root cause should be traceable to a CONFIRMED hypothesis when confidence is HIGH
    if root_cause.get("confidence") == "HIGH":
        ref = root_cause.get("confirmed_hypothesis_id")
        if ref is None:
            errors.append("[semantic] Rule 2: HIGH-confidence root_cause must name a confirmed_hypothesis_id")
        elif ref not in hyp_ids:
            errors.append(f"[semantic] Rule 2: root_cause.confirmed_hypothesis_id '{ref}' is not an existing hypothesis")
        else:
            hyp = next((h for h in hypotheses if isinstance(h, dict) and h.get("id") == ref), {})
            if hyp.get("status") != "CONFIRMED":
                errors.append(f"[semantic] Rule 2: root_cause points at hypothesis '{ref}' which is not CONFIRMED")

    # --- Rule 3: every fix suggestion references the failure or a hypothesis ---
    valid_refs = hyp_ids | {"failure"}
    for i, fx in enumerate(data.get("fix_suggestions", []) or []):
        if not isinstance(fx, dict):
            continue
        ref = (fx.get("references") or "").strip()
        if ref not in valid_refs:
            errors.append(
                f"[semantic] Rule 3: fix_suggestions[{i}] references '{ref}' which is neither 'failure' "
                f"nor an existing hypothesis id {sorted(hyp_ids)}"
            )

    # --- Rule 4: FEATURE_BUG requires stronger evidence (>=1 CONFIRMED root-cause evidence) ---
    if classification == "FEATURE_BUG":
        confirmed_rc = any(
            isinstance(e, dict) and e.get("category") == "CONFIRMED"
            for e in (root_cause.get("evidence") or [])
        )
        if not confirmed_rc:
            errors.append(
                "[semantic] Rule 4: FEATURE_BUG classification requires at least one CONFIRMED root_cause "
                "evidence record (do not classify a feature bug on inference)"
            )
        if root_cause.get("confidence") in ("LOW", "UNKNOWN"):
            errors.append(
                f"[semantic] Rule 4: FEATURE_BUG with {root_cause.get('confidence')} root-cause confidence "
                "is not strong enough"
            )

    # --- Rule 5: STOP requires a final RCA report OR an explicit terminal reason ---
    if status == "STOP":
        has_report = isinstance(data.get("final_rca_report"), dict) and data["final_rca_report"].get("generated") is True
        has_reason = bool((data.get("terminal_reason") or "").strip())
        if not (has_report or has_reason):
            errors.append("[semantic] Rule 5: status STOP requires a final_rca_report or an explicit terminal_reason")
        if has_report:
            resolved = _resolve(data["final_rca_report"].get("path", ""))
            if not resolved.exists():
                errors.append(f"[semantic] Rule 5: final_rca_report marked generated but not on disk -> {data['final_rca_report'].get('path')}")

    # --- Rule 6: originating_stage attribution discipline (quality signal) ---
    # The originating_stage is the dimension the feature.md quality metric
    # aggregates. To keep that metric trustworthy, attributing a failure to
    # FEATURE_MD (or FEATURE_BUG) must rest on CONFIRMED/OBSERVED evidence and a
    # concrete, named deficiency — never on inference. This mirrors Rule 4 and
    # prevents feature.md from being blamed for a planner/coder/environment fault.
    stage = root_cause.get("originating_stage")
    if stage == "FEATURE_MD":
        if not (rc_cats & STRONG):
            errors.append(
                "[semantic] Rule 6: originating_stage=FEATURE_MD requires CONFIRMED/OBSERVED "
                "root_cause evidence (do not attribute a failure to feature.md on inference)"
            )
        if root_cause.get("confidence") in ("LOW", "UNKNOWN"):
            errors.append(
                f"[semantic] Rule 6: originating_stage=FEATURE_MD with "
                f"{root_cause.get('confidence')} confidence is not strong enough to count "
                "against feature.md quality"
            )
        if not (root_cause.get("feature_md_deficiency") or "").strip():
            errors.append(
                "[semantic] Rule 6: originating_stage=FEATURE_MD requires feature_md_deficiency "
                "naming the specific missing/wrong/ambiguous statement in feature.md "
                "(a vague 'the plan was wrong' is not an attribution)"
            )
    # Consistency: FEATURE_BUG classification and the FEATURE_BUG stage must agree
    # — a product bug is not a feature.md deficiency and vice versa.
    if classification == "FEATURE_BUG" and stage == "FEATURE_MD":
        errors.append(
            "[semantic] Rule 6: classification=FEATURE_BUG contradicts originating_stage=FEATURE_MD "
            "(a product bug is not a feature.md authoring defect); pick the stage the evidence supports"
        )

    # CONTINUE (fixable, non-final) should carry at least one fix suggestion
    if status == "CONTINUE" and classification == "FIXABLE":
        if not (data.get("fix_suggestions") or []):
            errors.append("[semantic] status CONTINUE + FIXABLE but no fix_suggestions were produced")

    # --- Rule 7: recovery-block consistency (feature-independent re-execution gate) ---
    # The FSM routes RCA -> CODING (re-execute) ONLY on recovery.action=RE_EXECUTE +
    # recoverable=true + a CODER/ENVIRONMENT stage + >=1 fix_suggestion. Enforce those
    # preconditions here so the re-execution route can never be entered on an
    # inconsistent artifact (correction #2: do not re-execute an unavailable env /
    # unsupported recovery; requirement #9: re-execution needs a justified plan).
    recovery = data.get("recovery")
    if isinstance(recovery, dict) and recovery.get("action") == "RE_EXECUTE":
        if recovery.get("recoverable") is not True:
            errors.append(
                "[semantic] Rule 7: recovery.action=RE_EXECUTE requires recoverable=true "
                "(an unrecoverable/unavailable environment must not request re-execution)"
            )
        if status != "CONTINUE":
            errors.append(
                "[semantic] Rule 7: recovery.action=RE_EXECUTE requires status=CONTINUE "
                "(re-execution is a continuation, not a terminal STOP)"
            )
        if stage not in ("CODER", "ENVIRONMENT"):
            errors.append(
                f"[semantic] Rule 7: recovery.action=RE_EXECUTE requires originating_stage "
                f"in CODER/ENVIRONMENT (got '{stage}') — re-execution only recovers an "
                "execution/collection-stage evidence gap"
            )
        if not (data.get("fix_suggestions") or []):
            errors.append(
                "[semantic] Rule 7: recovery.action=RE_EXECUTE requires >=1 fix_suggestion "
                "(a concrete, justified recovery plan — never a bare re-run)"
            )
        if classification == "FEATURE_BUG":
            errors.append(
                "[semantic] Rule 7: recovery.action=RE_EXECUTE contradicts classification=FEATURE_BUG "
                "(a confirmed product bug is not a recoverable evidence gap)"
            )

    # --- MEMORY-ATTENTION GATE (feature-independent) ---
    # Every Top-20 memory the RCA was given must be acknowledged (applied or
    # dismissed with a reason). Inert when memory is unavailable or nothing was
    # selected.
    errors += memory_attention.attention_violations(MISSION_DIR, "rca", data)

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
    ap = argparse.ArgumentParser(description="Validate Test RCA Analyzer input and/or output.")
    ap.add_argument("--input", type=Path, help="Path to test-rca-analyzer-input.json")
    ap.add_argument("--output", type=Path, help="Path to the RCA analyzer's structured output JSON")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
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
            status, errs = validate_input(args.input, args.iteration)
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
