#!/usr/bin/env python3
"""
Source-Precedence Validator (Gap 4) — deterministic, BLOCKING-capable.

Formalizes the Input Confidence Policy as a machine check:

  Source                     Confidence   Use
  live node state            HIGHEST      current configuration / behaviour
  current execution logs     HIGHEST      actual behaviour
  feature_doc / constraints  HIGH         requirements / mandatory rules
  MOBasic                    HIGH         engineering knowledge
  context                    MEDIUM/HIGH  test-specific info
  networkNodes/*.txt (10-day snapshot)  REFERENCE   structure only
  general LLM knowledge      LOWEST       fill gaps only

Governing rule enforced here:
  **An agent may NOT assert a CURRENT configuration / runtime fact whose ONLY evidence source is a
  10-day-old snapshot.** A snapshot may establish MO *structure*, never live truth. A current-state
  claim must cite live node state or current logs.

It scans an analyzer or RCA output's evidence records. A claim/root-cause/hypothesis whose asserted
result is TRUE (a positive current-state assertion) must have at least one non-snapshot evidence
source. Snapshot-only support for such a claim => VIOLATION.

Deterministic detection:
  - snapshot source  = evidence.source matches a networkNodes snapshot (e.g. 'DL15.txt', 'BS1216.txt',
    or contains 'networkNodes' / 'snapshot').
  - live/log source  = mentions the trace log, 'live', 'moshell', 'get ', command_history, or a
    results/ execution artifact.

Usage:
  python3 validate_source_precedence.py --analyzer results/test-analyzer-output.json
  python3 validate_source_precedence.py --rca      results/test-rca-analyzer-output.json
  python3 validate_source_precedence.py --analyzer ... --rca ... [--snapshots DL15.txt,BS1216.txt]

Exit 0 = PASS (no snapshot-only current-state claim), 1 = REJECT, 2 = usage/IO error.
"""
from __future__ import annotations
import argparse, json, sys, re
from pathlib import Path

DEFAULT_SNAPSHOTS = ["DL15.txt", "BS1216.txt", "DL10.txt", "DL111.txt", "BS1216.txt", "BS1022.txt", "BS1170.txt"]


def _is_snapshot(source: str, snaps: list[str]) -> bool:
    s = (source or "").lower()
    if "networknodes" in s or "snapshot" in s:
        return True
    return any(name.lower() in s for name in snaps)


def _is_live_or_log(source: str, snaps: list[str]) -> bool:
    s = (source or "").lower()
    if _is_snapshot(s, snaps):
        return False  # a snapshot source is never live, even if it contains a colliding substring
    tokens = ("log_trace", ".log", "live", "moshell", "get ", "command_history",
              "results/", "pm counter", "trace", "coder env", "bracket", "live node", "node state")
    return any(t in s for t in tokens)


def _check_evidence_list(claim_label: str, result_true: bool, evidence: list, snaps: list[str], errors: list[str]):
    if not result_true:
        return  # only positive current-state assertions are gated
    if not isinstance(evidence, list) or not evidence:
        return  # emptiness is the other validators' job (No evidence -> No PASS)
    sources = [(e.get("source") or "") for e in evidence if isinstance(e, dict)]
    has_live = any(_is_live_or_log(s, snaps) for s in sources)
    all_snapshot = sources and all(_is_snapshot(s, snaps) for s in sources)
    if all_snapshot and not has_live:
        errors.append(
            f"[source-precedence] '{claim_label}' asserts a current-state fact but its ONLY evidence "
            f"source(s) are snapshots {sources} — a 10-day snapshot is structure-only, never live truth. "
            "Cite live node state / current logs."
        )


def validate_analyzer(path: Path, snaps: list[str]) -> list[str]:
    data = json.load(path.open(encoding="utf-8"))
    errors: list[str] = []
    for c in data.get("claims", []) or []:
        if isinstance(c, dict):
            _check_evidence_list(c.get("claim", "<claim>"), c.get("result") is True,
                                 c.get("evidence", []), snaps, errors)
    return errors


def validate_rca(path: Path, snaps: list[str]) -> list[str]:
    data = json.load(path.open(encoding="utf-8"))
    errors: list[str] = []
    # a CONFIRMED hypothesis / root cause is a positive current-state assertion
    for h in data.get("hypotheses", []) or []:
        if isinstance(h, dict) and h.get("status") == "CONFIRMED":
            _check_evidence_list(f"hypothesis {h.get('id')}", True, h.get("evidence", []), snaps, errors)
    rc = data.get("root_cause", {}) or {}
    if isinstance(rc, dict) and rc.get("confidence") in ("HIGH",) and rc.get("category") == "CONFIRMED":
        _check_evidence_list("root_cause", True, rc.get("evidence", []), snaps, errors)
    return errors


def _report(title: str, errors: list[str]):
    print(f"=== {title}: {'PASS' if not errors else 'REJECT'} ===")
    for e in errors:
        print("  -", e)
    if not errors:
        print("  (no snapshot-only current-state claims)")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic source-precedence validator (Gap 4).")
    ap.add_argument("--analyzer", type=Path)
    ap.add_argument("--rca", type=Path)
    ap.add_argument("--snapshots", default=None, help="Comma-separated snapshot filenames to treat as reference-only.")
    args = ap.parse_args()
    if not args.analyzer and not args.rca:
        ap.error("provide --analyzer and/or --rca")
    snaps = [s.strip() for s in args.snapshots.split(",")] if args.snapshots else DEFAULT_SNAPSHOTS
    ok = True
    try:
        if args.analyzer:
            errs = validate_analyzer(args.analyzer, snaps); _report("ANALYZER SOURCE-PRECEDENCE", errs); ok = ok and not errs
        if args.rca:
            errs = validate_rca(args.rca, snaps); _report("RCA SOURCE-PRECEDENCE", errs); ok = ok and not errs
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr); return 2
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
