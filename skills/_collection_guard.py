#!/usr/bin/env python3
"""
_collection_guard.py — deterministic state guard for data-COLLECTION tools.

Data collection (moshell trace start/stop, RDT/UE PowerShell/ADB deploys, iPerf)
is the CODER's job and must only happen in the CODING state. Downstream agents
(e.g. the ANALYZER) are READ-ONLY toward the environment: they may download and
parse an already-collected trace, but they must NOT (re)start/stop logs, toggle
airplane mode, or launch traffic. This guard enforces that boundary at the tool
boundary itself, so an agent cannot cross roles just by calling the script.

Enforcement
-----------
`enforce_coding_phase(tool_name)` resolves the active mission, reads
`state/workflow-state.json` (written ONLY by the engine), and:
  - if current_state == "CODING"  -> allow (return silently)
  - if current_state is anything else -> print a clear refusal and exit(3)
  - if there is NO workflow state (manual/standalone use outside a run) -> allow
    (fail-open: the guard governs workflow runs, not ad-hoc manual use)

Escape hatch: setting COLLECTION_GUARD_DISABLE=1 bypasses the check. This exists
only for intentional manual/standalone operation; a workflow agent must never set
it (doing so is a boundary violation the orchestrator prompt forbids).

Mission resolution mirrors fsm.py/run.sh: $MISSION_DIR, else CWD if it has
mission.env, else the first parent dir that has one.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def _resolve_mission_dir() -> Path | None:
    env = os.environ.get("MISSION_DIR")
    if env and Path(env).is_dir():
        return Path(env).resolve()
    cwd = Path.cwd()
    for cand in [cwd, *cwd.parents]:
        if (cand / "mission.env").is_file():
            return cand.resolve()
    return None


def enforce_coding_phase(tool_name: str) -> None:
    """Allow this collection tool only in the CODING state; else exit(3)."""
    if os.environ.get("COLLECTION_GUARD_DISABLE") == "1":
        return
    mission = _resolve_mission_dir()
    if mission is None:
        return  # no mission context -> standalone/manual use -> allow
    state_file = mission / "state" / "workflow-state.json"
    if not state_file.is_file():
        return  # no active workflow run -> allow
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return  # unreadable state -> do not block legitimate use
    current = state.get("current_state")
    if current == "CODING":
        return
    sys.stderr.write(
        f"REFUSED: '{tool_name}' is a data-COLLECTION tool and may run only in the "
        f"CODING state, but the workflow is in '{current}'. Data collection "
        f"(start/stop log, airplane toggle, iPerf, RDT deploys) is the Coder's job; "
        f"the current agent is READ-ONLY toward the environment (download + parse "
        f"an already-collected trace only). If this is intentional manual use "
        f"outside the workflow, set COLLECTION_GUARD_DISABLE=1.\n"
    )
    sys.exit(3)
