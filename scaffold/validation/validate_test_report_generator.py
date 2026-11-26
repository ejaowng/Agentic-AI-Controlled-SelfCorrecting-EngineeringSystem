#!/usr/bin/env python3
"""
Test Report Generator input/output validator.

Purpose
-------
The Report Generator only runs when the Analyzer returned PASS. The risk is that it invents a
"successful" report that is not backed by the analyzer verdict/evidence. These gates prevent that:

  INPUT gate (Analyzer PASS -> Report Generator Input Validator):
    - analyzer verdict = PASS (read from the analyzer output on disk)
    - all required evidence exists (every mandatory analyzer claim is satisfied AND evidenced)
    - all pass criteria are satisfied (and each maps to a real analyzer claim)
    - report template exists (knowledge/template.pptx)
    - test plan exists
    - test execution information exists
    -> emits INPUT_VALID or INPUT_INVALID(reason)

  OUTPUT gate (Report Generator -> Report Output Validator):
    - STRUCTURAL: valid JSON, all mandatory report sections present, correct types, enums valid.
        Sections: Test Case ID, Test Objective, Environment, Configuration, Procedure,
        Expected Result, Actual Result, PASS/FAIL, Evidence, Conclusion.
    - SEMANTIC cross-check (prevents inventing a successful result):
        * Report PASS   -> Analyzer PASS?           (verdicts must match)
        * Report evidence -> Same evidence as Analyzer?  (report evidence subset of analyzer evidence)
        * report.pptx exists on disk
    -> emits PASS or a list of violations

Usage
-----
  python3 validate_test_report_generator.py --input  test-report-generator-input.json  [--iteration 1]
  python3 validate_test_report_generator.py --output <report_output.json> --analyzer <analyzer_output.json> [--iteration 1]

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
# Base dir that relative paths resolve against. Legacy in-mission default =
# HERE.parent; shared-scaffold layout passes --mission-dir "$MISSION_DIR".
MISSION_DIR = HERE.parent
INPUT_SCHEMA = HERE / "test-report-generator-input-schema.json"
OUTPUT_SCHEMA = HERE / "test-report-generator-output-schema.json"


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


def _verify_file(label: str, node: dict, errors: list[str], require_non_empty: bool) -> None:
    rel = node.get("path")
    if not rel:
        errors.append(f"[input] {label}: missing path")
        return
    resolved = _resolve(rel)
    if not resolved.exists():
        errors.append(f"[input] {label}: file does not exist on disk -> {rel}")
        return
    if not os.access(resolved, os.R_OK):
        errors.append(f"[input] {label}: file not readable -> {rel}")
        return
    if require_non_empty and resolved.stat().st_size == 0:
        errors.append(f"[input] {label}: file is empty -> {rel}")


def _evidence_key(ev: dict) -> tuple[str, str]:
    return ((ev.get("source") or "").strip(), (ev.get("location") or "").strip())


def _analyzer_evidence_set(analyzer: dict) -> set[tuple[str, str]]:
    keys = set()
    for c in analyzer.get("claims", []) or []:
        if not isinstance(c, dict):
            continue
        for ev in c.get("evidence", []) or []:
            if isinstance(ev, dict):
                keys.add(_evidence_key(ev))
    return keys


def _analyzer_claim_texts(analyzer: dict) -> set[str]:
    return {
        (c.get("claim") or "").strip()
        for c in analyzer.get("claims", []) or []
        if isinstance(c, dict)
    }


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path, iteration: int | None) -> tuple[str, list[str]]:
    data = _load_json(input_path)
    errors = _schema_errors(data, INPUT_SCHEMA)

    cur_iter = iteration if iteration is not None else data.get("iteration")
    if cur_iter is not None and data.get("iteration") is not None and data.get("iteration") != cur_iter:
        errors.append(f"[input] declared iteration {data.get('iteration')} != current iteration {cur_iter}")

    # --- files exist on disk ---
    ao = data.get("analyzer_output", {}) or {}
    analyzer = None
    ao_rel = ao.get("path")
    if not ao_rel:
        errors.append("[input] analyzer_output.path missing")
    else:
        resolved = _resolve(ao_rel)
        if not resolved.exists():
            errors.append(f"[input] analyzer output does not exist on disk -> {ao_rel}")
        elif not os.access(resolved, os.R_OK):
            errors.append(f"[input] analyzer output not readable -> {ao_rel}")
        else:
            try:
                analyzer = _load_json(resolved)
            except json.JSONDecodeError as exc:
                errors.append(f"[input] analyzer output is not valid JSON -> {exc}")

    _verify_file("template", data.get("template", {}) or {}, errors, require_non_empty=True)
    _verify_file("test_plan", data.get("test_plan", {}) or {}, errors, require_non_empty=True)

    te = data.get("test_execution", {}) or {}
    te_rel = te.get("path")
    if te_rel:
        resolved = _resolve(te_rel)
        if not resolved.exists():
            errors.append(f"[input] test_execution file does not exist on disk -> {te_rel}")

    # --- analyzer verdict = PASS (live, from the analyzer file) ---
    if analyzer is not None:
        if analyzer.get("verdict") != "PASS" or analyzer.get("status") != "PASS":
            errors.append(
                f"[input] analyzer verdict/status is not PASS "
                f"(verdict={analyzer.get('verdict')}, status={analyzer.get('status')}) "
                "-> report generator must not run"
            )

        # --- all required evidence exists: every mandatory claim satisfied AND evidenced ---
        for c in analyzer.get("claims", []) or []:
            if not isinstance(c, dict) or not c.get("mandatory", True):
                continue
            if c.get("result") is not True:
                errors.append(f"[input] analyzer mandatory claim '{c.get('claim')}' is not satisfied")
            good = [e for e in (c.get("evidence") or []) if isinstance(e, dict) and (e.get("source") or "").strip()]
            if not good:
                errors.append(f"[input] analyzer mandatory claim '{c.get('claim')}' has no evidence")

        # --- pass criteria map to real analyzer claims ---
        claim_texts = _analyzer_claim_texts(analyzer)
        for i, pc in enumerate(data.get("pass_criteria", []) or []):
            if not isinstance(pc, dict):
                continue
            ref = (pc.get("analyzer_claim") or "").strip()
            if ref not in claim_texts:
                errors.append(
                    f"[input] pass_criteria[{i}] references analyzer_claim '{ref}' "
                    "which does not exist in the analyzer output (cannot invent a satisfied criterion)"
                )

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def validate_output(output_path: Path, analyzer_path: Path | None, iteration: int | None) -> tuple[str, list[str]]:
    data = _load_json(output_path)

    # --- STRUCTURAL ---
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    cur_iter = iteration if iteration is not None else data.get("iteration")
    if cur_iter is not None and data.get("iteration") != cur_iter:
        errors.append(f"[semantic] output iteration {data.get('iteration')} != current iteration {cur_iter}")

    report = data.get("report", {}) or {}

    # report.pptx exists on disk
    rf = data.get("report_file", {}) or {}
    if rf.get("generated") is True:
        resolved = _resolve(rf.get("path", ""))
        if not resolved.exists():
            errors.append(f"[semantic] report_file marked generated but does not exist on disk -> {rf.get('path')}")

    # internal consistency: top-level status vs report verdict
    if data.get("status") == "PASS" and report.get("verdict") != "PASS":
        errors.append(f"[semantic] status PASS but report.verdict is '{report.get('verdict')}'")

    # --- SEMANTIC cross-check against the analyzer ---
    analyzer = None
    if analyzer_path is not None:
        try:
            analyzer = _load_json(analyzer_path)
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"[semantic] cannot read analyzer output for cross-check -> {exc}")

    if analyzer is not None:
        # Report PASS -> Analyzer PASS?
        if report.get("verdict") == "PASS" and analyzer.get("verdict") != "PASS":
            errors.append(
                f"[semantic] Report verdict PASS but Analyzer verdict is '{analyzer.get('verdict')}' "
                "(report must not invent a successful result)"
            )
        if data.get("status") == "PASS" and analyzer.get("status") != "PASS":
            errors.append(
                f"[semantic] Report status PASS but Analyzer status is '{analyzer.get('status')}'"
            )

        # Report evidence -> Same evidence as Analyzer? (report evidence subset of analyzer evidence)
        analyzer_ev = _analyzer_evidence_set(analyzer)
        for i, ev in enumerate(data.get("evidence", []) or []):
            if not isinstance(ev, dict):
                continue
            if _evidence_key(ev) not in analyzer_ev:
                errors.append(
                    f"[semantic] report evidence[{i}] (source='{ev.get('source')}', "
                    f"location='{ev.get('location')}') is not present in the analyzer evidence "
                    "(report cannot fabricate evidence)"
                )
    else:
        errors.append("[semantic] no --analyzer output supplied; cross-check (Report PASS -> Analyzer PASS, "
                      "same evidence) could not be performed")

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
    ap = argparse.ArgumentParser(description="Validate Test Report Generator input and/or output.")
    ap.add_argument("--input", type=Path, help="Path to test-report-generator-input.json")
    ap.add_argument("--output", type=Path, help="Path to the report generator's structured output JSON")
    ap.add_argument("--analyzer", type=Path, help="Path to the analyzer output JSON (required for output cross-check)")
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
            status, errs = validate_output(args.output, args.analyzer, args.iteration)
            _report("OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
