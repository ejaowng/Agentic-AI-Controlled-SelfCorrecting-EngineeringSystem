#!/usr/bin/env python3
"""
Command Schema Validator (BLOCKING per-command well-formedness gate).

Purpose
-------
The first of the three per-command gates in the Test Coder's Command Execution Sub-Loop. It answers
ONLY one question:

        "Did the Test Coder produce a structurally valid command object?"

It is NOT safety (that is validate_command_security.py) and NOT plan alignment (that is the passive
validate_command_integrity.py). It validates a single command contract against
command-contract-schema.json and a few deterministic sanity rules that a JSON-Schema cannot express:

  * exactly ONE command (no chained/multi-statement scripts)
  * command is non-empty after trimming
  * sequence, when provided both on the CLI and in the object, agree

This is a BLOCKING gate: on REJECT the command MUST NOT execute; the Coder regenerates the command
object. There is no separate input/output distinction here — the command contract IS the artifact,
so it is validated with --input (the term "input" is kept for CLI symmetry with the other gates).

Usage
-----
  python3 validate_command.py --input validation/command-contract.json [--iteration 1] [--sequence 7]

Exit codes: 0 = valid, 1 = rejected, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    print("ERROR: jsonschema is required (pip install jsonschema).", file=sys.stderr)
    sys.exit(2)

HERE = Path(__file__).resolve().parent
CONTRACT_SCHEMA = HERE / "command-contract-schema.json"

# Shell/moshell statement separators that would indicate more than one command.
_MULTI_STATEMENT = re.compile(r"(;|&&|\|\||\n)")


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


def validate_contract(path: Path, iteration: int | None, sequence: int | None) -> tuple[str, list[str]]:
    data = _load_json(path)
    errors = _schema_errors(data, CONTRACT_SCHEMA)

    command = (data.get("command") or "").strip()
    if not command:
        errors.append("[semantic] command is empty after trimming")
    elif _MULTI_STATEMENT.search(command):
        errors.append(
            "[semantic] command contains a statement separator (; && || or newline) -> exactly ONE command per contract"
        )

    # affected_mos should be present for anything that names an MO; a set/modify with no
    # affected_mos cannot be MO-scope-checked downstream, so require at least one for modify intents.
    intent = data.get("execution_intent")
    affected = data.get("affected_mos") or []
    if intent in ("modify_state", "setup", "teardown") and not affected:
        errors.append(
            f"[semantic] execution_intent='{intent}' must declare at least one affected_mos entry so the Security Validator can MO-scope it"
        )

    if sequence is not None and isinstance(data.get("sequence"), int) and data.get("sequence") != sequence:
        errors.append(f"[semantic] contract sequence {data.get('sequence')} != --sequence {sequence}")

    if errors:
        return "REJECT", errors
    return "VALID", []


def _report(title: str, status: str, errors: list[str]) -> None:
    print(f"=== {title}: {status} ===")
    if errors:
        for e in errors:
            print(f"  - {e}")
    else:
        print("  (no violations)")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate a single Test Coder command contract (well-formedness).")
    ap.add_argument("--input", type=Path, required=True, help="Path to the command contract JSON.")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--sequence", type=int, help="1-based command sequence within the sub-loop.")
    args = ap.parse_args()

    try:
        status, errs = validate_contract(args.input, args.iteration, args.sequence)
        _report("COMMAND SCHEMA VALIDATION", status, errs)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if status == "VALID" else 1


if __name__ == "__main__":
    sys.exit(main())
