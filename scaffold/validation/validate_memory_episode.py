#!/usr/bin/env python3
"""
Episodic Memory episode validator (workflow §1.2 bootstrap + §(6) Episode Builder).

PASSIVE / non-blocking: the episodic memory layer is an enhancement, never a single point of
failure. Every mode exits 0 and reports OBSERVED/PASS/REJECT as findings; the orchestrator uses the
result to decide whether to STORE an episode, never whether to continue the workflow.

Modes
-----
  --health   results/memory/health.json
      Validate the §1.2 bootstrap health record (memory-health-schema.json). available=false is a
      normal, non-fatal outcome (graceful degradation) — retrieval is simply skipped.

  --input    results/memory/episode-candidate.json   [--store-worthiness]
      INPUT gate for the Episode Builder. Schema-validate the candidate episode
      (episodic-memory-schema.json) and enforce the fact/inference/validated distinction:
        * root_cause.category=CONFIRMED requires >=1 observed_evidence with category in
          {OBSERVED, CONFIRMED} (an INFERRED cause must never be recorded as CONFIRMED).
        * memory_type=VALIDATED_RESOLUTION requires resolution.validation_status=PASS.
        * memory_type=REJECTED_FIX requires >=1 rejected_fixes entry.
      With --store-worthiness: also require the episode carry a reusable lesson (a clean PASS with
      no failure/rejected-fix/validated-resolution/deviation lesson is NOT store-worthy).

  --output   results/memory/episode-stored.json   [--validate-evidence --validate-resolution --store DIR]
      STORE gate. Re-check the episode; enforce evidence + resolution rules; assign/confirm the trust
      status (VALIDATED only when evidence AND resolution validated). With --store DIR, append the
      validated episode to the memory bank via memory_bank.py semantics.

Exit codes: 0 always (PASSIVE).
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
EPISODE_SCHEMA = HERE / "episodic-memory-schema.json"
HEALTH_SCHEMA = HERE / "memory-health-schema.json"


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


def _episode_semantics(ep: dict, store_worthiness: bool) -> list[str]:
    findings: list[str] = []
    mtype = ep.get("memory_type")
    root = ep.get("root_cause", {}) or {}
    res = ep.get("resolution", {}) or {}
    observed = ep.get("observed_evidence", []) or []

    # fact vs inference: CONFIRMED cause needs CONFIRMED/OBSERVED evidence
    if root.get("category") == "CONFIRMED":
        has_hard = any(o.get("category") in ("OBSERVED", "CONFIRMED") for o in observed)
        if not has_hard:
            findings.append("[semantic] root_cause.category=CONFIRMED but no OBSERVED/CONFIRMED observed_evidence (inference presented as fact)")

    if mtype == "VALIDATED_RESOLUTION" and res.get("validation_status") != "PASS":
        findings.append("[semantic] memory_type=VALIDATED_RESOLUTION requires resolution.validation_status=PASS")

    if mtype == "REJECTED_FIX" and not (ep.get("rejected_fixes") or []):
        findings.append("[semantic] memory_type=REJECTED_FIX requires >=1 rejected_fixes entry")

    # trust consistency: VALIDATED/CONFIRMED must have resolution_validated true
    trust = ep.get("trust", {}) or {}
    if trust.get("status") in ("VALIDATED", "CONFIRMED") and trust.get("resolution_validated") is not True:
        findings.append(f"[semantic] trust.status={trust.get('status')} requires trust.resolution_validated=true")

    if store_worthiness:
        reusable = (
            (ep.get("failure", {}) or {}).get("symptoms")
            or (ep.get("rejected_fixes") or [])
            or (res.get("validation_status") == "PASS")
        )
        if not reusable:
            findings.append("[semantic] not store-worthy: no failure/rejected-fix/validated-resolution lesson (do NOT store a lesson-free PASS)")

    return findings


def _report(title: str, status: str, findings: list[str]) -> None:
    print(f"=== {title}: {status} ===")
    for f in findings:
        print(f"  - {f}")
    if not findings:
        print("  (no findings)")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Episodic memory episode validator (PASSIVE).")
    ap.add_argument("--health", type=Path)
    ap.add_argument("--input", type=Path)
    ap.add_argument("--output", type=Path)
    ap.add_argument("--store-worthiness", action="store_true")
    ap.add_argument("--validate-evidence", action="store_true")
    ap.add_argument("--validate-resolution", action="store_true")
    ap.add_argument("--store", type=Path, help="Memory bank dir; append the validated episode when provided.")
    args = ap.parse_args()

    if not (args.health or args.input or args.output):
        print("ERROR: pass one of --health / --input / --output.", file=sys.stderr)
        return 2

    if args.health:
        try:
            data = _load_json(args.health)
            findings = _schema_errors(data, HEALTH_SCHEMA)
            if data.get("available") is False:
                findings.append(f"[info] memory unavailable (non-fatal): {data.get('bootstrap_error')}")
        except (OSError, json.JSONDecodeError) as exc:
            findings = [f"[schema] health record unreadable: {exc} (pessimistic default: available=false)"]
        _report("MEMORY HEALTH", "OBSERVED", findings)

    if args.input:
        try:
            ep = _load_json(args.input)
            findings = _schema_errors(ep, EPISODE_SCHEMA) + _episode_semantics(ep, args.store_worthiness)
            status = "PASS" if not findings else "REJECT"
        except (OSError, json.JSONDecodeError) as exc:
            status, findings = "REJECT", [f"[schema] candidate unreadable: {exc}"]
        _report("EPISODE INPUT", status, findings)

    if args.output:
        try:
            ep = _load_json(args.output)
            findings = _schema_errors(ep, EPISODE_SCHEMA) + _episode_semantics(ep, False)
            res = ep.get("resolution", {}) or {}
            if args.validate_resolution and res.get("validation_status") not in ("PASS", "REJECTED", "NONE"):
                findings.append("[semantic] --validate-resolution: resolution.validation_status is not a settled outcome")
            if args.validate_evidence and not (ep.get("observed_evidence") or []):
                findings.append("[semantic] --validate-evidence: episode has no observed_evidence")
            status = "PASS" if not findings else "REJECT"
            if status == "PASS" and args.store:
                # Append to the local memory bank (dependency-free store).
                store_dir = args.store
                store_dir.mkdir(parents=True, exist_ok=True)
                with (store_dir / "episodes.jsonl").open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(ep) + "\n")
                findings.append(f"[info] episode stored: {ep.get('memory_id')} -> {store_dir / 'episodes.jsonl'}")
        except (OSError, json.JSONDecodeError) as exc:
            status, findings = "REJECT", [f"[schema] episode unreadable: {exc}"]
        _report("EPISODE STORE", status, findings)

    # PASSIVE: never block the workflow.
    return 0


if __name__ == "__main__":
    sys.exit(main())
