#!/usr/bin/env python3
"""
trace_window_policy.py — resolve the HARD trace-collection maximum and the trace
filename glob for the ACTIVE mission, feature-independently, from existing
mission/profile metadata. No hardcoded feature filenames, no new architecture.

Two things it resolves:

1. max_trace_seconds_after_traffic — the optional hard maximum (seconds after
   actual DL traffic start) for the SELECTED logging profile. Resolution path
   (reuses the existing registry + the documented legacy fallback):
     * mission.env LOG_PROFILE selects the collection profile; the promoted plan's
       evidence_profile (or the documented legacy default) selects the registry
       profile; evidence_profiles.get_profile(...) returns the catalog-sourced
       max. Returns None when the profile defines no maximum (=> watchdog not
       armed; legacy behavior preserved).

2. trace_glob — a shell glob for the trace file on the moshell server, DERIVED
   from the mission's own log mask (<mission>/<NODE_TYPE>_Log.txt) by extracting
   the `l $moncommand > <file> &` redirect target and normalizing the moshell
   `$nodename` / `$var` / `<placeholder>` / `$(date ...)` tokens to `*`. This is
   the SAME filename the node actually writes, so it is never a hardcoded
   feature-specific literal. Returns None when the mask/redirect cannot be read.

Feature-independent: no MO/cell/counter/feature names.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
# evidence_profiles lives in scaffold/validation; import it by path.
import importlib.util as _ilu


def _load_evidence_profiles():
    cand = HERE.parent / "scaffold" / "validation" / "evidence_profiles.py"
    if not cand.exists():
        # also allow running from inside scaffold/validation
        cand2 = HERE / "evidence_profiles.py"
        cand = cand2 if cand2.exists() else cand
    spec = _ilu.spec_from_file_location("evidence_profiles", cand)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_env(env_path: Path) -> dict:
    env = {}
    if not env_path.is_file():
        return env
    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        k, _, v = line.partition("=")
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def resolve_max_trace_seconds(mission_dir: Path,
                              plan_rel: str = "results/test-plan.json") -> float | None:
    """Return the hard maximum (seconds) for the selected profile, or None.

    Fail-SAFE for arming: on any resolution error return None (do not arm), so a
    mis-resolution never fabricates a limit for a profile that has none. The
    evidence_profiles registry itself still fails closed on a malformed max.
    """
    try:
        ep = _load_evidence_profiles()
        plan_path = mission_dir / plan_rel
        prof_id, _legacy = ep.effective_plan_profile(plan_path)
        prof = ep.get_profile(prof_id)
        return prof.get("max_trace_seconds_after_traffic")
    except Exception:  # noqa: BLE001 - arming must fail safe (no limit => no arm)
        return None


def resolve_trace_glob(mission_dir: Path) -> str | None:
    """Derive the server trace filename glob from the mission's log mask.

    Reads <mission>/<NODE_TYPE>_Log.txt (NODE_TYPE from results/resolved_node.env
    if present, else mission.env), extracts the `> <file> &` redirect target, and
    normalizes runtime tokens to `*`. Returns None if it cannot be derived.
    """
    node_type = None
    rn = _parse_env(mission_dir / "results" / "resolved_node.env")
    node_type = rn.get("NODE_TYPE")
    if not node_type:
        node_type = _parse_env(mission_dir / "mission.env").get("NODE_TYPE")
    candidates = []
    if node_type:
        candidates.append(mission_dir / f"{node_type}_Log.txt")
    # Fall back to any *_Log.txt in the mission (feature-independent).
    candidates += sorted(mission_dir.glob("*_Log.txt"))
    for mask in candidates:
        if not mask.is_file():
            continue
        try:
            text = mask.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Capture the redirect target. It may contain a $(date ...) segment with
        # INTERNAL spaces, so allow either non-space/non-& runs OR a $(...) group,
        # up to the trailing '.log'. (Production masks use $nodename with no space,
        # but this is robust to $(date +%Y%m%d) style names too.)
        m = re.search(r">\s*((?:\$\([^)]*\)|[^\s&])+\.log)\s*&", text)
        if not m:
            continue
        name = m.group(1)
        glob = re.sub(r"\$\([^)]*\)", "*", name)       # $(date ...)
        glob = re.sub(r"\$\{?\w+\}?", "*", glob)         # $nodename / ${var}
        glob = re.sub(r"<[^>]*>", "*", glob)             # <placeholder>
        glob = re.sub(r"\*+", "*", glob)
        return glob
    return None
