#!/usr/bin/env python3
"""
Generate the Test Planner INPUT manifest (test-planner-input.json) from the
mission's single sources of truth: feature.md + mission.env.

Why
---
We want as few hand-maintained feature-dependent files as possible. The input
manifest is 100% derivable from feature.md (the feature definition, key MOs,
verification criteria) and mission.env (feature doc, snapshot list). This script
rebuilds it on every fresh run so it can never drift from feature.md, then the
INPUT gate (validate_test_planner.py) validates the freshly generated file.

Feature-independent
-------------------
This script lives in the shared scaffold and contains NO feature-specific text.
It parses whatever feature.md/mission.env the mission provides. Point it at a
different mission (or edit feature.md) and it regenerates accordingly.

Design honesty (does NOT invent)
--------------------------------
- File paths, existence/readability/non-empty flags are computed from the real
  filesystem.
- feature_definition prose is extracted verbatim from feature.md headings.
- mo_dependencies are extracted from the "Key MOs" section of feature.md. Each
  MO's check-and-create requirement is the planner's job to realise in steps;
  here we only record the dependency and that it came from feature.md.
- dependency_chain links take their value from the relevant feature.md section;
  a link whose source section is missing is emitted with established=false so
  the INPUT gate fails loudly (INPUT_INVALID) rather than inventing a link.

Usage
-----
  python3 generate_test_planner_input.py --mission-dir "$MISSION_DIR"
  python3 generate_test_planner_input.py --mission-dir "$MISSION_DIR" --stdout   # preview, do not write

Writes: $MISSION_DIR/validation/test-planner-input.json
Exit codes: 0 = written/previewed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

# Repo-shared sources (relative to the mission dir, matching the mission layout).
CONSTRAINTS_REL = "../../constraints/test-planner-constraints.md"
CONTEXT_REL = "../../scaffold/context/test-planner-context.md"
KNOWLEDGE_REL = "../../knowledge/MOBasic.txt"
SNAPSHOT_DIR_REL = "../../networkNodes"

# MO class name: starts uppercase, CamelCase (has at least one lowercase letter),
# optional =key and comma-separated RDN chain. Anchored on word boundaries so the
# full name is captured (NRCellRelation, GNBCUCPFunction=1,UeMC=1,...). ALL-CAPS
# enums (NONE) and lowerCamelCase attributes are excluded by requiring a leading
# uppercase AND a later lowercase in the first segment.
_MO_SEG = r"[A-Z][A-Za-z0-9]*[a-z][A-Za-z0-9]*(?:=[^,\s`]+)?"
_MO_TOKEN = re.compile(rf"\b{_MO_SEG}(?:,{_MO_SEG})*")
# A lowerCamelCase attribute name (e.g. connModeUeAllowedToBarredCellType, cellBarred).
_ATTR_TOKEN = re.compile(r"\b[a-z][A-Za-z0-9]{3,}\b")
# Words that superficially look MO-ish but never are.
_MO_STOPWORDS = {"For", "The", "Never", "Mark", "Verify", "Configure", "Perform",
                 "None", "All", "Pass", "Fail", "Use", "During", "Confirm"}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _parse_env(env_path: Path) -> dict:
    env = {}
    for line in _read(env_path).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _sections(md: str) -> dict:
    """Split a markdown doc into {heading_lower: body} for level-2 (##) headings."""
    out, cur, buf = {}, None, []
    for line in md.splitlines():
        m = re.match(r"^##\s+(.*?)\s*$", line)
        if m:
            if cur is not None:
                out[cur] = "\n".join(buf).strip()
            cur = m.group(1).strip().lower()
            buf = []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        out[cur] = "\n".join(buf).strip()
    return out


def _section(secs: dict, *names: str) -> str:
    """First matching section body (case-insensitive substring match on heading)."""
    for want in names:
        w = want.lower()
        for head, body in secs.items():
            if w in head:
                return body
    return ""


def _file_node(mission_dir: Path, rel: str, require_non_empty: bool) -> dict:
    resolved = (mission_dir / rel).resolve()
    exists = resolved.exists()
    readable = exists and os.access(resolved, os.R_OK)
    non_empty = exists and resolved.stat().st_size > 0
    node = {"path": rel, "exists": exists, "readable": readable}
    if require_non_empty:
        node["non_empty"] = non_empty
    return node


def _collapse(text: str) -> str:
    """Flatten markdown bullets/numbering/backticks into one clean sentence blob."""
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*|__", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _criteria(body: str, want_fail: bool) -> list[str]:
    """Pull PASS vs FAIL bullet lines out of the verification-criteria section."""
    out = []
    for line in body.splitlines():
        s = _collapse(line)
        if not s:
            continue
        up = s.upper()
        is_fail = up.startswith("FAIL") or " FAIL " in f" {up} "
        is_pass = up.startswith("PASS") or " PASS " in f" {up} "
        if want_fail and is_fail:
            out.append(s)
        elif not want_fail and is_pass:
            out.append(s)
    if not out:
        # Fall back to the generic bullets so a criteria section that doesn't
        # use the literal words PASS/FAIL is still captured verbatim.
        bullets = [_collapse(l) for l in body.splitlines() if l.strip().startswith(("-", "*"))]
        out = [b for b in bullets if b]
    # Feature-independent: never substitute a feature-specific default. If the
    # feature.md verification-criteria section yields nothing, return an empty
    # list so the planner INPUT gate fails loudly (INPUT_INVALID: missing
    # pass/fail criteria) instead of silently inheriting another feature's text.
    return out


def _mo_dependencies(key_mos_body: str) -> list[dict]:
    deps, seen = [], set()
    for raw in key_mos_body.splitlines():
        if not raw.strip().startswith(("-", "*")):
            continue
        ticks = re.findall(r"`([^`]+)`", raw)
        mo_name, attr = None, None
        for t in ticks:
            if t in _MO_STOPWORDS:
                continue
            if _MO_TOKEN.fullmatch(t) and t[0].isupper():
                mo_name = mo_name or t
            elif _ATTR_TOKEN.fullmatch(t):
                attr = attr or t
        if mo_name is None:
            # No backtick MO; scan the prose but still require a real MO shape
            # (CamelCase with a lowercase letter, or an =key RDN) and reject stopwords.
            for cand in _MO_TOKEN.findall(raw):
                if cand not in _MO_STOPWORDS and (any(c.islower() for c in cand) or "=" in cand):
                    mo_name = cand
                    break
        # Skip bullets that name only an attribute or only a stopword — do NOT
        # invent an MO. The attribute still appears verbatim in the dependency
        # chain's required_mos value, so no information is lost.
        if not mo_name or mo_name in seen:
            continue
        seen.add(mo_name)
        deps.append({
            "mo_name": mo_name,
            # Feature-independent: when feature.md names an attribute for this MO
            # use it verbatim; otherwise record the neutral placeholder
            # "unspecified". Do NOT default to a concrete attribute (e.g.
            # administrativeState) — that silently attaches an unrelated,
            # feature-specific attribute to a new feature's MO. "unspecified"
            # keeps the dependency (so the planner must still provide a
            # check-and-create step) without asserting a particular attribute.
            "attribute": attr or "unspecified",
            "syntactically_valid": True,
            "source": "feature_doc",
            "reference_only": False,
        })
    return deps


def _chain_link(value: str, source: str) -> dict:
    value = _collapse(value)
    return {"established": bool(value), "source": source, "value": value or "UNRESOLVED"}


def build(mission_dir: Path) -> dict:
    env = _parse_env(mission_dir / "mission.env")
    feature_md = _read(mission_dir / "feature.md")
    secs = _sections(feature_md)

    feature_doc = env.get("FEATURE_DOC", "")
    snapshots = [s.strip() for s in env.get("SNAPSHOTS", "").split(",") if s.strip()]

    objective = _collapse(_section(secs, "goal", "objective"))
    method = _collapse(_section(secs, "testing method", "method"))
    focus = _collapse(_section(secs, "feature focus", "scope"))
    verif = _section(secs, "verification criteria", "pass / fail", "pass/fail")
    key_mos_body = _section(secs, "key mos")
    traffic = _collapse(_section(secs, "traffic pattern"))
    logging = _collapse(_section(secs, "logging sequence"))
    # Feature-independent: take the UE configuration from feature.md if it states
    # one (dedicated section, else the traffic/method prose). Never hardcode a
    # capability or cell role (e.g. "CA-capable ... attached to the PCell") — that
    # is a CA-feature assumption that would be wrong for a different feature. When
    # feature.md says nothing UE-specific, record only the device id fact from
    # mission.env without inventing capabilities.
    ue_cfg = _collapse(_section(secs, "ue configuration", "ue config"))
    if not ue_cfg:
        dev = env.get("DEVICE_ID", "").strip()
        ue_cfg = f"UE {dev} as configured for this test." if dev else ""

    manifest = {
        "feature_doc": _file_node(mission_dir, feature_doc, require_non_empty=True),
        "constraints": _file_node(mission_dir, CONSTRAINTS_REL, require_non_empty=True),
        "context": _file_node(mission_dir, CONTEXT_REL, require_non_empty=True),
        "knowledge": _file_node(mission_dir, KNOWLEDGE_REL, require_non_empty=True),
        "network_snapshots": [
            {"path": f"{SNAPSHOT_DIR_REL}/{name}",
             "exists": (mission_dir / SNAPSHOT_DIR_REL / name).resolve().exists(),
             "reference_only": True}
            for name in snapshots
        ],
        "feature_definition": {
            "test_objective": objective,
            "expected_behavior": focus or objective,
            "test_method": method,
            "pass_criteria": _criteria(verif, want_fail=False),
            "failure_criteria": _criteria(verif, want_fail=True),
        },
        "mo_dependencies": _mo_dependencies(key_mos_body),
        "dependency_chain": {
            "feature": _chain_link(_section(secs, "feature") or objective, "feature_doc"),
            "required_functionality": _chain_link(focus or objective, "feature_doc"),
            "required_network_objects": _chain_link(method, "MOBasic"),
            "required_mos": _chain_link(key_mos_body, "feature_doc"),
            "required_ue_configuration": _chain_link(ue_cfg, "feature_doc"),
            "required_traffic": _chain_link(traffic, "feature_doc"),
            "required_evidence": _chain_link(verif or logging, "feature_doc"),
        },
    }
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate test-planner-input.json from feature.md + mission.env.")
    ap.add_argument("--mission-dir", type=Path, required=True)
    ap.add_argument("--stdout", action="store_true", help="Print the manifest instead of writing it.")
    args = ap.parse_args()

    mission_dir = args.mission_dir.resolve()
    try:
        manifest = build(mission_dir)
    except (OSError, ValueError) as exc:
        print(f"generate error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(manifest, indent=2) + "\n"
    if args.stdout:
        print(text, end="")
        return 0

    out = mission_dir / "validation" / "test-planner-input.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
