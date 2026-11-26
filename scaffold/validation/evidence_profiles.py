#!/usr/bin/env python3
"""
evidence_profiles.py — central, code-owned evidence-profile registry access.

Single authoritative source for:
  * the set of VALID evidence_profile ids (no duplicated static schema enum —
    the plan's profile reference is validated against THIS registry),
  * the input-scanner regex patterns the analyzer-input generator uses to
    confirm required runtime events for a profile, and
  * trace-modality capabilities (requires_attach_capture, establishes[]).

Feature-independent. feature.md and the promoted plan's free-text
evidence_requirements[].evidence NEVER contribute scanner patterns; patterns come
ONLY from evidence-profiles.json keyed by a validated profile id.

A scheduler profile (requires_attach_capture=false) changes ONLY the trace
modality requirement (attach capture not expected). It never establishes CA/2CC
or any feature behaviour — that stays the plan's evidence_requirements[] + the
analyzer OUTPUT evidence-coverage gate.
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
REGISTRY_PATH = HERE / "evidence-profiles.json"
COLLECTION_PROFILES_PATH = HERE / "log-collection-profiles.json"


class EvidenceProfileError(Exception):
    """Raised when the registry is malformed or a profile id is unknown.
    Callers MUST treat this as fail-closed."""


def _load_registry(path: Path | None = None) -> dict:
    p = path or REGISTRY_PATH
    try:
        reg = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvidenceProfileError(f"cannot read evidence-profiles registry {p}: {exc}") from exc
    profiles = reg.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        raise EvidenceProfileError(f"registry {p} has no 'profiles' object")
    # Structural validation of every profile (central, so the registry is trusted
    # wherever it is consumed). No duplicated enum lives elsewhere.
    collection_ids = _collection_profile_ids()
    for pid, prof in profiles.items():
        if not isinstance(prof, dict):
            raise EvidenceProfileError(f"profile '{pid}' is not an object")
        if not isinstance(prof.get("requires_attach_capture"), bool):
            raise EvidenceProfileError(
                f"profile '{pid}' missing boolean 'requires_attach_capture'")
        sp = prof.get("scanner_patterns")
        if not isinstance(sp, list) or not all(isinstance(x, str) for x in sp):
            raise EvidenceProfileError(
                f"profile '{pid}' 'scanner_patterns' must be a list of strings")
        # OPTIONAL per-profile data-plane traffic recognizers. When absent the
        # scanner falls back to the default iperf traffic patterns (existing
        # behaviour). When present it must be a list of strings (feature-independent
        # regexes for concrete data-plane transfer activity).
        tp = prof.get("traffic_patterns", [])
        if not isinstance(tp, list) or not all(isinstance(x, str) for x in tp):
            raise EvidenceProfileError(
                f"profile '{pid}' 'traffic_patterns' must be a list of strings")
        est = prof.get("establishes", [])
        if not isinstance(est, list) or not all(isinstance(x, str) for x in est):
            raise EvidenceProfileError(
                f"profile '{pid}' 'establishes' must be a list of strings")
        # ONE profile list: every registry profile must reference a real entry in
        # the collection catalog (which supplies collection-specific phrases for
        # the Feature Author gate). The registry stays authoritative for identity.
        # The catalog is REQUIRED: an unreadable/malformed/invalid catalog raises
        # (fail closed) rather than skipping the cross-reference.
        cref = prof.get("collection_profile")
        if not isinstance(cref, str) or not cref.strip():
            raise EvidenceProfileError(
                f"profile '{pid}' missing 'collection_profile' reference")
        if cref not in collection_ids:
            raise EvidenceProfileError(
                f"profile '{pid}' collection_profile '{cref}' has no matching entry in "
                f"log-collection-profiles.json (known: {sorted(collection_ids)})")
    return reg


def _collection_profile_ids(path: Path | None = None) -> set:
    """Return the set of profile ids defined in the collection catalog, or FAIL
    CLOSED (EvidenceProfileError) when the catalog is unreadable, is not valid
    JSON, or lacks a well-formed 'profiles' object. The catalog is a required
    dependency of the registry's cross-reference check — never skipped."""
    p = path or COLLECTION_PROFILES_PATH
    try:
        cat = json.loads(p.read_text(encoding="utf-8"))
    except OSError as exc:
        raise EvidenceProfileError(
            f"log-collection-profiles.json unreadable ({p}): {exc}") from exc
    except json.JSONDecodeError as exc:
        raise EvidenceProfileError(
            f"log-collection-profiles.json is not valid JSON ({p}): {exc}") from exc
    profs = cat.get("profiles")
    if not isinstance(profs, dict) or not profs:
        raise EvidenceProfileError(
            f"log-collection-profiles.json ({p}) has no well-formed 'profiles' object")
    return set(profs.keys())


