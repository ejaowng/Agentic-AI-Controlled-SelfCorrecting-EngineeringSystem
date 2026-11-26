#!/usr/bin/env python3
"""
MO attribute-ownership + generic role-consistency helpers (feature-independent).

Why this module exists
----------------------
Two confirmed, feature-independent correctness gaps are addressed here and ONLY
here, so the Feature Author OUTPUT gate and the Planner OUTPUT gate can REUSE the
exact same logic (no second ownership system, no duplicated role check):

  1. MO ATTRIBUTE OWNERSHIP. A technical declaration pairs an attribute with an
     owning MO class (e.g. "NRCellDU::cellBarred"). A wrong pairing (e.g.
     "NRCellDU::connModeUeAllowedToBarredCellType") must not be silently accepted.
     The ONLY independent ownership evidence used here is the mission's NODE
     SNAPSHOT(S) — the real MO tree dumped from a node. The Feature Author's own
     Key MOs / feature-requirements.json are the CLAIM being judged and are NEVER
     used as proof. Free-form MOBasic text is NOT treated as authoritative (it is
     incomplete); it is deliberately ignored here so a prose gap can never
     manufacture a false VERIFIED or a false MISMATCH.

  2. GENERIC ROLE-TO-MO CONSISTENCY. The plan and the command security scope
     (allowed_mos.json) both assign a `role` to each MO. This module checks only
     that those declarations are MUTUALLY CONSISTENT — the same concrete MO is not
     given two different base roles, and a mutation's target role agrees across
     declarations. It hardcodes NO feature, cell role, MO class, attribute, or
     operation, and assumes NO one-to-one role<->MO-class relationship.

Three ownership outcomes (never collapse UNKNOWN into VERIFIED):
  VERIFIED : a snapshot block owned by `mo_class` contains `attribute`.
  MISMATCH : snapshots DO contain `attribute`, but only under OTHER MO class(es)
             -> the independent source reliably establishes a different owner.
  UNKNOWN  : `attribute` is absent from every snapshot -> insufficient evidence.

This module is pure/deterministic and has no side effects. It degrades safely:
no readable snapshot -> every attribute is UNKNOWN (nothing is falsely verified
or falsely contradicted).
"""
from __future__ import annotations

import re
from pathlib import Path

# An attribute line in a moshell/node snapshot: lowerCamelCase name, >=2 spaces,
# then a value. (e.g. "cellBarred                           1 (NOT_BARRED)")
_ATTR_LINE = re.compile(r"^([a-z][A-Za-z0-9_]*)\s{2,}\S")

# A fully-qualified MO header line is an FDN: Class=key[,Class=key...] at end of
# line (the snapshot prints the FDN on its own line between '====' rules).
_FDN_HEADER = re.compile(
    r"([A-Z][A-Za-z0-9]*=[^\s,]+(?:,[A-Z][A-Za-z0-9]*=[^\s,]+)*)\s*$")

# A backtick/`::`/`=` MO::attribute or MO=... pairing token used in feature.md and
# plans. Feature-independent: matches STRUCTURE, names nothing specific.
_MO_CLASS = r"[A-Z][A-Za-z0-9]*"
_ATTR = r"[a-z][A-Za-z0-9_]*"


def snapshot_paths_from_env(mission_dir, here) -> list[Path]:
    """Resolve the mission's node-snapshot files from mission.env SNAPSHOTS.

    Mirrors generate_test_planner_input.py exactly: names come from
    mission.env SNAPSHOTS (comma-separated) and resolve under ../../networkNodes
    relative to the validation dir (`here`). Feature-independent. Returns [] when
    mission.env is unreadable or SNAPSHOTS is unset (-> all UNKNOWN, never false)."""
    mission_dir = Path(mission_dir)
    here = Path(here)
    env_path = mission_dir / "mission.env"
    if not env_path.exists():
        return []
    names: list[str] = []
    try:
        for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("SNAPSHOTS=") and "=" in line:
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                names = [s.strip() for s in val.split(",") if s.strip()]
                break
    except OSError:
        return []
    snap_dir = (here / ".." / ".." / "networkNodes").resolve()
    return [snap_dir / n for n in names]


