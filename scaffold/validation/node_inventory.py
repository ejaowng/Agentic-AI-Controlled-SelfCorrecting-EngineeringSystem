#!/usr/bin/env python3
"""
node_inventory.py — shared, feature-independent multi-node mission.env resolver.

Why this module exists
----------------------
mission.env intentionally supports MULTIPLE node records, each expressed with the
SAME flat keys repeated per block:

    # Node 1 - CRGNB
    NODE_IP="2001:1B70:4294:FD0A::2D"
    NODE_TYPE="CRGNB"
    NODE_GNB_ID="1687110"
    NODE_DU_FUNCTION="GNBDUFunction=16871103001_5GDU_PLDL10"

    # Node 2 - MSRBS
    NODE_IP="2001:1b70:4294:fd11::22"
    NODE_TYPE="MSRBS"
    NODE_GNB_ID="1170"
    NODE_DU_FUNCTION="GNBDUFunction=11700001_5GDU_BS1170"

Normal shell `source` and ordinary env-dict parsing COLLAPSE the repeated keys to
a single first/last assignment, destroying record identity. Different consumers
then disagreed on which node they meant (fsm.py read the FIRST NODE_GNB_ID via a
`break`; the env-dict parsers read the LAST), which produced a wrong-node
`correct_node` result in the analyzer INPUT gate.

This module is the SINGLE place that:
  * parses mission.env as ORDERED node blocks (preserving every repeated record),
  * resolves the ONE intended target node via the explicit global selector
    TARGET_NODE_GNB_ID (matched against each block's NODE_GNB_ID), and
  * FAILS CLOSED before any live activity when selection is undeclared, unknown,
    ambiguous, or the node blocks are malformed / GNB ids are not unique.

The raw multi-node mission.env is never modified. Valid repeated records are
never removed, relocated, deduplicated, or rejected merely because field names
repeat — only an UNRESOLVABLE selection fails.

Backward compatibility: an UNAMBIGUOUS single-node mission (exactly one node
block) with no TARGET_NODE_GNB_ID resolves to that one block, exactly as before.

Feature-independent: no feature/MO/trace names; only the four NODE_* fields, the
one selector key, and real file facts.
"""
from __future__ import annotations

from pathlib import Path

# The four per-node fields that make up one node record.
NODE_FIELDS = ("NODE_IP", "NODE_TYPE", "NODE_GNB_ID", "NODE_DU_FUNCTION")
# A block is considered a complete node record only when it carries all of these.
REQUIRED_NODE_FIELDS = ("NODE_IP", "NODE_TYPE", "NODE_GNB_ID", "NODE_DU_FUNCTION")
# The single explicit global selector (matched against each block's NODE_GNB_ID).
SELECTOR_KEY = "TARGET_NODE_GNB_ID"
# Canonical lower-case keys on a resolved record.
_CANON = {
    "NODE_IP": "ip",
    "NODE_TYPE": "type",
    "NODE_GNB_ID": "gnb_id",
    "NODE_DU_FUNCTION": "du_function",
}


class NodeInventoryError(Exception):
    """Raised when the node inventory cannot be resolved to exactly one target.

    The caller MUST treat this as a fail-closed condition (abort before any live
    activity). The message is operator-facing and names the ambiguity.
    """


def _strip_val(raw: str) -> str:
    return raw.strip().strip('"').strip("'")


def parse_node_blocks(env_path: Path) -> list[dict]:
    """Parse mission.env as ORDERED node blocks, preserving every repeated record.

    Segmentation rule (operates on the RAW file, before any dict/shell collapse):
      * A new node block starts at the FIRST node field encountered after either
        a non-node line gap or the previous block's completion. In practice the
        authored layout begins each block with NODE_IP, so a NODE_IP key (or
        re-encountering a field already present in the current block) opens a new
        block. Comment/blank lines do not break a block.
      * Within a block the four NODE_* fields are collected in file order.

    Returns a list of {"NODE_IP":..,"NODE_TYPE":..,"NODE_GNB_ID":..,
    "NODE_DU_FUNCTION":..,"_order": <int>} dicts — one per block, in file order.
    Non-node keys are ignored here (read elsewhere via the normal env parser).
    """
    blocks: list[dict] = []
    cur: dict = {}

    def _flush():
        nonlocal cur
        if cur:
            cur["_order"] = len(blocks)
            blocks.append(cur)
            cur = {}

    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, val = line.partition("=")
        key = key.strip()
        if key not in NODE_FIELDS:
            continue
        # Opening a new block: NODE_IP always starts one; re-seeing a field the
        # current block already has also means a new record began.
        if key == "NODE_IP" or key in cur:
            _flush()
        cur[key] = _strip_val(val)
    _flush()
    return blocks


def _selector_value(env_path: Path) -> str:
    """Return the TARGET_NODE_GNB_ID value from mission.env (last assignment wins
    for this single scalar selector), or "" when absent."""
    val = ""
    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, v = line.partition("=")
        if key.strip() == SELECTOR_KEY:
            val = _strip_val(v)
    return val