def known_profile_ids(path: Path | None = None) -> list[str]:
    """Return all valid profile ids from the registry (sorted)."""
    return sorted(_load_registry(path)["profiles"].keys())


def _collection_max_trace_seconds(collection_id: str,
                                  path: Path | None = None) -> float | None:
    """Return the OPTIONAL hard trace-collection maximum (seconds after actual DL
    traffic start) for a collection-profile id, read from the collection catalog
    (log-collection-profiles.json). Absent => None (no enforcement; existing
    behavior). FAIL CLOSED when present but not a positive finite number — a
    malformed maximum must never silently disable the limit.
    """
    p = path or COLLECTION_PROFILES_PATH
    try:
        cat = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvidenceProfileError(
            f"cannot read log-collection-profiles.json ({p}): {exc}") from exc
    prof = (cat.get("profiles") or {}).get(collection_id)
    if not isinstance(prof, dict):
        return None
    if "max_trace_seconds_after_traffic" not in prof:
        return None
    v = prof["max_trace_seconds_after_traffic"]
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise EvidenceProfileError(
            f"collection profile '{collection_id}' 'max_trace_seconds_after_traffic' "
            f"must be a number, got {v!r}")
    if v != v or v in (float("inf"), float("-inf")) or not (v > 0):
        raise EvidenceProfileError(
            f"collection profile '{collection_id}' 'max_trace_seconds_after_traffic' "
            f"must be a positive finite number, got {v!r}")
    return float(v)


def default_profile_id(path: Path | None = None) -> str:
    reg = _load_registry(path)
    d = reg.get("default_profile")
    if d not in reg["profiles"]:
        raise EvidenceProfileError(f"default_profile '{d}' is not a defined profile")
    return d


def get_profile(profile_id: str, path: Path | None = None) -> dict:
    """Return the validated profile object for profile_id, or FAIL CLOSED.

    Returns {"id","requires_attach_capture","scanner_patterns","establishes","title"}.
    """
    reg = _load_registry(path)
    profiles = reg["profiles"]
    if profile_id not in profiles:
        raise EvidenceProfileError(
            f"unknown evidence_profile '{profile_id}' (known: {sorted(profiles)})")
    prof = profiles[profile_id]
    collection_id = prof.get("collection_profile", profile_id)
    return {
        "id": profile_id,
        "title": prof.get("title", profile_id),
        "collection_profile": collection_id,
        "requires_attach_capture": bool(prof["requires_attach_capture"]),
        "scanner_patterns": list(prof.get("scanner_patterns", [])),
        "traffic_patterns": list(prof.get("traffic_patterns", [])),
        "establishes": list(prof.get("establishes", [])),
        "max_trace_seconds_after_traffic": _collection_max_trace_seconds(collection_id, None),
    }


def effective_plan_profile(plan_path: "Path | str") -> tuple[str, bool]:
    """Return (effective_evidence_profile_id, legacy_default_applied) for a plan.

    THE SINGLE documented source of the legacy default. Both the analyzer-input
    generator and the pre-CODING compatibility check call THIS helper so they can
    never diverge on how a profile is derived:
      * a plan that declares a non-empty evidence_profile -> (that id, False);
      * a pre-existing stored plan that LACKS the field -> (registry default
        RCA_CALL_FLOW, True) — the documented legacy fallback.
    The id is NOT validated here; callers validate it via get_profile (fail-closed
    on an unknown id). A missing/unreadable plan also degrades to the default
    (True), so a compatibility check still has an effective profile to compare.
    """
    import json as _json
    p = Path(plan_path)
    try:
        if p.exists() and p.stat().st_size:
            plan = _json.loads(p.read_text(encoding="utf-8"))
            pid = plan.get("evidence_profile")
            if isinstance(pid, str) and pid.strip():
                return pid.strip(), False
    except (OSError, ValueError):
        pass
    return default_profile_id(), True


def _main(argv: list[str]) -> int:
    """CLI: validate the registry and (optionally) a profile id.

    Usage: evidence_profiles.py [--profile ID]
    Exit: 0 ok, 3 fail-closed (bad registry / unknown profile), 2 usage.
    """
    import argparse
    import sys

    ap = argparse.ArgumentParser(description="Validate the evidence-profile registry.")
    ap.add_argument("--profile", default=None, help="Also resolve and print this profile id.")
    args = ap.parse_args(argv)
    try:
        ids = known_profile_ids()
        print("registry OK; profiles=" + ", ".join(ids) + f"; default={default_profile_id()}")
        if args.profile:
            print(json.dumps(get_profile(args.profile), indent=2))
    except EvidenceProfileError as exc:
        print(f"REGISTRY/PROFILE ERROR (fail-closed): {exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_main(sys.argv[1:]))
