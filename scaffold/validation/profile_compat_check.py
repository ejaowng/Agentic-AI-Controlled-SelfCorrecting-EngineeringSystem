#!/usr/bin/env python3
"""
profile_compat_check.py — deterministic collection-to-plan profile compatibility.

Run before CODING. Fails closed when the mission's selected log-collection profile
(mission.env LOG_PROFILE) and the promoted plan's evidence_profile are not
compatible.

Compatibility rule (ONE centrally-owned mapping, no second list):
  the plan's evidence_profile resolves (via the code-owned registry) to a
  `collection_profile` reference; that reference MUST equal mission.env LOG_PROFILE.
  For every current profile the collection_profile == the evidence_profile id, so
  in practice the two ids must be identical — but routing through the registry's
  explicit reference keeps the mapping authoritative and future-proof (a scheduler
  evidence profile could map to a differently-named collection procedure without
  touching this checker).

Fail-closed cases (exit 1):
  * mission.env has no LOG_PROFILE (opted into profiles at the plan but not the
    collection side) OR the plan has no evidence_profile;
  * either id is unknown to the registry / collection catalog;
  * the plan's evidence_profile.collection_profile != LOG_PROFILE.

A pre-existing stored plan that LACKS evidence_profile is NOT skipped: its
EFFECTIVE profile (the documented RCA_CALL_FLOW legacy default, from the SAME
shared helper the generator uses) is compared. So a legacy plan is compatible
only with LOG_PROFILE=RCA_CALL_FLOW; a legacy plan collected under THROUGHPUT_SHORT
or SCHEDULER_SHORT fails closed before coding (the effective RCA scanner modality
does not match the collection modality). If the plan file is absent/unreadable it
exits 0 (nothing to compare yet) so it never blocks states before a plan exists.

Usage:
  python3 profile_compat_check.py --mission-dir "$MISSION_DIR" [--plan results/test-plan.json]
Exit: 0 = compatible (or no plan yet), 1 = incompatible/unknown (fail closed),
      2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import evidence_profiles


def _parse_log_profile(env_path: Path) -> str:
    if not env_path.is_file():
        return ""
    val = ""
    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        k, _, v = line.partition("=")
        if k.strip() == "LOG_PROFILE":
            val = v.strip().strip('"').strip("'")
    return val


def check(mission_dir: Path, plan_rel: str) -> tuple[bool, str]:
    env_path = mission_dir / "mission.env"
    plan_path = (mission_dir / plan_rel).resolve()

    if not plan_path.exists() or plan_path.stat().st_size == 0:
        return True, "no promoted plan present yet; nothing to compare"

    # EFFECTIVE profile via the SINGLE shared helper (same documented legacy
    # default — RCA_CALL_FLOW — as the analyzer-input generator). A legacy plan
    # with no evidence_profile is NOT skipped: its effective profile is compared
    # too, so a legacy (RCA) plan collected under a non-RCA LOG_PROFILE fails closed.
    try:
        evidence_profile, legacy = evidence_profiles.effective_plan_profile(plan_path)
    except evidence_profiles.EvidenceProfileError as exc:
        return False, f"cannot determine effective plan profile: {exc}"

    log_profile = _parse_log_profile(env_path)
    if not log_profile:
        return False, ("mission.env LOG_PROFILE is not set but the plan's effective "
                       f"evidence_profile is '{evidence_profile}'; both sides must select a "
                       "profile so collection and analysis agree")

    try:
        prof = evidence_profiles.get_profile(evidence_profile)
    except evidence_profiles.EvidenceProfileError as exc:
        return False, f"plan evidence_profile invalid: {exc}"

    expected_collection = prof["collection_profile"]
    origin = "legacy default RCA_CALL_FLOW" if legacy else f"declared '{evidence_profile}'"
    if log_profile != expected_collection:
        return False, (f"profile mismatch: mission.env LOG_PROFILE='{log_profile}' but the plan's "
                       f"effective evidence_profile ({origin}) maps to collection_profile="
                       f"'{expected_collection}'. They must be identical / map to the same "
                       "collection procedure. Fix LOG_PROFILE or the plan's evidence_profile "
                       "before coding.")
    note = " (legacy fallback applied)" if legacy else ""
    return True, (f"compatible (LOG_PROFILE={log_profile} == effective evidence_profile "
                  f"{evidence_profile} -> collection {expected_collection}){note}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic LOG_PROFILE <-> evidence_profile compatibility check.")
    ap.add_argument("--mission-dir", type=Path, required=True)
    ap.add_argument("--plan", default="results/test-plan.json")
    args = ap.parse_args()
    try:
        ok, msg = check(args.mission_dir.resolve(), args.plan)
    except OSError as exc:
        print(f"IO error: {exc}", file=sys.stderr)
        return 2
    print(f"=== PROFILE COMPAT: {'OK' if ok else 'FAIL'} === {msg}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
