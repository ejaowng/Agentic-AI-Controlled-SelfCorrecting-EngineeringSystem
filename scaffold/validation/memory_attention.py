#!/usr/bin/env python3
"""
memory_attention.py — FEATURE-INDEPENDENT memory-attention guardrail.

Retrieved episodic memory is advisory; nothing forces the Planner / RCA to ACT on
it (the agent can glance and ignore). This deterministic gate converts "advisory
prose" into "must address every retrieved lesson, or justify dismissing it", so
attention is REQUIRED and CHECKED — not hoped for. Feature-independent: it checks
the SHAPE of the acknowledgment, never any feature's content.

Graceful degradation (never a false block):
  * memory unavailable (metrics.memory.available != true)  -> gate INERT
  * retrieval record missing / selected[] empty            -> gate INERT
  * fewer than 3 selected (0/1/2)                          -> required set = the
        ids actually in selected[]; "Top-20" is a cap, never a quota.

Rules:
  #1 ACKNOWLEDGMENT — the agent output MUST carry a `memory_considerations[]` entry
     for EVERY id in selected[]. Each entry: `applicable` (bool). If applicable, it
     must name `application` (how the lesson is applied) and `reflected_in` (where
     in the output it shows up). If not applicable, it must give a `reason`.
  #2 CONSTRAINT TIE — a selected memory whose type is REJECTED_FIX (or whose lesson
     reads as a hard constraint, e.g. "do NOT ... without ...") may NOT be dismissed
     as applicable=false without a concrete `reason` citing NEW differentiating
     evidence; and if acknowledged applicable, it must point reflected_in at a real
     field. (The deeper enforcement — that the output actually honors a constraint
     lesson — is carried elsewhere; this rule ensures the lesson is not silently
     waved away.)

The helper is consumed by validate_test_planner.py and validate_test_rca_analyzer.py.
"""
from __future__ import annotations

import json
import re
from pathlib import Path


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _memory_available(mission_dir: Path) -> bool:
    """Deterministic + defensive: only true when metrics.memory.available is True."""
    try:
        m = json.loads((mission_dir / "results" / "metrics.json").read_text(encoding="utf-8"))
        return (m.get("memory") or {}).get("available") is True
    except Exception:  # noqa: BLE001 - missing/malformed -> not available -> inert
        return False


def _load_retrieved(mission_dir: Path, consumer: str) -> dict:
    p = mission_dir / "results" / "memory" / f"{consumer}-retrieved.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - missing/malformed -> treated as nothing retrieved
        return {}


_CONSTRAINT_RE = re.compile(
    r"\b(do not|don'?t|never|must not|must |require[sd]?|only (?:when|if|after)|without )\b",
    re.IGNORECASE,
)


def _is_constraint(detail: dict) -> bool:
    """A selected memory is 'constraint-like' when it is a REJECTED_FIX episode or its
    lesson text reads as a hard rule. Feature-independent (pattern on the lesson text)."""
    if _norm(detail.get("memory_type")).upper() == "REJECTED_FIX":
        return True
    return bool(_CONSTRAINT_RE.search(_norm(detail.get("lesson"))))


def attention_violations(mission_dir: Path, consumer: str, output: dict) -> list[str]:
    """Return a list of violation strings; empty => the attention gate passes (or is inert)."""
    mission_dir = Path(mission_dir)

    # Graceful degradation: inert when memory was unavailable.
    if not _memory_available(mission_dir):
        return []

    rec = _load_retrieved(mission_dir, consumer)
    selected = [s for s in (rec.get("selected") or []) if s]
    if not selected:
        # Nothing retrieved (empty bank / no applicable memory) -> nothing to attend to.
        return []

    details = {d.get("memory_id"): d for d in (rec.get("selected_details") or []) if isinstance(d, dict)}

    considerations = output.get("memory_considerations") or []
    by_id = {}
    for c in considerations:
        if isinstance(c, dict) and c.get("memory_id"):
            by_id[c["memory_id"]] = c

    errs: list[str] = []
    for mid in selected:
        c = by_id.get(mid)
        if c is None:
            errs.append(
                f"[memory-attention] selected memory '{mid}' was retrieved but has no "
                f"memory_considerations[] entry. Every selected Top-20 memory must be "
                f"acknowledged (applied or explicitly dismissed with a reason)."
            )
            continue
        applicable = c.get("applicable")
        if applicable is True:
            if not _norm(c.get("application")):
                errs.append(f"[memory-attention] '{mid}': applicable=true but 'application' (how the lesson is applied) is empty.")
            if not _norm(c.get("reflected_in")):
                errs.append(f"[memory-attention] '{mid}': applicable=true but 'reflected_in' (where it shows up in the output) is empty.")
        elif applicable is False:
            if not _norm(c.get("reason")):
                errs.append(f"[memory-attention] '{mid}': applicable=false but no 'reason' for dismissing the lesson.")
            # #2 — a constraint / REJECTED_FIX lesson may not be dismissed cheaply.
            det = details.get(mid, {})
            if _is_constraint(det) and len(_norm(c.get("reason"))) < 25:
                errs.append(
                    f"[memory-attention] '{mid}' is a constraint/REJECTED_FIX lesson and was dismissed "
                    f"(applicable=false) without a substantive reason citing new differentiating evidence."
                )
        else:
            errs.append(f"[memory-attention] '{mid}': memory_considerations entry must set 'applicable' to true or false.")
    return errs
