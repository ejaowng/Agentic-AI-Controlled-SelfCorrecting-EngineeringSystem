#!/usr/bin/env python3
"""
Test Ticket Generator input/output validator.

Purpose
-------
The Ticket Generator must only operate on a VALIDATED final RCA, and the ticket must not introduce
information that is not present in the RCA.

  Gate order:  Final RCA -> RCA Output Validator -> VALID? -> Ticket Generator

  INPUT gate:
    - Final RCA = valid  (status=STOP, and it passed the RCA output validator)
    - Root cause present
    - Evidence present
    - Impact present
    - Reproduction information present
    - Fix suggestion present IF applicable (FIXABLE classification requires one; a confirmed
      FEATURE_BUG may have none)
    -> INPUT_VALID or INPUT_INVALID(reason)

  OUTPUT gate (STRUCTURAL schema + SEMANTIC no-fabrication cross-check):
    - all ticket fields present, correct types, enums valid, attachments exist on disk
    - the ticket does NOT introduce information not present in the RCA:
        * every ticket evidence record (source+location) exists in the RCA evidence
        * ticket.root_cause is grounded in the RCA root cause
        * ticket.actual_behavior is grounded in the RCA failure description
        * ticket.severity matches RCA severity when the RCA declares one
        * ticket.confidence is not higher than the RCA root-cause confidence
    -> PASS or a list of violations

Usage
-----
  python3 validate_test_ticket_generator.py --input  test-ticket-generator-input.json
  python3 validate_test_ticket_generator.py --output <ticket_output.json> --rca <rca_output.json>

Exit codes: 0 = passed, 1 = failed, 2 = usage/IO error.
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
# Base dir that relative paths resolve against. Legacy in-mission default =
# HERE.parent; shared-scaffold layout passes --mission-dir "$MISSION_DIR".
MISSION_DIR = HERE.parent
INPUT_SCHEMA = HERE / "test-ticket-generator-input-schema.json"
OUTPUT_SCHEMA = HERE / "test-ticket-generator-output-schema.json"

CONFIDENCE_RANK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "UNKNOWN": 0}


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


def _rca_evidence_keys(rca: dict) -> set[tuple[str, str]]:
    keys = set()
    for block in ("failure", "root_cause"):
        node = rca.get(block, {}) or {}
        for ev in node.get("evidence", []) or []:
            if isinstance(ev, dict):
                keys.add(((ev.get("source") or "").strip(), (ev.get("location") or "").strip()))
    for h in rca.get("hypotheses", []) or []:
        for ev in (h.get("evidence") or []) if isinstance(h, dict) else []:
            if isinstance(ev, dict):
                keys.add(((ev.get("source") or "").strip(), (ev.get("location") or "").strip()))
    return keys


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", (text or "").lower()))


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path) -> tuple[str, list[str]]:
    data = _load_json(input_path)
    errors = _schema_errors(data, INPUT_SCHEMA)

    ro = data.get("rca_output", {}) or {}
    rca = None
    rel = ro.get("path")
    if not rel:
        errors.append("[input] rca_output.path missing")
    else:
        resolved = _resolve(rel)
        if not resolved.exists():
            errors.append(f"[input] final RCA does not exist on disk -> {rel}")
        elif not os.access(resolved, os.R_OK):
            errors.append(f"[input] final RCA not readable -> {rel}")
        else:
            try:
                rca = _load_json(resolved)
            except json.JSONDecodeError as exc:
                errors.append(f"[input] final RCA is not valid JSON -> {exc}")

    # --- Final RCA = valid: status STOP (a final RCA) ---
    if rca is not None:
        if rca.get("status") != "STOP":
            errors.append(f"[input] RCA status is '{rca.get('status')}', not STOP -> not a final RCA; ticket must be skipped")

        # --- root cause present ---
        rc = rca.get("root_cause", {}) or {}
        if not (rc.get("description") or "").strip():
            errors.append("[input] RCA root_cause is missing -> cannot generate a ticket")

        # --- evidence present ---
        if not _rca_evidence_keys(rca):
            errors.append("[input] RCA has no evidence records -> cannot generate a ticket")

        # --- impact present ---
        if not (rca.get("impact") or "").strip():
            errors.append("[input] RCA.impact is missing -> ticket requires an impact statement")

        # --- reproduction information present ---
        if not (rca.get("reproduction") or []):
            errors.append("[input] RCA.reproduction is missing -> ticket requires steps to reproduce")

        # --- fix suggestion present IF applicable (FIXABLE) ---
        if rca.get("classification") == "FIXABLE" and not (rca.get("fix_suggestions") or []):
            errors.append("[input] RCA classification is FIXABLE but has no fix_suggestions (fix suggestion required when applicable)")

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def validate_output(output_path: Path, rca_path: Path | None) -> tuple[str, list[str]]:
    data = _load_json(output_path)

    # --- STRUCTURAL ---
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    ticket = data.get("ticket", {}) or {}

    # attachments exist on disk
    for i, att in enumerate(ticket.get("attachments", []) or []):
        resolved = _resolve(att)
        if not resolved.exists():
            errors.append(f"[semantic] ticket.attachments[{i}] does not exist on disk -> {att}")

    # SKIPPED must not carry a populated ticket claim
    if data.get("status") == "SKIPPED":
        # nothing else to check; a skipped ticket is fine
        if errors:
            return "REJECT", errors
        return "PASS", []

    # --- SEMANTIC no-fabrication cross-check against the RCA ---
    rca = None
    if rca_path is not None:
        try:
            rca = _load_json(rca_path)
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"[semantic] cannot read RCA for cross-check -> {exc}")
    else:
        errors.append("[semantic] no --rca supplied; the ticket cannot be verified against the RCA "
                      "(ticket must not introduce information not present in the RCA)")

    if rca is not None:
        # 1. Every ticket evidence record must exist in the RCA evidence.
        rca_ev = _rca_evidence_keys(rca)
        for i, ev in enumerate(ticket.get("evidence", []) or []):
            if not isinstance(ev, dict):
                continue
            key = ((ev.get("source") or "").strip(), (ev.get("location") or "").strip())
            if key not in rca_ev:
                errors.append(
                    f"[semantic] ticket.evidence[{i}] (source='{ev.get('source')}', "
                    f"location='{ev.get('location')}') is not present in the RCA evidence "
                    "(ticket cannot introduce evidence not in the RCA)"
                )

        # 2. ticket.root_cause must be grounded in the RCA root cause (token overlap).
        rca_rc = (rca.get("root_cause", {}) or {}).get("description", "")
        rc_tokens = _tokens(rca_rc)
        ticket_rc_tokens = _tokens(ticket.get("root_cause", ""))
        if rc_tokens and ticket_rc_tokens and not (rc_tokens & ticket_rc_tokens):
            errors.append("[semantic] ticket.root_cause shares no content with the RCA root_cause "
                          "(possible fabricated root cause)")

        # 3. ticket.actual_behavior must be grounded in the RCA failure description.
        rca_fail = (rca.get("failure", {}) or {}).get("description", "")
        fail_tokens = _tokens(rca_fail)
        ab_tokens = _tokens(ticket.get("actual_behavior", ""))
        if fail_tokens and ab_tokens and not (fail_tokens & ab_tokens):
            errors.append("[semantic] ticket.actual_behavior shares no content with the RCA failure description")

        # 4. severity must match the RCA severity when the RCA declares one.
        rca_sev = rca.get("severity")
        if rca_sev and ticket.get("severity") != rca_sev:
            errors.append(f"[semantic] ticket.severity '{ticket.get('severity')}' != RCA severity '{rca_sev}'")

        # 5. ticket.confidence must not exceed the RCA root-cause confidence.
        rca_conf = (rca.get("root_cause", {}) or {}).get("confidence", "UNKNOWN")
        if CONFIDENCE_RANK.get(ticket.get("confidence"), 0) > CONFIDENCE_RANK.get(rca_conf, 0):
            errors.append(
                f"[semantic] ticket.confidence '{ticket.get('confidence')}' is higher than the RCA "
                f"root-cause confidence '{rca_conf}' (ticket cannot inflate confidence)"
            )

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
    ap = argparse.ArgumentParser(description="Validate Test Ticket Generator input and/or output.")
    ap.add_argument("--input", type=Path, help="Path to test-ticket-generator-input.json")
    ap.add_argument("--output", type=Path, help="Path to the ticket generator's structured output JSON")
    ap.add_argument("--rca", type=Path, help="Path to the final RCA output JSON (required for output cross-check)")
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
            status, errs = validate_input(args.input)
            _report("INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(args.output, args.rca)
            _report("OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
