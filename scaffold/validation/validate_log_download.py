#!/usr/bin/env python3
"""
Log Download Attempt validator (workflow §3.D — Graceful-Failure Boundary).

Purpose
-------
The log download is the first external-script boundary the Test Analyzer depends on. Under the
Graceful Failure Principle a download failure must become STRUCTURED, ROUTABLE EVIDENCE, never a
workflow crash. This validator enforces that the per-attempt record the orchestrator persists at
`results/log-download-attempt_{iteration}.json` is well-formed and internally consistent, so the
Analyzer/Verifier/RCA can trust it.

The separation this validator protects:
    exit_code   = execution health (did the process run/crash?)
    success     = business outcome (did the download achieve its goal?)
    routing     = a deterministic orchestrator decision derived from BOTH, never exit_code alone.

  OUTPUT gate (run AFTER the orchestrator writes the record):
    - STRUCTURAL validation (JSON schema): valid JSON, all fields present, correct types/enums.
    - SEMANTIC validation (does it make engineering sense?):
        * status <-> success consistency (SUCCEEDED<->true, FAILED<->false)
        * success=true  => every chain flag true, error_type absent, local file exists+non-empty
        * success=false => at least one chain flag false AND error_type present (classified)
        * SCRIPT_EXECUTION_ERROR is consistent with a non-zero/absent exit_code
        * PESSIMISTIC DEFAULT: an invalid/malformed record is treated as a FAILED download, not
          silently "good" (unknown => not-good).
    -> emits PASS or a list of violations

Usage
-----
  python3 validate_log_download.py --output results/log-download-attempt_1.json [--iteration 1]

Exit codes: 0 = validation passed, 1 = failed, 2 = usage/IO error.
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
MISSION_DIR = HERE.parent
OUTPUT_SCHEMA = HERE / "log-download-attempt-schema.json"

_CHAIN_FLAGS = (
    "connection_succeeded",
    "remote_file_exists",
    "download_completed",
    "decompression_succeeded",
    "local_file_exists",
    "local_file_non_empty",
)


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


def validate_output(output_path: Path, iteration: int | None) -> tuple[str, list[str]]:
    """Return ("PASS", []) or ("REJECT", [violations...])."""
    data = _load_json(output_path)

    # --- STRUCTURAL validation (schema) ---
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    status = data.get("status")
    success = data.get("success")
    exit_code = data.get("exit_code")
    error_type = data.get("error_type")

    cur_iter = iteration if iteration is not None else data.get("iteration")
    if cur_iter is not None and data.get("iteration") != cur_iter:
        errors.append(f"[semantic] record iteration {data.get('iteration')} != current iteration {cur_iter}")

    # status <-> success consistency
    if status == "SUCCEEDED" and success is not True:
        errors.append("[semantic] status=SUCCEEDED requires success=true")
    if status == "FAILED" and success is not False:
        errors.append("[semantic] status=FAILED requires success=false")

    chain = {f: data.get(f) for f in _CHAIN_FLAGS}

    if success is True:
        # A successful download must have EVERY chain step true and NO error classification.
        for f in _CHAIN_FLAGS:
            if chain[f] is not True:
                errors.append(f"[semantic] success=true but chain flag '{f}' is not true (incomplete download cannot be success)")
        if error_type:
            errors.append(f"[semantic] success=true but error_type='{error_type}' is set (a success has no failure classification)")
        # The decompressed local file must actually be present + non-empty on disk.
        local = data.get("local_file")
        if local:
            resolved = _resolve(local)
            if not resolved.exists():
                errors.append(f"[semantic] success=true but local_file does not exist on disk -> {local}")
            elif not os.access(resolved, os.R_OK):
                errors.append(f"[semantic] success=true but local_file not readable -> {local}")
            elif resolved.stat().st_size == 0:
                errors.append(f"[semantic] success=true but local_file is empty -> {local}")
    elif success is False:
        # A failed download must be CLASSIFIED and must show at least one broken chain step.
        if not error_type:
            errors.append("[semantic] success=false requires error_type (classify the failure per the taxonomy)")
        if all(chain[f] is True for f in _CHAIN_FLAGS):
            errors.append("[semantic] success=false but every chain flag is true (a failure must show where the chain broke)")
        # exit_code cross-checks for the two orchestrator-synthesized failure types.
        if error_type == "SCRIPT_EXECUTION_ERROR" and exit_code in (0, None):
            # exit_code None is acceptable (process could not launch); 0 is not (that is not a crash).
            if exit_code == 0:
                errors.append("[semantic] error_type=SCRIPT_EXECUTION_ERROR but exit_code=0 (a clean exit is not a script crash)")
    else:
        # PESSIMISTIC DEFAULT: neither true nor false -> treat as a failed download, not "good".
        errors.append("[semantic] success is missing/invalid -> pessimistic default: treat as FAILED download (unknown => not-good)")

    if errors:
        return "REJECT", errors
    return "PASS", []


def _report(title: str, status: str, errors: list[str]) -> None:
    print(f"=== {title}: {status} ===")
    if errors:
        for e in errors:
            print(f"  - {e}")
    else:
        print("  (no violations)")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate a log-download-attempt record (workflow §3.D).")
    ap.add_argument("--output", type=Path, required=True, help="Path to results/log-download-attempt_{iteration}.json")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    args = ap.parse_args()

    try:
        status, errs = validate_output(args.output, args.iteration)
        _report("OUTPUT VALIDATION", status, errs)
    except (OSError, json.JSONDecodeError) as exc:
        # A record that cannot even be parsed is itself a graceful-failure signal, not a crash.
        print(f"IO/parse error: {exc}", file=sys.stderr)
        print("=== OUTPUT VALIDATION: REJECT ===")
        print("  - [semantic] record is unreadable/unparseable -> pessimistic default: treat as FAILED download")
        print()
        return 1

    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
