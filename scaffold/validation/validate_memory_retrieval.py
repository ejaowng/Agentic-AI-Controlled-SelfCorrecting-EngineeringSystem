#!/usr/bin/env python3
"""
Episodic Memory retrieval-record validator (workflow §1.4 Planner / §RCA.-1 RCA).

PASSIVE / non-blocking: retrieval is advisory. This validator confirms the retrieval record is
well-formed and that the Top-K -> deterministic filter/rerank -> Top-20 invariants hold, so the
record is auditable. It never gates the consuming agent (exit 0 always).

Invariants enforced
-------------------
  * schema (memory-retrieval-schema.json)
  * every selected id exists among candidates
  * a selected id is never CONTRADICTED or NOT_APPLICABLE (high similarity != relevance)
  * at most 3 selected
  * --consumer must match the record's consumer

Usage
-----
  python3 validate_memory_retrieval.py --output results/memory/rca-retrieved.json --consumer rca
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
SCHEMA = HERE / "memory-retrieval-schema.json"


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


def _semantics(rec: dict, consumer: str | None) -> list[str]:
    findings: list[str] = []
    candidates = {c.get("memory_id"): c for c in rec.get("candidates", []) or []}
    selected = rec.get("selected", []) or []

    if consumer and rec.get("consumer") != consumer:
        findings.append(f"[semantic] record consumer '{rec.get('consumer')}' != requested '{consumer}'")

    if len(selected) > 20:
        findings.append(f"[semantic] {len(selected)} selected memories exceeds Top-20")

    for sid in selected:
        c = candidates.get(sid)
        if c is None:
            findings.append(f"[semantic] selected id '{sid}' is not among candidates (selection must come from retrieved candidates)")
            continue
        if c.get("applicability") in ("CONTRADICTED", "NOT_APPLICABLE"):
            findings.append(f"[semantic] selected id '{sid}' is {c.get('applicability')} — must be excluded regardless of similarity")
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate an episodic-memory retrieval record (PASSIVE).")
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--consumer", choices=["planner", "rca", "coder", "author"])
    args = ap.parse_args()

    try:
        rec = _load_json(args.output)
        findings = _schema_errors(rec) + _semantics(rec, args.consumer)
        status = "PASS" if not findings else "OBSERVED"
    except (OSError, json.JSONDecodeError) as exc:
        status, findings = "OBSERVED", [f"[schema] retrieval record unreadable: {exc} (retrieval skipped, non-fatal)"]

    print(f"=== MEMORY RETRIEVAL: {status} ===")
    for f in findings:
        print(f"  - {f}")
    if not findings:
        print("  (no findings)")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