def last_rdn_class(fdn: str) -> str:
    """Owning MO class = the class of the LAST RDN in an FDN.
    'GNBCUCPFunction=1,UeMC=1,UeMCCellProfile=Default' -> 'UeMCCellProfile'."""
    last = fdn.strip().split(",")[-1]
    return last.split("=", 1)[0].strip()


def build_owner_map(snapshot_paths) -> dict[str, set[str]]:
    """attribute -> {owning MO classes} built from NODE SNAPSHOTS ONLY.

    Independent of any Feature-Author/plan artifact. Returns {} when no snapshot
    is readable (every attribute then classifies UNKNOWN — never a false verdict).
    """
    owner: dict[str, set[str]] = {}
    for sp in snapshot_paths or []:
        p = Path(sp)
        if not p.exists():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        cur_class: str | None = None
        for line in text.splitlines():
            stripped = line.strip()
            h = _FDN_HEADER.search(stripped)
            # A header is a line that is (essentially) just an FDN, not an
            # "attr   FDN-valued" line. Heuristic: the match must cover the whole
            # stripped line (allowing a leading index number the dump prints).
            if h and _is_header_line(stripped, h):
                cur_class = last_rdn_class(h.group(1))
                continue
            m = _ATTR_LINE.match(line)
            if m and cur_class:
                owner.setdefault(m.group(1), set()).add(cur_class)
    return owner


def _is_header_line(stripped: str, h: re.Match) -> bool:
    """True if the line is an MO-FDN header (the FDN is the line, possibly after a
    leading dump index), not an attribute whose VALUE happens to be an FDN."""
    before = stripped[: h.start()].strip()
    # Allowed 'before': empty, or a pure integer index the snapshot prints.
    return before == "" or before.isdigit()


def classify_ownership(mo_class: str, attribute: str, owner_map: dict) -> str:
    """VERIFIED | MISMATCH | UNKNOWN for one (MO class, attribute) pairing."""
    owners = owner_map.get(attribute)
    if not owners:
        return "UNKNOWN"
    return "VERIFIED" if mo_class in owners else "MISMATCH"


# --------------------------------------------------------------------------- #
# Extraction of declared (MO class, attribute) pairings from feature.md Key MOs
# (the CLAIM to judge) and from a plan. These are feature-independent: they parse
# the structural "`MO`::`attribute`" / "MO::attribute" / mo_dependencies shapes.
# --------------------------------------------------------------------------- #
_PAIR_BT = re.compile(rf"`({_MO_CLASS})`[^`\n]{{0,40}}?`({_ATTR})`")
_PAIR_COLON = re.compile(rf"\b({_MO_CLASS})::({_ATTR})\b")


def pairs_from_key_mos(key_mos_body: str) -> set[tuple[str, str]]:
    """Declared (MO class, attribute) pairings in the Key MOs section body.

    Recognizes 'MO::attr' and '`MO` ... `attr`' forms. Feature-independent; the
    patterns name nothing specific. A section listing an MO and, nearby, one of
    its attributes in backticks yields a pairing to judge."""
    pairs: set[tuple[str, str]] = set()
    body = key_mos_body or ""
    for m in _PAIR_COLON.finditer(body):
        pairs.add((m.group(1), m.group(2)))
    for m in _PAIR_BT.finditer(body):
        pairs.add((m.group(1), m.group(2)))
    return pairs


def _class_of_mo_ref(mo_ref: str) -> str:
    """Owning class of an MO reference/DN: last RDN class, else the bare class."""
    if not mo_ref:
        return ""
    ref = mo_ref.strip().strip("`")
    if "=" in ref:
        return last_rdn_class(ref)
    # bare class token (first word)
    return re.split(r"[\s,]", ref, 1)[0]


