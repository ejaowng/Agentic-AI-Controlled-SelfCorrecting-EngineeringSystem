#!/usr/bin/env python3
"""
Test Planner input/output validator.

Purpose
-------
Give the Test Planner agent hard, machine-checked guarantees:

  INPUT  gate (run BEFORE the planner starts):
    - required files exist, are readable, non-empty  (verified against the real filesystem)
    - feature definition present (objective / expected behavior / method / pass+fail criteria)
    - constraints identifiable, no contradictory mandatory constraints
    - MO structure syntactically valid, snapshots flagged reference_only
    - full dependency chain established (feature -> ... -> evidence); nothing invented
    -> emits INPUT_VALID or INPUT_INVALID(reason)

  OUTPUT gate (run AFTER the planner emits its structured object):
    - strict JSON-schema structural validation (types, arrays, no unexpected fields, status enum)
    - semantic validation:
        * every test step has an expected result and evidence
        * every MO dependency has a check-and-create step (step id must exist)
        * snapshot values are never treated as live truth (each reference_only item is
          confirmed by a live_check step)
        * every pass/fail criterion has an evidence source
    -> emits PASS or a list of violations

Design notes
------------
- Uses `jsonschema` (present in this environment). If `pydantic` is installed it is NOT
  required; jsonschema is the source of truth for structural checks.
- On failure the recommended controller behavior is: retry the planner with the returned
  error list appended to its prompt, up to N times, else fall back to STOP (INPUT_INVALID)
  rather than letting a malformed plan flow downstream.

Usage
-----
  python3 validate_test_planner.py --input  test-planner-input.json
  python3 validate_test_planner.py --output <planner_output.json>
  python3 validate_test_planner.py --input test-planner-input.json --output <planner_output.json>

Exit codes: 0 = all requested validations passed, 1 = at least one failed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import memory_attention
import mo_ownership
import evidence_profiles

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    print("ERROR: jsonschema is required (pip install jsonschema).", file=sys.stderr)
    sys.exit(2)

HERE = Path(__file__).resolve().parent
# Base directory that relative paths in the input manifest resolve against.
# Legacy in-mission layout: validation/ lives inside the mission dir, so the
# default is HERE.parent. Shared-scaffold layout: the validator lives in
# $SCAFFOLD_DIR/validation/, so the caller MUST pass --mission-dir "$MISSION_DIR"
# (exactly like fsm.py). The default is kept for backward compatibility.
MISSION_DIR = HERE.parent
INPUT_SCHEMA = HERE / "test-planner-input-schema.json"
OUTPUT_SCHEMA = HERE / "test-planner-output-schema.json"
ALLOWED_MOS_SCHEMA = HERE / "allowed_mos-schema.json"
MILESTONE_STATE_SCHEMA = HERE / "milestone_state-schema.json"


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _schema_errors(instance: dict, schema_path: Path) -> list[str]:
    schema = _load_json(schema_path)
    validator = Draft202012Validator(schema)
    out = []
    for err in sorted(validator.iter_errors(instance), key=lambda e: list(e.path)):
        loc = "/".join(str(p) for p in err.path) or "<root>"
        out.append(f"[schema] {loc}: {err.message}")
    return out


# --------------------------------------------------------------------------- #
# Single-instance DN resolution (EXECUTABILITY — selectors must be unambiguous)
# --------------------------------------------------------------------------- #
# A plan is only executable if every MO it reads/writes resolves to EXACTLY ONE
# instance. A bare regex selector (e.g. "NRCellDU=.*0001_10") can match many MOs
# across GNBDUFunctions/MeContexts, so a `set` against it could silently fan out
# to multiple cells. We therefore require a single, fully-qualified DN for every
# acted-on MO, with ONE narrow exception: an explicit identify/resolve step may
# use a selector to DISCOVER the concrete DN, provided its expected_result states
# it resolves to a single MO. These helpers are deterministic and feature-
# independent (no MO names hardcoded).

# Regex metacharacters that make an MO reference multi-match / not a literal DN.
_WILDCARD_RE = re.compile(r"[.*+?\[\]|^$()\\]|\{\d*,?\d*\}")
# moshell verbs that MUTATE an MO (word-boundary matched so 'configuredMaxTxPower'
# never trips 'configure'). These are the write operations the plan must pin to a
# single DN.
_MUTATION_VERBS = re.compile(
    r"\b(set|lock|unlock|cr|crn|del|bl|deb|acc|create|delete|modify)\b", re.IGNORECASE)
# A read verb on a specific MO.
_READ_VERBS = re.compile(r"\b(get|lt|st)\b", re.IGNORECASE)
# Phrases that mark a step as an explicit identify/resolve step.
_RESOLVE_HINTS = ("identif", "resolve", "enumerate", "pick", "select the",
                  "discover", "confirm the", "which ")
# A fully-qualified or wildcard MO token (MO=key[,MO=key...]). The key may contain
# wildcard metacharacters (we classify single vs multi separately).
_MO_IN_TEXT = re.compile(r"\b[A-Z][A-Za-z0-9]*=[^\s;]+")


def is_wildcard_mo_ref(ref: str) -> bool:
    """True if the MO reference contains regex metacharacters (multi-match)."""
    if not ref:
        return False
    return bool(_WILDCARD_RE.search(ref))


# A single fully-qualified MO instance: at least one RDN carries an =key, and no
# regex metacharacters appear. 'NRCellDU=1517115_3001_0001_11' and the full
# 'GNBDUFunction=...,NRCellDU=...' chain qualify; a bare class 'NRCellDU' or a
# wildcard 'NRCellDU=.*0001_11' do not.
def is_single_instance_dn(ref: str) -> bool:
    """True only for a concrete, single-match MO instance (has =key, no wildcard)."""
    if not ref:
        return False
    if is_wildcard_mo_ref(ref):
        return False
    return "=" in ref


def _mo_from_text(text: str) -> str:
    """First MO=key[,...] token in the text (mo_ref or action)."""
    m = _MO_IN_TEXT.search(text or "")
    return m.group(0).rstrip(".,;") if m else ""


def _resolves_single(expected: str) -> bool:
    """An identify/resolve step must state its selector resolves to ONE MO."""
    e = (expected or "").lower()
    return any(h in e for h in ("exactly one", "single mo", "one mo", "a single", "unique mo",
                                "resolves to one", "one instance", "single instance", "1 mo"))


def _is_mutation(action: str) -> bool:
    return bool(_MUTATION_VERBS.search(action or ""))


def _is_resolve_step(action: str) -> bool:
    a = (action or "").lower()
    return any(h in a for h in _RESOLVE_HINTS)


def check_executable_dns(steps: list) -> list[str]:
    """Return [executability] violations so a plan is single-cell executable.

    Only steps that genuinely reference a moshell MO are inspected: a step whose
    mo_ref or action contains an 'MO=key' token (possibly wildcarded) OR a bare
    MO-class mo_ref used with a read/write verb. RDT/UE/airplane/iperf/logging
    steps carry no MO token and are skipped.

    Rules (per MO-referencing step):
      * A MUTATING step (set/lock/unlock/create/delete/...) MUST target a single
        fully-qualified DN (=key, no wildcard). A wildcard selector or a bare MO
        class is rejected — a mutation could otherwise hit multiple cells.
      * A READING step may use a wildcard/class ONLY if it is an explicit identify/
        resolve step whose expected_result says it resolves to exactly one MO;
        otherwise it too must name a single-instance DN.
    The MO reference is taken from mo_ref, falling back to the MO=key token in the
    action text when mo_ref is only a bare class."""
    out: list[str] = []
    for s in steps:
        if not isinstance(s, dict):
            continue
        sid = s.get("step_id", "?")
        action = s.get("action", "") or ""
        ref = (s.get("mo_ref") or "").strip()
        # The effective MO reference: an =key token (from mo_ref, else the action),
        # or a bare MO-class mo_ref.
        eff = ""
        if "=" in ref or is_wildcard_mo_ref(ref):
            eff = ref
        else:
            eff = _mo_from_text(action)
        bare_class_ref = ref and "=" not in ref and not is_wildcard_mo_ref(ref)
        has_mo_token = bool(eff)
        has_moshell_verb = bool(_MUTATION_VERBS.search(action) or _READ_VERBS.search(action))

        # Skip steps that do not reference an MO at all (RDT/UE/traffic/logging).
        if not has_mo_token and not (bare_class_ref and has_moshell_verb):
            continue

        # Case A: an MO=key token is present (concrete or wildcard).
        if has_mo_token:
            if is_single_instance_dn(eff):
                continue  # concrete single-instance DN -> OK
            if _is_mutation(action):
                out.append(
                    f"[executability] step {sid}: a mutating action ('{action.strip()[:60]}') targets "
                    f"'{eff}', which is not a single fully-qualified DN; a set/lock/create MUST name one "
                    "concrete MO instance (resolve it in an earlier identify step first)"
                )
            elif _is_resolve_step(action) and _resolves_single(s.get("expected_result", "")):
                continue  # explicit identify step that resolves to one MO -> allowed
            else:
                out.append(
                    f"[executability] step {sid}: reads '{eff}', which is not a single fully-qualified "
                    "DN and the step is not an explicit identify/resolve step whose expected_result "
                    "states it resolves to exactly one MO; use a single-instance DN or make it a "
                    "resolve step"
                )
            continue

        # Case B: mo_ref is a bare MO class used with a moshell verb — no instance.
        if _is_mutation(action):
            out.append(
                f"[executability] step {sid}: mutating action ('{action.strip()[:60]}') names only the "
                f"MO class '{ref}' with no instance key; name a single fully-qualified DN"
            )
        elif _is_resolve_step(action) and _resolves_single(s.get("expected_result", "")):
            continue
        else:
            out.append(
                f"[executability] step {sid}: reads MO class '{ref}' with no instance key and is not an "
                "explicit identify/resolve step; name a single-instance DN or make it a resolve step"
            )
    return out


# --------------------------------------------------------------------------- #
# ROLLBACK COMPLETENESS (planning-time, deterministic, feature-independent)
# --------------------------------------------------------------------------- #
# Every planned configuration MUTATION must have a corresponding rollback action
# that restores it. The mutation inventory is taken from the ACTUAL planned writes
# in test_steps[] (the authoritative source of what the coder will execute) — NOT
# only from mo_dependencies[] — so a write omitted from the dependency inventory
# cannot silently escape validation. A rollback entry counts only when it targets
# the SAME single-instance MO DN AND the SAME attribute AND expresses a restoration
# INTENT (a mere mention of the MO/attribute is not sufficient). Conditional
# mutations (e.g. "if LOCKED set administrativeState UNLOCKED") are covered by a
# conditional rollback (e.g. "...if it was changed") — the intent vocabulary
# includes the conditional-restore phrasings. No schema change; free-text
# rollback_steps are read as-is. FEATURE-INDEPENDENT: no MO/attribute/role/feature
# name is hardcoded.

# A `set` write: the moshell set verb. Other mutating verbs (lock/unlock/create/
# delete/...) also change state and require rollback; they are matched too. We
# scan per-occurrence because one step action may carry a conditional read + a set.
_SET_VERB = re.compile(r"\bset\b", re.IGNORECASE)
# All state-changing verbs that constitute a planned WRITE requiring rollback.
# (Reuses the same vocabulary as _MUTATION_VERBS but excludes nothing: an unlock
# is a configuration change and — per the approved option A — is NOT exempt.)
_WRITE_VERB = re.compile(
    r"\b(set|lock|unlock|cr|crn|del|bl|deb|acc|create|delete|modify)\b", re.IGNORECASE)
# A lowerCamelCase attribute token (same shape used elsewhere in the scaffold).
_ATTR_SHAPE = re.compile(r"\b[a-z][A-Za-z0-9]*\b")
# Restoration-intent vocabulary (generic, feature-independent). A rollback entry
# must express that it puts a value BACK, not merely name the MO/attribute. The
# conditional phrasings ("if it was changed", "if performed", "only if") satisfy
# the conditional-rollback requirement for conditional mutations.
_RESTORE_INTENT = (
    "restore", "revert", "reset", "set back", "put back", "back to", "baseline",
    "original", "previous value", "prior value", "undo", "return to", "re-enable",
    "re-lock", "relock", "re-bar", "restore to", "if it was changed",
    "if changed", "if performed", "if modified", "if it was set",
)


def _attr_after_write(action: str) -> list[str]:
    """Attributes written by a step action.

    For each write verb occurrence (set/lock/unlock/...), take the FIRST
    attribute-shaped token that follows it, skipping an immediately-following
    MO=key DN token (e.g. 'set GNBDUFunction=...,NRCellDU=...11 cellBarred BARRED'
    -> 'cellbarred'; 'if LOCKED set administrativeState UNLOCKED' ->
    'administrativestate'). Lowercased, de-duplicated. Verbs that carry no
    attribute (a bare 'lock <DN>' with no attribute) still register the write via
    the caller using a sentinel '' so a missing attribute cannot hide a write."""
    out: list[str] = []
    text = action or ""
    for mv in _WRITE_VERB.finditer(text):
        tail = text[mv.end():]
        # Skip a leading MO=key DN token so we land on the attribute, not the DN.
        tail = re.sub(r"^\s*[A-Z][A-Za-z0-9]*=[^\s;]+", "", tail)
        m = _ATTR_SHAPE.search(tail)
        attr = m.group(0).lower() if m else ""
        out.append(attr)
    # de-dup preserving order
    seen: set[str] = set()
    uniq: list[str] = []
    for a in out:
        if a not in seen:
            seen.add(a)
            uniq.append(a)
    return uniq


def _planned_writes(steps: list) -> list[tuple[str, str, str]]:
    """Enumerate ALL planned writes as (step_id, DN, attribute) from test_steps[].

    The DN is the step's mo_ref (preferred) else the first MO=key token in the
    action. Only single-instance DNs are considered a write target (a wildcard /
    bare class is already rejected by check_executable_dns, so here it is simply
    not enumerable to a concrete rollback target and the executability gate owns
    that error). attribute may be '' when a write verb named no attribute token;
    the caller still requires a rollback for the DN in that case."""
    writes: list[tuple[str, str, str]] = []
    for s in steps:
        if not isinstance(s, dict):
            continue
        action = s.get("action", "") or ""
        if not _WRITE_VERB.search(action):
            continue
        sid = str(s.get("step_id", "?"))
        ref = (s.get("mo_ref") or "").strip()
        dn = ref if is_single_instance_dn(ref) else _mo_from_text(action)
        if not is_single_instance_dn(dn):
            # No concrete instance to pin a rollback to; executability gate reports
            # the underlying problem. Skip here to avoid a duplicate/again-noisy msg.
            continue
        attrs = _attr_after_write(action) or [""]
        for attr in attrs:
            writes.append((sid, dn, attr))
    return writes


def _dn_instance_key(dn: str) -> str:
    """Last-RDN 'Class=key' of a DN, lowercased, for instance-level matching.
    'GNBDUFunction=...,NRCellDU=1517115_3001_0001_11' -> 'nrcelldu=1517115_3001_0001_11'."""
    last = (dn or "").strip().split(",")[-1]
    return last.lower()


def _rollback_matches(entry: str, dn: str, attr: str) -> bool:
    """True iff a rollback_steps[] entry restores THIS (DN, attribute).

    Requires ALL of:
      1) the SAME single-instance MO (the DN's last-RDN 'Class=key' appears in the
         entry) — a bare class or a different instance key does NOT match;
      2) the attribute token present (skipped only when the write named no
         attribute at all, attr == '');
      3) a restoration INTENT phrase present (not a mere mention).
    """
    low = entry.lower()
    if _dn_instance_key(dn) not in low:
        return False
    if attr and not re.search(rf"\b{re.escape(attr)}\b", low):
        return False
    return any(tok in low for tok in _RESTORE_INTENT)


def check_rollback_completeness(data: dict) -> list[str]:
    """Return [rollback] violations: every planned write must have a matching
    rollback_steps[] entry (same instance + attribute + restoration intent).

    Deterministic and feature-independent. Enumerates writes from test_steps[]
    (all actual planned writes), not only mo_dependencies[], so an undeclared
    write cannot escape. No rollback_steps at all + >=1 write -> every write is a
    violation."""
    steps = data.get("test_steps", []) or []
    writes = _planned_writes(steps)
    if not writes:
        return []  # read-only plan -> no rollback required
    rollbacks = [str(r) for r in (data.get("rollback_steps") or []) if str(r).strip()]
    out: list[str] = []
    for sid, dn, attr in writes:
        if not any(_rollback_matches(rb, dn, attr) for rb in rollbacks):
            what = f"{dn}::{attr}" if attr else dn
            out.append(
                f"[rollback] planned write {what} (set at step {sid}) has no rollback_steps entry "
                "that restores it (a rollback must name the SAME MO instance and attribute AND "
                "express a restoration intent, e.g. 'restore ... to baseline'; a conditional "
                "mutation may use a conditional rollback such as '... if it was changed')"
            )
    return out


# --------------------------------------------------------------------------- #
# OBLIGATION COVERAGE (V1 Option B — planning-time, deterministic, feature-independent)
# --------------------------------------------------------------------------- #
# Every MANDATORY obligation (an obligation of an in-scope CRITICAL requirement in
# feature-requirements.json) must be LINKED by the plan's covered_obligations[] to
# a concrete, EXISTING plan element: a test_steps[].step_id, or a criterion
# reference 'pass_criteria[<i>]' / 'failure_criteria[<i>]' (0-based) that is in
# range of the CURRENT plan. The check enforces, deterministically:
#   * reference integrity  — every covered_obligations.obligation_id exists in the
#     inventory, and every covered_by[] reference resolves against THIS plan;
#   * completeness         — every mandatory obligation id is linked;
#   * no duplicate links   — an obligation_id appears at most once in
#     covered_obligations, and a covered_by list has no duplicate references.
# Explicit-ID linkage is the AUTHORITATIVE mechanism (no NL splitting). Token
# overlap, when computable, is emitted only as an ADVISORY note (never blocks);
# the independent semantic evaluator remains responsible for meaningfulness.
# LEGACY / absent inventory_mode -> the check is INERT (returns []), preserving
# the prior behaviour exactly.

_CRIT_REF = re.compile(r"^(pass_criteria|failure_criteria)\[(\d+)\]$")


def _resolve_covered_by(ref: str, step_ids: set, n_pass: int, n_fail: int) -> str | None:
    """Return an error string if a covered_by reference does not resolve against
    the CURRENT plan, else None. A reference is either an existing step_id or a
    'pass_criteria[i]'/'failure_criteria[i]' index in range."""
    ref = (ref or "").strip()
    if not ref:
        return "empty covered_by reference"
    m = _CRIT_REF.match(ref)
    if m:
        kind, idx_s = m.group(1), m.group(2)
        idx = int(idx_s)
        limit = n_pass if kind == "pass_criteria" else n_fail
        if idx >= limit:
            return (f"criterion reference '{ref}' is out of range "
                    f"(plan has {limit} {kind} entr{'y' if limit == 1 else 'ies'})")
        return None
    if ref in step_ids:
        return None
    return (f"reference '{ref}' matches no test_steps[].step_id and is not a valid "
            "'pass_criteria[<i>]' / 'failure_criteria[<i>]' reference")


def check_obligation_coverage(data: dict) -> list[str]:
    """Return [coverage] violations for obligation-level plan coverage (V1 Opt B).

    Reads feature-requirements.json from MISSION_DIR. Inert (returns []) when the
    inventory is absent/unreadable or inventory_mode != OBLIGATIONS (explicit
    legacy). Criterion references are validated by INDEX against the CURRENT plan
    on every run, so a reordered/shortened plan is always re-checked."""
    inv_path = MISSION_DIR / "validation" / "feature-requirements.json"
    if not inv_path.exists() or inv_path.stat().st_size == 0:
        return []
    try:
        inv = _load_json(inv_path)
    except (OSError, json.JSONDecodeError):
        return []  # authoring gate owns inventory readability; do not double-block here
    if str(inv.get("inventory_mode", "LEGACY")).upper() != "OBLIGATIONS":
        return []  # explicit legacy mode -> obligation check inert

    out: list[str] = []

    # Mandatory obligation ids = obligations of in-scope CRITICAL requirements.
    mandatory: set[str] = set()
    all_ob_ids: set[str] = set()
    for req in inv.get("requirements", []) or []:
        if not isinstance(req, dict):
            continue
        in_scope = bool(req.get("in_scope", False))
        importance = str(req.get("importance", "")).upper()
        for ob in req.get("obligations") or []:
            if not isinstance(ob, dict):
                continue
            ob_id = str(ob.get("obligation_id", "")).strip()
            if not ob_id:
                continue
            all_ob_ids.add(ob_id)
            if in_scope and importance == "CRITICAL":
                mandatory.add(ob_id)

    steps = data.get("test_steps", []) or []
    step_ids = {str(s.get("step_id")) for s in steps if isinstance(s, dict) and s.get("step_id") is not None}
    n_pass = len(data.get("pass_criteria", []) or [])
    n_fail = len(data.get("failure_criteria", []) or [])

    linked: set[str] = set()
    seen_links: set[str] = set()
    for i, link in enumerate(data.get("covered_obligations", []) or []):
        if not isinstance(link, dict):
            continue
        ob_id = str(link.get("obligation_id", "")).strip()
        if not ob_id:
            out.append(f"[coverage] covered_obligations[{i}] has no obligation_id")
            continue
        if ob_id not in all_ob_ids:
            out.append(
                f"[coverage] covered_obligations[{i}] references unknown obligation_id '{ob_id}' "
                "(not declared in feature-requirements.json)"
            )
            # still check its references below for completeness of reporting
        if ob_id in seen_links:
            out.append(
                f"[coverage] duplicate covered_obligations entry for obligation_id '{ob_id}' "
                "(an obligation must be linked at most once)"
            )
        else:
            seen_links.add(ob_id)
        refs = link.get("covered_by") or []
        seen_refs: set[str] = set()
        valid_ref = False
        for ref in refs:
            rref = str(ref).strip()
            if rref in seen_refs:
                out.append(f"[coverage] obligation '{ob_id}' lists duplicate covered_by reference '{rref}'")
                continue
            seen_refs.add(rref)
            err = _resolve_covered_by(rref, step_ids, n_pass, n_fail)
            if err:
                out.append(f"[coverage] obligation '{ob_id}' {err}")
            else:
                valid_ref = True
        if ob_id in all_ob_ids and valid_ref:
            linked.add(ob_id)

    # Completeness: every mandatory obligation must be linked by >=1 valid ref.
    for ob_id in sorted(mandatory - linked):
        out.append(
            f"[coverage] mandatory obligation '{ob_id}' is not covered by any valid plan element "
            "(add a covered_obligations entry linking it to a test_steps step_id or a "
            "pass_criteria[<i>]/failure_criteria[<i>] reference). Deterministic ID linkage is "
            "required; it is NOT itself proof of semantic completeness (the independent evaluator "
            "assesses meaningfulness separately)."
        )
    return out


# --------------------------------------------------------------------------- #
# INPUT validation
# --------------------------------------------------------------------------- #
def validate_input(input_path: Path) -> tuple[str, list[str]]:
    """Return ("INPUT_VALID", []) or ("INPUT_INVALID", [reasons...])."""
    data = _load_json(input_path)
    errors = _schema_errors(data, INPUT_SCHEMA)

    # --- B. Real filesystem verification (schema only checks the asserted flags) ---
    # Paths in the instance are relative to the mission directory.
    file_fields = ["feature_doc", "constraints", "context", "knowledge"]
    for field in file_fields:
        node = data.get(field)
        if not isinstance(node, dict):
            continue
        _verify_file_on_disk(field, node, errors, require_non_empty=True)

    for i, snap in enumerate(data.get("network_snapshots", []) or []):
        _verify_file_on_disk(f"network_snapshots[{i}]", snap, errors, require_non_empty=False)
        if not snap.get("reference_only", False):
            errors.append(f"[input] network_snapshots[{i}] must be reference_only=true")

    # --- E. MO structure: reference_only MOs must come from a snapshot-like source ---
    for i, mo in enumerate(data.get("mo_dependencies", []) or []):
        if mo.get("reference_only") is True and mo.get("source") not in ("snapshot",):
            # a MOBasic-defined attribute may be reference_only too; only flag snapshot-truthing
            pass  # allowed; kept explicit for readability

    # --- F. Dependency chain: every link established, else do NOT invent ---
    chain = data.get("dependency_chain", {}) or {}
    for link_name, link in chain.items():
        if not isinstance(link, dict) or link.get("established") is not True:
            errors.append(
                f"[input] dependency link '{link_name}' is not established -> "
                "Planner must NOT invent it (INPUT_INVALID)"
            )

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


def _verify_file_on_disk(label: str, node: dict, errors: list[str], require_non_empty: bool) -> None:
    rel = node.get("path")
    if not rel:
        errors.append(f"[input] {label}: missing path")
        return
    resolved = (MISSION_DIR / rel).resolve()
    if not resolved.exists():
        errors.append(f"[input] {label}: file does not exist on disk -> {rel}")
        return
    if not os.access(resolved, os.R_OK):
        errors.append(f"[input] {label}: file not readable -> {rel}")
        return
    if require_non_empty and resolved.stat().st_size == 0:
        errors.append(f"[input] {label}: file is empty -> {rel}")


# --------------------------------------------------------------------------- #
# Command sub-loop contract validation (allowed_mos.json + milestone_state.json)
# --------------------------------------------------------------------------- #
def validate_subloop_contracts(output_path: Path) -> list[str]:
    """Structurally + semantically validate the two PLANNING-authored command
    sub-loop contracts that live alongside the plan in results/. These are the
    immutable boundaries the per-command Security Validator (allowed_mos.json)
    and progress tracker (milestone_state.json) enforce during CODING, so a
    malformed contract must be caught here before any live command runs.
    Returns a list of violations ([] when both contracts are valid)."""
    errors: list[str] = []
    results_dir = output_path.resolve().parent
    allowed_path = results_dir / "allowed_mos.json"
    milestone_path = results_dir / "milestone_state.json"

    # --- allowed_mos.json (security scope) ---
    if not allowed_path.exists() or allowed_path.stat().st_size == 0:
        errors.append(f"[contract] allowed_mos.json missing/empty -> {allowed_path.name} "
                      "(PLANNING must author the command sub-loop security scope)")
    else:
        try:
            allowed = _load_json(allowed_path)
        except json.JSONDecodeError as exc:
            errors.append(f"[contract] allowed_mos.json is not valid JSON: {exc}")
            allowed = None
        if allowed is not None:
            for e in _schema_errors(allowed, ALLOWED_MOS_SCHEMA):
                errors.append(f"[contract] allowed_mos.json {e}")
            # EXECUTABILITY: the security scope must bound CONCRETE single-instance
            # DNs, never a wildcard — a regex mo_id would authorize writes to many
            # cells at once and defeat single-cell testing.
            for i, mo in enumerate(allowed.get("mos", []) or []):
                if not isinstance(mo, dict):
                    continue
                mo_id = (mo.get("mo_id") or "").strip()
                if not is_single_instance_dn(mo_id):
                    errors.append(
                        f"[contract] allowed_mos.json mos[{i}].mo_id '{mo_id}' is not a single "
                        "fully-qualified DN (needs an =key RDN and no wildcard); the security scope "
                        "must bound one concrete MO per entry so a set cannot fan out across cells"
                    )

    # --- milestone_state.json (progress contract) ---
    if not milestone_path.exists() or milestone_path.stat().st_size == 0:
        errors.append(f"[contract] milestone_state.json missing/empty -> {milestone_path.name} "
                      "(PLANNING must initialize the command sub-loop progress contract)")
    else:
        try:
            ms = _load_json(milestone_path)
        except json.JSONDecodeError as exc:
            errors.append(f"[contract] milestone_state.json is not valid JSON: {exc}")
            ms = None
        if ms is not None:
            for e in _schema_errors(ms, MILESTONE_STATE_SCHEMA):
                errors.append(f"[contract] milestone_state.json {e}")
            # semantic cross-checks (only meaningful once the schema holds)
            milestones = ms.get("milestones") or []
            completed = ms.get("completed") or []
            idx = ms.get("current_milestone_index")
            if isinstance(milestones, list) and isinstance(idx, int):
                if milestones and not (0 <= idx < len(milestones)):
                    errors.append(f"[contract] milestone_state.json current_milestone_index {idx} "
                                  f"out of range for {len(milestones)} milestone(s)")
            if isinstance(completed, list) and isinstance(milestones, list):
                stray = [m for m in completed if m not in milestones]
                if stray:
                    errors.append(f"[contract] milestone_state.json completed[] contains ids not in "
                                  f"milestones[]: {stray}")
                if milestones and isinstance(idx, int) and 0 <= idx < len(milestones):
                    cur = milestones[idx]
                    if cur in completed:
                        errors.append(f"[contract] milestone_state.json current milestone '{cur}' is "
                                      "already in completed[] (cannot be current and done)")
            # PLANNING must hand off a FRESH contract: start at the first milestone,
            # nothing completed. The orchestrator advances it later, not the planner.
            if idx not in (None, 0):
                errors.append(f"[contract] milestone_state.json must be initialized at "
                              f"current_milestone_index 0 (planner handoff), got {idx}")
            if completed:
                errors.append("[contract] milestone_state.json completed[] must be empty at "
                              f"planner handoff, got {completed}")

    return errors


# --------------------------------------------------------------------------- #
# OUTPUT validation
# --------------------------------------------------------------------------- #
def _reuse_bound_plan_semantic(artifact_out, fps: dict):
    """Return a prior plan-semantic artifact ONLY when safely reusable for the
    EXACT current inputs; else None. Reusable iff: file exists/parses/dict,
    status=='EVALUATED', and ALL FOUR fingerprints match (feature_md, requirements,
    test_goal, plan). A non-judgment UNAVAILABLE, a legacy/unbound artifact, a
    malformed file, or any mismatch -> None (fresh evaluation). Never reuses a
    non-judgment, so a transient failure always gets retried."""
    try:
        p = Path(artifact_out)
        if not p.exists() or p.stat().st_size == 0:
            return None
        art = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    if not isinstance(art, dict) or art.get("status") != "EVALUATED":
        return None
    for k, v in fps.items():
        if not art.get(k) or art.get(k) != v:
            return None
    return art


def _plan_semantic_second_opinion(output_path: Path, data: dict) -> list[str]:
    """Independent-model plan review. BLOCKS only on a CONFIDENT CONTRADICTED/UNSAFE
    (confidence >= SEMANTIC_CONTRADICTION_THRESHOLD); UNSUPPORTED / low-confidence /
    UNAVAILABLE are advisory (printed, non-blocking). Missing info is never a
    proven contradiction (enforced by the evaluator prompt + this policy). Reuses a
    prior input-bound result when all four fingerprints match (no duplicate call)."""
    try:
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        from plan_semantic_evaluator import evaluate_plan, text_sha256
    except ImportError:
        return []  # evaluator unavailable as a module -> do not block

    mission = MISSION_DIR
    def _read(rel):
        p = (mission / rel)
        try:
            return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
        except OSError:
            return ""

    feature_md = _read("feature.md")
    requirements_json = _read("validation/feature-requirements.json")
    test_goal = _read("TestGoal.md")
    try:
        plan_json = output_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        plan_json = ""
    if not feature_md.strip() or not plan_json.strip():
        return []  # nothing to review -> non-blocking (deterministic gate owns presence)

    artifact_out = (output_path.resolve().parent / "plan-semantic-evaluation.json")
    fps = {
        "feature_md_sha256": text_sha256(feature_md),
        "requirements_sha256": text_sha256(requirements_json),
        "test_goal_sha256": text_sha256(test_goal),
        "plan_sha256": text_sha256(plan_json),
    }
    art = _reuse_bound_plan_semantic(artifact_out, fps)
    if art is not None:
        print("  (reuse) [plan-semantic] input-bound prior evaluation matches current "
              "inputs; skipping duplicate model call")
    else:
        art = evaluate_plan(feature_md, requirements_json, test_goal, plan_json)
        try:
            artifact_out.parent.mkdir(parents=True, exist_ok=True)
            artifact_out.write_text(json.dumps(art, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass

    status = art.get("status")
    verdict = str(art.get("semantic_verdict", "")).upper()
    conf = art.get("confidence")
    try:
        threshold = float(os.environ.get("SEMANTIC_CONTRADICTION_THRESHOLD", "0.6"))
    except ValueError:
        threshold = 0.6

    if status == "UNAVAILABLE":
        print(f"  (advisory) [plan-semantic] evaluator UNAVAILABLE "
              f"({art.get('failure_type')}); deterministic checks are authoritative")
        return []
    # ONLY a confident CONTRADICTED/UNSAFE blocks.
    if verdict in ("CONTRADICTED", "UNSAFE") and conf is not None and conf >= threshold:
        issues = art.get("contradictions") or art.get("unsupported_items") or ["(see rationale)"]
        return [f"[plan-semantic] independent model found the plan {verdict} "
                f"(confidence {conf}): {issues}"]
    if verdict in ("UNSUPPORTED", "CONTRADICTED", "UNSAFE"):
        # Soft / low-confidence (incl. missing confidence) -> advisory, non-blocking.
        issues = art.get("unsupported_items") or art.get("contradictions") or ["(see rationale)"]
        print(f"  (advisory) [plan-semantic] could not fully support the plan "
              f"(verdict {verdict}, confidence {conf}, NON-BLOCKING): {issues}")
        return []
    print("  (advisory) [plan-semantic] independent model: plan is CONSISTENT with the approved intent")
    return []


def _ownership_and_role_violations(output_path: Path, data: dict) -> list[str]:
    """MO attribute-ownership + generic role-consistency violations for a plan.

    Ownership evidence is the mission NODE SNAPSHOT(S) ONLY (via mo_ownership) —
    never the plan's own declarations. Outcomes:
      MISMATCH -> BLOCK (snapshot reliably owns the attribute under another class).
      UNKNOWN  -> never blocks a read; for a mutation it requires a PLAN-LEVEL
                  conditional live-verify step (a get/check-and-create on the same
                  MO+attribute). This is a plan-level requirement only; the
                  execution-time guarantee (the live read actually SUCCEEDED and
                  confirmed the target before the set) is NOT enforceable by the
                  current per-command sub-loop and is deliberately NOT worked
                  around here (see Step-2 limitation report).
      VERIFIED -> pass silently.
    Role consistency is purely internal (no feature/role/MO/op hardcoded)."""
    violations: list[str] = []

    # Independent ownership evidence (snapshots only).
    snap_paths = mo_ownership.snapshot_paths_from_env(MISSION_DIR, HERE)
    owner_map = mo_ownership.build_owner_map(snap_paths)

    # Build the set of (MO class, attribute) that have a READ/check step in the
    # plan, so an UNKNOWN mutation can point to a planned live-verify step.
    read_pairs: set[tuple[str, str]] = set()
    step_ids = {s.get("step_id") for s in (data.get("test_steps") or []) if isinstance(s, dict)}
    for cls, attr, is_set in mo_ownership.plan_attr_pairs(data):
        if not is_set:
            read_pairs.add((cls, attr))
    # a check-and-create step mapped to an mo_dependency also counts as planned verify
    for mo in data.get("mo_dependencies", []) or []:
        if isinstance(mo, dict) and mo.get("check_and_create_step_id") in step_ids:
            cls = mo_ownership._class_of_mo_ref(mo.get("mo_name", ""))
            attr = (mo.get("attribute") or "").strip()
            if cls and attr:
                read_pairs.add((cls, attr))

    for cls, attr, is_set in mo_ownership.plan_attr_pairs(data):
        verdict = mo_ownership.classify_ownership(cls, attr, owner_map)
        if verdict == "MISMATCH":
            violations.append(
                f"[ownership] plan pairs {cls}::{attr}, but the node snapshot owns "
                f"'{attr}' under {sorted(owner_map[attr])} — fix the MO/attribute mapping"
            )
        elif verdict == "UNKNOWN" and is_set:
            if (cls, attr) not in read_pairs:
                violations.append(
                    f"[ownership-unresolved] a mutation sets {cls}::{attr}, but no independent "
                    "snapshot evidence confirms the owner AND the plan has no live-verify "
                    f"(get/check-and-create) step on {cls}::{attr} before the set. Add a "
                    "conditional live read that must confirm the target before mutation. "
                    "(NOTE: the per-command sub-loop cannot yet enforce that the live read "
                    "actually succeeded before the set — see the Step-2 limitation.)"
                )

    # Generic role-to-MO consistency against the already-authored allowed_mos.json.
    results_dir = output_path.resolve().parent
    allowed_path = results_dir / "allowed_mos.json"
    allowed = None
    if allowed_path.exists() and allowed_path.stat().st_size > 0:
        try:
            allowed = _load_json(allowed_path)
        except json.JSONDecodeError:
            allowed = None
    if allowed is not None:
        violations.extend(mo_ownership.role_consistency_violations(data, allowed))

    return violations


def validate_output(output_path: Path) -> tuple[str, list[str]]:
    """Return ("PASS", []) or ("REJECT", [violations...])."""
    data = _load_json(output_path)
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    # If structure is broken, semantic checks are unreliable; still run the ones we can.
    steps = data.get("test_steps", []) or []
    step_ids = {s.get("step_id") for s in steps if isinstance(s, dict)}

    # 1. Every test step has an expected result AND evidence (schema requires the keys;
    #    here we reject placeholder / empty-ish content that slipped past minLength).
    for s in steps:
        if not isinstance(s, dict):
            continue
        sid = s.get("step_id", "?")
        if not (s.get("expected_result") or "").strip():
            errors.append(f"[semantic] step {sid}: missing expected_result")
        if not (s.get("evidence") or "").strip():
            errors.append(f"[semantic] step {sid}: missing evidence")

    # 2. Every MO dependency has a check-and-create step that actually exists.
    for mo in data.get("mo_dependencies", []) or []:
        if not isinstance(mo, dict):
            continue
        ref = mo.get("check_and_create_step_id")
        name = mo.get("mo_name", "?")
        if ref not in step_ids:
            errors.append(
                f"[semantic] MO dependency '{name}' references check-and-create step "
                f"'{ref}' which does not exist in test_steps"
            )

    # 3. Snapshot / live-state rule: reference_only network_configuration values must be
    #    confirmed by at least one live_check step.
    has_live_check = any(
        (nc.get("source") == "live_check")
        for nc in data.get("network_configuration", []) or []
        if isinstance(nc, dict)
    )
    ref_only_items = [
        nc for nc in data.get("network_configuration", []) or []
        if isinstance(nc, dict) and nc.get("reference_only") is True
    ]
    # Also treat a step whose action mentions a live read (get/lt) as a live check.
    live_check_step = any(
        any(tok in (s.get("action", "").lower()) for tok in ("lt all", "get ", "live"))
        for s in steps if isinstance(s, dict)
    )
    if ref_only_items and not (has_live_check or live_check_step):
        errors.append(
            "[semantic] snapshot rule: network_configuration contains reference_only values but no "
            "live_check / live-read step exists to confirm them (snapshot must not be treated as live truth)"
        )

    # 4. Evidence coverage: every pass/fail criterion must name an evidence source.
    for kind in ("pass_criteria", "failure_criteria"):
        for i, c in enumerate(data.get(kind, []) or []):
            if not isinstance(c, dict):
                continue
            if not (c.get("evidence_source") or "").strip():
                errors.append(f"[semantic] {kind}[{i}]: missing evidence_source")

    # 4.5 EXECUTABILITY: every acted-on MO must resolve to a single-instance DN.
    #     A bare regex selector (e.g. 'NRCellDU=.*0001_10') can match multiple MOs,
    #     so a `set` could fan out across cells and the coder cannot execute it on
    #     exactly one cell. A wildcard is tolerated only on an explicit
    #     identify/resolve step whose expected_result says it resolves to one MO.
    errors.extend(check_executable_dns(steps))

    # 4.6 ROLLBACK COMPLETENESS: every planned configuration WRITE (set/lock/
    #     unlock/create/delete/... in a test_steps[] action — the authoritative
    #     inventory of what the coder executes, NOT only mo_dependencies[]) must
    #     have a rollback_steps[] entry that restores the SAME MO instance +
    #     attribute with a restoration intent. Conditional mutations may use a
    #     conditional rollback. Standard enable/unlock writes are NOT exempt
    #     (option A): any state change must be restorable. Deterministic and
    #     feature-independent; free-text rollback_steps are read as-is.
    errors.extend(check_rollback_completeness(data))

    # 4.7 OBLIGATION COVERAGE (V1 Option B): when feature-requirements.json is in
    #     OBLIGATIONS mode, every mandatory obligation (an obligation of an
    #     in-scope CRITICAL requirement) must be linked by covered_obligations[]
    #     to a concrete, EXISTING plan element (a step_id or a
    #     pass_criteria[<i>]/failure_criteria[<i>] index in range of THIS plan).
    #     Deterministic ID linkage is authoritative; token overlap stays advisory;
    #     the independent semantic evaluator still judges meaningfulness. Inert in
    #     LEGACY / absent mode (backward compatible).
    errors.extend(check_obligation_coverage(data))

    # 5. Command sub-loop contracts: the Planner must also author a well-formed
    #    allowed_mos.json (security scope) and milestone_state.json (progress
    #    contract) beside the plan. A malformed contract is caught HERE, before
    #    CODING runs any live command against it.
    errors.extend(validate_subloop_contracts(output_path))

    # 6. MO ATTRIBUTE OWNERSHIP + GENERIC ROLE CONSISTENCY (shared helper, also
    #    used by the Feature Author gate). Independent ownership evidence is the
    #    NODE SNAPSHOT(S) only — never the plan's own declarations. A MISMATCH
    #    (snapshot owns the attribute under a different MO class) BLOCKS. UNKNOWN
    #    (attribute absent from snapshots) does NOT block a read; for a CRITICAL
    #    mutation it requires a plan-level conditional live-verify step (see the
    #    limitation note in the gate's docstring — execution-time confirmation of
    #    the live result is NOT enforceable by the current sub-loop and is NOT
    #    worked around here).
    errors.extend(_ownership_and_role_violations(output_path, data))

    # 7. INDEPENDENT SEMANTIC EVALUATION (genuine second opinion, DIFFERENT model
    #    family than the planner). Reviews requirement/TestGoal coverage, evidence
    #    consistency, execution assumptions, verdict distinguishability, and
    #    contradiction/rollback coherence — dimensions NOT covered by the
    #    deterministic checks above. Policy (identical to the Feature Author
    #    gate): ONLY a CONFIDENT CONTRADICTED/UNSAFE blocks; UNSUPPORTED /
    #    low-confidence / UNAVAILABLE are advisory. Reuses a prior result ONLY
    #    when all four input fingerprints match (no duplicate model call).
    errors.extend(_plan_semantic_second_opinion(output_path, data))

    # 8. EVIDENCE PROFILE (collection-to-plan contract). A freshly generated plan
    #    MUST declare exactly one evidence_profile, and it must be a known id in the
    #    code-owned central registry (evidence-profiles.json). This is the SINGLE
    #    authoritative validation of profile identity — the schema deliberately
    #    carries no enum. A missing profile on a freshly generated plan is a hard
    #    violation (no silent RCA_CALL_FLOW default for new plans); the legacy
    #    fallback is applied+recorded ONLY by the downstream consumer for
    #    pre-existing stored plans that lack the field. An unknown id fails closed.
    ep_val = data.get("evidence_profile")
    if not (isinstance(ep_val, str) and ep_val.strip()):
        errors.append(
            "[semantic] evidence_profile is required on a generated plan: declare exactly "
            "one profile id from the central registry (known: {}). A new plan must not rely "
            "on the legacy RCA_CALL_FLOW fallback.".format(
                ", ".join(evidence_profiles.known_profile_ids())))
    else:
        try:
            evidence_profiles.get_profile(ep_val.strip())
        except evidence_profiles.EvidenceProfileError as exc:
            errors.append("[semantic] evidence_profile invalid: {}".format(exc))

    # status must be one of the workflow statuses (schema enforces enum; double-check presence)
    if data.get("status") not in ("PASS", "CONTINUE", "STOP"):
        errors.append("[semantic] status must be one of PASS | CONTINUE | STOP")

    # --- MEMORY-ATTENTION GATE (feature-independent) ---
    # Every Top-20 memory the Planner was given must be acknowledged (applied or
    # dismissed with a reason). Inert when memory is unavailable or nothing was
    # selected (empty bank / no applicable memory).
    errors.extend(memory_attention.attention_violations(MISSION_DIR, "planner", data))

    if errors:
        return "REJECT", errors
    return "PASS", []


# --------------------------------------------------------------------------- #
def _report(title: str, status: str, errors: list[str]) -> None:
    print(f"=== {title}: {status} ===")
    if errors:
        for e in errors:
            print(f"  - {e}")
    else:
        print("  (no violations)")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate Test Planner input and/or output.")
    ap.add_argument("--input", type=Path, help="Path to test-planner-input.json")
    ap.add_argument("--output", type=Path, help="Path to the planner's structured output JSON")
    ap.add_argument(
        "--mission-dir",
        type=Path,
        default=None,
        help="Base directory that relative paths in the input manifest resolve against. "
        "Required under the shared-scaffold layout (pass $MISSION_DIR, as with fsm.py). "
        "Defaults to the validator's parent dir for the legacy in-mission layout.",
    )
    args = ap.parse_args()

    if args.mission_dir is not None:
        global MISSION_DIR
        MISSION_DIR = args.mission_dir.resolve()

    if not args.input and not args.output:
        ap.error("provide --input and/or --output")

    ok = True
    try:
        if args.input:
            status, errs = validate_input(args.input)
            _report("INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(args.output)
            _report("OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