def _canonical(block: dict) -> dict:
    return {
        "ip": block.get("NODE_IP", ""),
        "type": block.get("NODE_TYPE", ""),
        "gnb_id": block.get("NODE_GNB_ID", ""),
        "du_function": block.get("NODE_DU_FUNCTION", ""),
    }


def resolve_target_node(env_path: Path | str) -> dict:
    """Resolve mission.env to exactly ONE node record (canonical dict) or FAIL CLOSED.

    Returns {"ip","type","gnb_id","du_function"}.

    Rules:
      * 0 node blocks  -> NodeInventoryError (no node declared).
      * malformed block (missing any of the four NODE_* fields) -> NodeInventoryError.
      * non-unique NODE_GNB_ID across blocks -> NodeInventoryError (ambiguous).
      * exactly 1 block, no selector -> that block (single-node fallback).
      * >1 block, no selector -> NodeInventoryError (undeclared target).
      * selector set:
          - matches exactly 1 block's NODE_GNB_ID -> that block.
          - matches 0 blocks -> NodeInventoryError (unknown).
          - (cannot match >1 because GNB ids are required unique above.)
    """
    env_path = Path(env_path)
    if not env_path.is_file():
        raise NodeInventoryError(f"mission.env not found at {env_path}")

    blocks = parse_node_blocks(env_path)
    if not blocks:
        raise NodeInventoryError(
            "no node record found in mission.env (need NODE_IP/NODE_TYPE/"
            "NODE_GNB_ID/NODE_DU_FUNCTION)")

    # Every block must be a COMPLETE record.
    for b in blocks:
        missing = [f for f in REQUIRED_NODE_FIELDS if not b.get(f)]
        if missing:
            raise NodeInventoryError(
                f"malformed/incomplete node block #{b['_order'] + 1} "
                f"(missing {missing}); every node record must declare all of "
                f"{list(REQUIRED_NODE_FIELDS)}")

    # NODE_GNB_ID must be unique across all parsed blocks.
    gnb_ids = [b["NODE_GNB_ID"] for b in blocks]
    dupes = sorted({g for g in gnb_ids if gnb_ids.count(g) > 1})
    if dupes:
        raise NodeInventoryError(
            f"duplicate NODE_GNB_ID across node blocks: {dupes}. Each node record "
            "must have a unique NODE_GNB_ID so TARGET_NODE_GNB_ID can select one.")

    selector = _selector_value(env_path)

    if not selector:
        if len(blocks) == 1:
            return _canonical(blocks[0])
        raise NodeInventoryError(
            f"{len(blocks)} node blocks present (gnb_ids={gnb_ids}) but "
            f"{SELECTOR_KEY} is not set. A multi-node mission must declare "
            f"{SELECTOR_KEY}=<one of {gnb_ids}> to select the target node.")

    matches = [b for b in blocks if b["NODE_GNB_ID"] == selector]
    if not matches:
        raise NodeInventoryError(
            f"{SELECTOR_KEY}='{selector}' matches no node block "
            f"(available NODE_GNB_ID values: {gnb_ids}).")
    # Uniqueness enforced above, so matches has exactly one element here.
    return _canonical(matches[0])


def write_resolved_env(resolved: dict, out_path: Path | str) -> Path:
    """Write the derived SINGLE-VALUED env file for legacy shell consumers.

    Contains ONLY the four NODE_* keys of the resolved target — no multi-node
    content — so a shell that sources this (after mission.env) can never pick a
    first/last assignment. Returns the written path.
    """
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Auto-generated by node_inventory.resolve_target_node — DO NOT EDIT.",
        "# Single resolved target node; source AFTER mission.env so legacy shell",
        "# consumers use exactly this node (never a first/last raw assignment).",
        f'NODE_IP="{resolved["ip"]}"',
        f'NODE_TYPE="{resolved["type"]}"',
        f'NODE_GNB_ID="{resolved["gnb_id"]}"',
        f'NODE_DU_FUNCTION="{resolved["du_function"]}"',
    ]
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def _main(argv: list[str]) -> int:
    """CLI: resolve + optionally write results/resolved_node.env.

    Usage:
      node_inventory.py --mission-dir <dir> [--write-resolved <path>]
    Exit: 0 = resolved (prints canonical JSON), 3 = fail-closed resolution error,
          2 = usage/IO error.
    """
    import argparse
    import json

    ap = argparse.ArgumentParser(description="Resolve the mission target node (fail-closed).")
    ap.add_argument("--mission-dir", required=True)
    ap.add_argument("--write-resolved", default=None,
                    help="Path to write the derived single-valued resolved_node.env.")
    args = ap.parse_args(argv)

    env_path = Path(args.mission_dir) / "mission.env"
    try:
        resolved = resolve_target_node(env_path)
    except NodeInventoryError as exc:
        print(f"NODE SELECTION FAILED (fail-closed): {exc}", file=__import__("sys").stderr)
        return 3
    except OSError as exc:
        print(f"IO error: {exc}", file=__import__("sys").stderr)
        return 2

    if args.write_resolved:
        write_resolved_env(resolved, args.write_resolved)
    print(json.dumps(resolved, indent=2))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_main(sys.argv[1:]))
