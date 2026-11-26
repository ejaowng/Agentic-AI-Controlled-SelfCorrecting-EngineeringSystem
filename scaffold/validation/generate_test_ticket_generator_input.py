#!/usr/bin/env python3
"""
Generate the Ticket Generator INPUT manifest (test-ticket-generator-input.json)
from the mission's validated final RCA (results/rca-output.json).

Why
---
The ticket generator must only operate on a VALIDATED final RCA, and the ticket
must not introduce information not present in the RCA. This generator derives the
input manifest from the REAL final RCA so the input gate can confirm: it is a
final RCA (status=STOP), it passed the RCA output validator, and it carries root
cause, evidence, impact, reproduction, and (if FIXABLE) a fix suggestion.

Gate order:  Final RCA -> RCA Output Validator -> VALID? -> Ticket Generator

Feature-independent
-------------------
Lives in the shared scaffold; no feature-specific text. Everything is read from
the mission's RCA output.

Honesty rules (does NOT assert readiness it did not check)
----------------------------------------------------------
- rca_output.status is copied from the REAL RCA; if it is not STOP, the input
  gate rejects (ticket must be skipped).
- rca_validated is set by actually RE-RUNNING the RCA output validator on the RCA
  file (subprocess). It is true only if that validator returns PASS.
- Each requirement flag reflects whether the field is actually present in the
  RCA. A missing field -> flag false -> input gate rejects. The generator never
  forces a flag true.

Usage
-----
  python3 generate_test_ticket_generator_input.py --mission-dir "$MISSION_DIR" --iteration 1
  python3 generate_test_ticket_generator_input.py --mission-dir "$MISSION_DIR" --rca results/rca-output.json
  python3 generate_test_ticket_generator_input.py --mission-dir "$MISSION_DIR" --stdout

Writes: $MISSION_DIR/validation/test-ticket-generator-input.json
Exit codes: 0 = written/previewed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RCA_VALIDATOR = HERE / "validate_test_rca_analyzer.py"
DEFAULT_RCA = "results/rca-output.json"


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _rca_has_evidence(rca: dict) -> bool:
    for block in ("failure", "root_cause"):
        if (rca.get(block, {}) or {}).get("evidence"):
            return True
    return any((h.get("evidence") for h in rca.get("hypotheses", []) or [] if isinstance(h, dict)))


def _rca_validated(mission_dir: Path, rca_rel: str, iteration: int) -> bool:
    """Re-run the RCA output validator; rca_validated is true only on PASS."""
    if not RCA_VALIDATOR.exists():
        return False
    try:
        r = subprocess.run(
            [sys.executable, str(RCA_VALIDATOR), "--mission-dir", str(mission_dir),
             "--output", rca_rel, "--iteration", str(iteration)],
            cwd=str(mission_dir), capture_output=True, text=True, timeout=60,
        )
        return r.returncode == 0 and "OUTPUT VALIDATION: PASS" in r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return False


def build(mission_dir: Path, rca_rel: str, iteration: int) -> dict:
    rca_path = (mission_dir / rca_rel).resolve()
    rca = _load_json(rca_path) if (rca_path.exists() and rca_path.stat().st_size) else {}

    rc_present = bool((rca.get("root_cause", {}) or {}).get("description", "").strip())
    ev_present = _rca_has_evidence(rca)
    impact_present = bool((rca.get("impact") or "").strip())
    repro_present = bool(rca.get("reproduction") or [])
    classification = rca.get("classification")
    fix_present = bool(rca.get("fix_suggestions") or [])
    # fix suggestion required only when FIXABLE; a confirmed FEATURE_BUG may have none.
    fix_ok = fix_present if classification == "FIXABLE" else True

    return {
        "rca_output": {
            "path": rca_rel,
            "exists": rca_path.exists(),
            "readable": rca_path.exists() and os.access(rca_path, os.R_OK),
            "status": rca.get("status", "MISSING"),
            "rca_validated": _rca_validated(mission_dir, rca_rel, iteration),
        },
        "requirements": {
            "root_cause_present": rc_present,
            "evidence_present": ev_present,
            "impact_present": impact_present,
            "reproduction_present": repro_present,
            "fix_suggestion_present_if_applicable": fix_ok,
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate test-ticket-generator-input.json from the validated final RCA.")
    ap.add_argument("--mission-dir", type=Path, required=True)
    ap.add_argument("--iteration", type=int, default=1, help="Iteration used when re-validating the RCA.")
    ap.add_argument("--rca", default=DEFAULT_RCA, help="Final RCA output path relative to the mission dir.")
    ap.add_argument("--stdout", action="store_true", help="Print the manifest instead of writing it.")
    args = ap.parse_args()

    mission_dir = args.mission_dir.resolve()
    try:
        manifest = build(mission_dir, args.rca, args.iteration)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"generate error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(manifest, indent=2) + "\n"
    if args.stdout:
        print(text, end="")
        return 0
    out = mission_dir / "validation" / "test-ticket-generator-input.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
