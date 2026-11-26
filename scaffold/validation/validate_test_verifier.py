#!/usr/bin/env python3
"""
Test Verifier input/output validator.

Purpose
-------
The Test Verifier is an ENGINEERING-CONFIDENCE GATE for the Test Analyzer. The Analyzer explores
and interprets evidence (LLM / exploratory) and owns ALL log parsing and evidence extraction. This
gate then INDEPENDENTLY and DETERMINISTICALLY checks whether the Analyzer's conclusion is internally
consistent, contract-complete, and free of self-contradiction. The core principle:

        LLM discovers  ->  deterministic code verifies  ->  workflow trusts only verified analysis.

This is NOT an LLM agent: no prompt, no constraints/context, no generative reasoning. It does NOT
re-parse the trace — log reading stays with the Analyzer. It checks the Analyzer's structured output
against the test contract and against itself.

The gate does NOT generate a new test conclusion. It COPIES the Analyzer's verdict through
(analyzer_verdict) and reports only the RELIABILITY of that verdict
(verification_status ∈ {RELIABLE, UNRELIABLE, INCONCLUSIVE}). The key concept is "reliable", not
"correct".

  INPUT gate (run BEFORE the reliability verdict is rendered):
    - analyzer output exists on disk, belongs to the current iteration, carries a verdict
    - test contract (test plan) exists and declares the mandatory criteria
    - coder execution evidence exists
    - the log the Analyzer cited exists, is readable and non-empty (existence only — NOT parsed here)
    -> emits INPUT_VALID or INPUT_INVALID(reason)

  OUTPUT gate (run AFTER the structured reliability verdict is produced):
    SCOPE NOTE: this gate assumes the ANALYZER OUTPUT GATE (validate_test_analyzer.py --output)
    already validated the analyzer artifact's internal well-formedness (schema, No-evidence ->
    No-PASS, status<->verdict, evidence record shape, confidence sanity). To avoid DUPLICATING that
    gate, this gate checks ONLY the independent things the analyzer gate cannot:
        * analyzer_verdict was COPIED UNCHANGED from the real analyzer output (--analyzer), and
          every referenced claim actually exists there (the gate invents no claims / no verdict)
        * CONTRACT-COMPLETENESS (--contract): every pass_criteria[].criterion in the real test plan
          maps to an analyzer claim; RELIABLE requires every plan criterion to be VERIFIED. The
          analyzer gate only checks the analyzer against itself, never against the external contract.
        * the RELIABILITY / ROUTING decision (verification_status + status), which the analyzer gate
          has no notion of: any FAILED MANDATORY claim -> UNRELIABLE; analyzer_verdict INCONCLUSIVE
          -> INCONCLUSIVE; status=PASS iff analyzer_verdict=PASS AND verification_status=RELIABLE.
    -> emits PASS or a list of violations

Usage
-----
  python3 validate_test_verifier.py --input  test-verifier-input.json  [--iteration 1] [--analyzer <analyzer_output.json>]
  python3 validate_test_verifier.py --output <verifier_output.json>     [--iteration 1] [--analyzer <analyzer_output.json>] [--contract <test-plan.json>]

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
# Shared-scaffold layout: honor $MISSION_DIR when set; fall back to the legacy
# in-mission layout (the scaffold's parent) only when it is not provided.
MISSION_DIR = Path(os.environ["MISSION_DIR"]).resolve() if os.environ.get("MISSION_DIR") else HERE.parent
INPUT_SCHEMA = HERE / "test-verifier-input-schema.json"
OUTPUT_SCHEMA = HERE / "test-verifier-output-schema.json"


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


def _load_analyzer(rel_or_path: str | None) -> tuple[dict | None, str | None]:
    """Load the real analyzer output referenced by the Verifier, if reachable."""
    if not rel_or_path:
        return None, None
    resolved = _resolve(rel_or_path)
    if not resolved.exists():
        return None, f"analyzer output does not exist on disk -> {rel_or_path}"
    try:
        return _load_json(resolved), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"analyzer output not readable/parseable -> {rel_or_path}: {exc}"


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path, iteration: int | None, analyzer_arg: str | None) -> tuple[str, list[str]]:
    """Return ("INPUT_VALID", []) or ("INPUT_INVALID", [reasons...])."""
    data = _load_json(input_path)
    errors = _schema_errors(data, INPUT_SCHEMA)

    cur_iter = iteration if iteration is not None else data.get("iteration")

    # --- analyzer output: exists on disk, belongs to current iteration, carries a verdict ---
    ao = data.get("analyzer_output", {}) or {}
    # --analyzer overrides the declared path when provided (workflow passes the real path).
    ao_path = analyzer_arg or ao.get("path")
    if not ao_path:
        errors.append("[input] analyzer_output.path missing -> nothing to verify")
    else:
        resolved = _resolve(ao_path)
        if not resolved.exists():
            errors.append(f"[input] analyzer output does not exist on disk -> {ao_path}")
        elif not os.access(resolved, os.R_OK):
            errors.append(f"[input] analyzer output not readable -> {ao_path}")
        else:
            try:
                ao_disk = _load_json(resolved)
            except (OSError, json.JSONDecodeError) as exc:
                ao_disk = None
                errors.append(f"[input] analyzer output not parseable -> {ao_path}: {exc}")
            if ao_disk is not None:
                if cur_iter is not None and ao_disk.get("iteration") is not None and ao_disk.get("iteration") != cur_iter:
                    errors.append(f"[input] analyzer output iteration {ao_disk.get('iteration')} != current iteration {cur_iter}")
                if ao_disk.get("verdict") is None and ao_disk.get("status") is None:
                    errors.append("[input] analyzer output carries neither verdict nor status -> nothing to verify")

    if cur_iter is not None and ao.get("iteration") is not None and ao.get("iteration") != cur_iter:
        errors.append(f"[input] declared analyzer_output.iteration {ao.get('iteration')} != current iteration {cur_iter}")

    # --- test contract: exists on disk, declares mandatory criteria ---
    tc = data.get("test_contract", {}) or {}
    tc_path = tc.get("path")
    if not tc_path:
        errors.append("[input] test_contract.path missing -> no contract to verify claims against")
    else:
        resolved = _resolve(tc_path)
        if not resolved.exists():
            errors.append(f"[input] test contract does not exist on disk -> {tc_path}")
        elif not os.access(resolved, os.R_OK):
            errors.append(f"[input] test contract not readable -> {tc_path}")

    # --- coder execution evidence: exists on disk ---
    te = data.get("test_execution", {}) or {}
    te_path = te.get("path")
    if te_path:
        resolved = _resolve(te_path)
        if not resolved.exists():
            errors.append(f"[input] coder execution output does not exist on disk -> {te_path}")

    # --- log the Analyzer cited: exists / readable / non-empty ---
    log = data.get("log", {}) or {}
    log_rel = log.get("path")
    if not log_rel:
        errors.append("[input] log.path missing -> cannot re-check cited evidence")
    else:
        resolved = _resolve(log_rel)
        if not resolved.exists():
            errors.append(f"[input] cited log does not exist on disk -> {log_rel}")
        elif not os.access(resolved, os.R_OK):
            errors.append(f"[input] cited log not readable -> {log_rel}")
        elif resolved.stat().st_size == 0:
            errors.append(f"[input] cited log is empty -> {log_rel}")

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def _plan_criteria(contract_arg: str | None) -> tuple[list[str], str | None]:
    """Read pass_criteria[].criterion from the real test plan, if reachable."""
    if not contract_arg:
        return [], None
    resolved = _resolve(contract_arg)
    if not resolved.exists():
        return [], f"test contract does not exist on disk -> {contract_arg}"
    try:
        plan = _load_json(resolved)
    except (OSError, json.JSONDecodeError) as exc:
        return [], f"test contract not readable/parseable -> {contract_arg}: {exc}"
    crits = [
        (c.get("criterion") or "").strip()
        for c in (plan.get("pass_criteria") or [])
        if isinstance(c, dict) and (c.get("criterion") or "").strip()
    ]
    return crits, None


def validate_output(
    output_path: Path,
    iteration: int | None,
    analyzer_arg: str | None,
    contract_arg: str | None,
) -> tuple[str, list[str]]:
    """Return ("PASS", []) or ("REJECT", [violations...]).

    Scope note: this gate assumes the ANALYZER OUTPUT GATE (validate_test_analyzer.py --output)
    has already validated the analyzer artifact's internal well-formedness (schema, No-evidence
    -> No-PASS, status<->verdict, evidence record shape, confidence sanity). To avoid duplicating
    that work, this gate checks ONLY what the analyzer gate cannot:
      1) analyzer_verdict copied through unchanged (no invented verdict);
      2) CONTRACT-COMPLETENESS: every pass_criteria[].criterion in the real test plan maps to an
         analyzer claim (the analyzer gate checks the analyzer against itself, never against the
         external contract);
      3) the RELIABILITY / ROUTING decision (verification_status + status), which the analyzer gate
         has no notion of.
    """
    data = _load_json(output_path)

    # --- STRUCTURAL validation (schema) — verifier artifact shape only ---
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    status = data.get("status")
    analyzer_verdict = data.get("analyzer_verdict")
    verification_status = data.get("verification_status")
    verified = data.get("verified_claims", []) or []
    failed = data.get("failed_claims", []) or []
    evidence_validation = data.get("evidence_validation")

    cur_iter = iteration if iteration is not None else data.get("iteration")
    if cur_iter is not None and data.get("iteration") != cur_iter:
        errors.append(f"[semantic] output iteration {data.get('iteration')} != current iteration {cur_iter}")

    # --- (1) cross-check against the REAL analyzer output: verdict copied, claims not invented ---
    analyzer, a_err = _load_analyzer(analyzer_arg)
    analyzer_claims: set[str] = set()
    if analyzer_arg:
        if a_err:
            errors.append(f"[semantic] {a_err}")
        elif analyzer is not None:
            a_verdict = analyzer.get("verdict")
            if a_verdict is not None and analyzer_verdict != a_verdict:
                errors.append(
                    f"[semantic] analyzer_verdict '{analyzer_verdict}' does not match the real analyzer verdict "
                    f"'{a_verdict}' (the gate must copy the verdict through, not override it)"
                )
            analyzer_claims = {(c.get("claim") or "").strip() for c in (analyzer.get("claims") or []) if isinstance(c, dict)}
            for i, vc in enumerate(verified):
                claim = (vc.get("analyzer_claim") or "").strip()
                if claim and claim not in analyzer_claims:
                    errors.append(f"[semantic] verified_claims[{i}] references a claim not present in the analyzer output: '{claim}'")
            for i, fc in enumerate(failed):
                claim = (fc.get("analyzer_claim") or "").strip()
                if claim and claim not in analyzer_claims and fc.get("failed_check") != "claim_missing":
                    errors.append(f"[semantic] failed_claims[{i}] references a claim not present in the analyzer output: '{claim}'")

    # --- (2) CONTRACT-COMPLETENESS: every plan pass criterion maps to a verified analyzer claim ---
    #     This is the INDEPENDENT check the analyzer output gate cannot perform.
    plan_crits, c_err = _plan_criteria(contract_arg)
    if contract_arg:
        if c_err:
            errors.append(f"[semantic] {c_err}")
        elif not plan_crits:
            errors.append("[semantic] test contract has no pass_criteria to verify completeness against")
        else:
            verified_texts = {(vc.get("analyzer_claim") or "").strip() for vc in verified}
            failed_texts = {(fc.get("analyzer_claim") or "").strip() for fc in failed}

            import re

            _STOP = {
                "the", "a", "an", "is", "are", "was", "were", "not", "no", "of", "for", "to", "on",
                "in", "and", "or", "with", "as", "that", "this", "during", "any", "all", "be", "been",
                "configured", "occurs", "remains", "enforced",
            }

            def _tokens(text: str) -> set[str]:
                # salient tokens: lowercased words >=3 chars plus cell-id fragments like 0001_11
                raw = re.findall(r"[A-Za-z0-9_]+", (text or "").lower())
                return {t for t in raw if len(t) >= 3 and t not in _STOP}

            def _mapped(crit: str, pool: set[str]) -> bool:
                # a criterion "maps" to a claim if they share enough salient tokens. Any shared
                # identifier fragment (contains a digit, e.g. a cell id) OR >=2 shared keywords
                # counts as a match — tolerant to wording differences, strict on subject.
                ct = _tokens(crit)
                for t in pool:
                    if not t:
                        continue
                    shared = ct & _tokens(t)
                    if any(any(ch.isdigit() for ch in s) for s in shared):
                        return True
                    if len(shared) >= 2:
                        return True
                return False

            for crit in plan_crits:
                mapped_verified = _mapped(crit, verified_texts)
                mapped_failed = _mapped(crit, failed_texts)
                mapped_analyzer = _mapped(crit, analyzer_claims) if analyzer_claims else True
                if not (mapped_verified or mapped_failed):
                    errors.append(
                        f"[semantic] contract-completeness: pass criterion not mapped to any verified/failed claim: '{crit}'"
                    )
                elif analyzer_claims and not mapped_analyzer:
                    errors.append(
                        f"[semantic] contract-completeness: pass criterion '{crit}' is not backed by any analyzer claim"
                    )
                # RELIABLE requires every plan criterion to be VERIFIED (not merely failed/missing).
                if verification_status == "RELIABLE" and not mapped_verified:
                    errors.append(
                        f"[semantic] verification_status=RELIABLE but mandatory pass criterion not verified: '{crit}'"
                    )

    # --- (3) RELIABILITY / ROUTING decision (the analyzer gate has no notion of this) ---
    def _has_failed_mandatory() -> bool:
        return any(isinstance(fc, dict) and fc.get("mandatory", True) for fc in failed)

    if verification_status == "RELIABLE" and _has_failed_mandatory():
        errors.append("[semantic] verification_status=RELIABLE but at least one MANDATORY claim is in failed_claims (a failed mandatory claim forces UNRELIABLE)")
    if verification_status == "RELIABLE" and evidence_validation not in (None, "PASS"):
        errors.append(f"[semantic] verification_status=RELIABLE but evidence_validation='{evidence_validation}' (RELIABLE requires evidence_validation=PASS)")
    if evidence_validation == "PASS" and _has_failed_mandatory():
        errors.append("[semantic] evidence_validation=PASS but a MANDATORY claim is in failed_claims")
    if analyzer_verdict == "INCONCLUSIVE" and verification_status != "INCONCLUSIVE":
        errors.append(f"[semantic] analyzer_verdict=INCONCLUSIVE but verification_status='{verification_status}' (must be INCONCLUSIVE)")
    if verification_status == "UNRELIABLE" and not failed:
        errors.append("[semantic] verification_status=UNRELIABLE but failed_claims is empty (an UNRELIABLE result must name the failed check)")

    # status routing consistency
    should_pass = (analyzer_verdict == "PASS" and verification_status == "RELIABLE")
    if should_pass and status != "PASS":
        errors.append("[semantic] analyzer_verdict=PASS AND verification_status=RELIABLE requires status=PASS")
    if not should_pass and status == "PASS":
        errors.append(
            f"[semantic] status=PASS requires analyzer_verdict=PASS AND verification_status=RELIABLE "
            f"(got analyzer_verdict='{analyzer_verdict}', verification_status='{verification_status}')"
        )
    if status not in ("PASS", "CONTINUE"):
        errors.append("[semantic] status must be one of PASS | CONTINUE")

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
    ap = argparse.ArgumentParser(description="Validate Test Verifier input and/or output.")
    ap.add_argument("--input", type=Path, help="Path to test-verifier-input.json")
    ap.add_argument("--output", type=Path, help="Path to the verifier's structured reliability verdict JSON")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--analyzer", type=str, help="Path to the real analyzer output for cross-checking.")
    ap.add_argument("--contract", type=str, help="Path to the real test plan (results/test-plan.json) for contract-completeness.")
    ap.add_argument(
        "--mission-dir",
        type=Path,
        default=None,
        help="Base directory that relative paths resolve against. Required under the "
        "shared-scaffold layout (pass $MISSION_DIR, as with fsm.py and the other "
        "validators). Defaults to the validator's parent dir for the legacy in-mission layout.",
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
            status, errs = validate_input(args.input, args.iteration, args.analyzer)
            _report("INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(args.output, args.iteration, args.analyzer, args.contract)
            _report("OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
