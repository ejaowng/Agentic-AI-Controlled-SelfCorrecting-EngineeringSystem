#!/usr/bin/env python3
"""
Episodic Memory applicability/contradiction validator (workflow §RCA.-1).

PASSIVE / non-blocking. Confirms the per-memory applicability record is well-formed and that a
CONTRADICTED memory carries an explicit "do not reuse" action (memory never overrides live state).
Exit 0 always.

Usage
-----
  python3 validate_memory_applicability.py --output results/memory/rca-applicability.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    print("ERROR: jsonschema is required (pip install jsonschema).", file=sys.stderr)
    sys.exit(2)

HERE = Path(__file__).resolve().parent
SCHEMA = HERE / "memory-applicability-schema.json"


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _schema_errors(instance: dict) -> list[str]:
    schema = _load_json(SCHEMA)
    validator = Draft202012Validator(schema)
    out = []
    for err in sorted(validator.iter_errors(instance), key=lambda e: list(e.path)):
        loc = "/".join(str(p) for p in err.path) or "<root>"
        out.append(f"[schema] {loc}: {err.message}")
    return out


def _semantics(rec: dict) -> list[str]:
    findings: list[str] = []
    for a in rec.get("assessments", []) or []:
        if a.get("applicability") == "CONTRADICTED" and not a.get("action"):
            findings.append(f"[semantic] memory '{a.get('memory_id')}' CONTRADICTED but no 'action' (must state 'do not reuse historical fix')")
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate a memory applicability record (PASSIVE).")
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()

    try:
        rec = _load_json(args.output)
        findings = _schema_errors(rec) + _semantics(rec)
        status = "PASS" if not findings else "OBSERVED"
    except (OSError, json.JSONDecodeError) as exc:
        status, findings = "OBSERVED", [f"[schema] applicability record unreadable: {exc} (non-fatal)"]

    print(f"=== MEMORY APPLICABILITY: {status} ===")
    for f in findings:
        print(f"  - {f}")
    if not findings:
        print("  (no findings)")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