def plan_attr_pairs(plan: dict):
    """Yield (mo_class, attribute, is_mutation) for a plan's declared MO/attribute
    usages: mo_dependencies[].{mo_name,attribute} and set/get steps that name both
    an MO and an attribute. Feature-independent (no attribute/MO names assumed)."""
    out = []
    for mo in plan.get("mo_dependencies", []) or []:
        if not isinstance(mo, dict):
            continue
        cls = _class_of_mo_ref(mo.get("mo_name", ""))
        attr = (mo.get("attribute") or "").strip()
        if cls and attr:
            out.append((cls, attr, False))
    for s in plan.get("test_steps", []) or []:
        if not isinstance(s, dict):
            continue
        action = s.get("action", "") or ""
        mo_ref = (s.get("mo_ref") or "").strip()
        cls = _class_of_mo_ref(mo_ref) if mo_ref else ""
        if not cls:
            m = re.search(rf"\b{_MO_CLASS}=[^\s;]+", action)
            if m:
                cls = _class_of_mo_ref(m.group(0))
        if not cls:
            continue
        # crude 'verb MO attr [value]' parse to pull the attribute token
        toks = action.split()
        verb = toks[0].lower() if toks else ""
        is_set = verb == "set"
        attr = ""
        # find an attribute-shaped token after the MO reference
        for t in toks[1:]:
            if re.fullmatch(_ATTR, t):
                attr = t
                break
        if cls and attr:
            out.append((cls, attr, is_set))
    return out


# --------------------------------------------------------------------------- #
# Generic role-to-MO consistency (no feature/role/MO/attr/op hardcoded).
# --------------------------------------------------------------------------- #
_BASE_ROLE = re.compile(r"^([A-Za-z]+)")


def base_role(role: str) -> str:
    """The base role token (strip '_suffix' qualifiers), uppercased.
    'SCell_carrier' -> 'SCELL'. Empty string if none."""
    if not role:
        return ""
    m = _BASE_ROLE.match(role.strip())
    return m.group(1).upper() if m else ""


def _mo_key(mo_ref: str) -> str:
    return (mo_ref or "").strip().strip("`")


def collect_declared_roles(plan: dict, allowed_mos: dict) -> dict[str, set[str]]:
    """mo_id -> {base roles} gathered from BOTH allowed_mos.json and the plan's own
    network_configuration / mo_dependencies role mentions (when present). Only
    declarations that EXIST are compared — nothing is invented."""
    roles: dict[str, set[str]] = {}

    def add(mo_id: str, role: str):
        br = base_role(role)
        if mo_id and br:
            roles.setdefault(mo_id, set()).add(br)

    for m in (allowed_mos or {}).get("mos", []) or []:
        if isinstance(m, dict):
            add(_mo_key(m.get("mo_id", "")), m.get("role", ""))
    # Plans may carry a role on network_configuration / mo_dependencies entries.
    for nc in (plan or {}).get("network_configuration", []) or []:
        if isinstance(nc, dict) and nc.get("role"):
            add(_mo_key(nc.get("mo_id") or nc.get("mo_name") or ""), nc.get("role"))
    for mo in (plan or {}).get("mo_dependencies", []) or []:
        if isinstance(mo, dict) and mo.get("role"):
            add(_mo_key(mo.get("mo_name", "")), mo.get("role"))
    return roles


def role_consistency_violations(plan: dict, allowed_mos: dict) -> list[str]:
    """Return '[role] ...' violations for INTERNAL role-declaration conflicts.

    Generic: a single concrete MO assigned two DIFFERENT base roles across the
    plan + allowed_mos is a conflict. It does NOT forbid any particular role,
    MO, or operation, and tolerates many MOs sharing one role and one MO class
    appearing under several roles across different instances (no 1:1 assumption).
    """
    out: list[str] = []
    roles = collect_declared_roles(plan, allowed_mos)
    for mo_id, base_set in sorted(roles.items()):
        if len(base_set) > 1:
            out.append(
                f"[role] MO '{mo_id}' is assigned conflicting roles {sorted(base_set)} "
                "across the plan and allowed_mos.json; a single MO instance must have "
                "one consistent role"
            )
    return out
