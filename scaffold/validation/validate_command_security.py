#!/usr/bin/env python3
"""
Command Security Validator (BLOCKING per-command safety/authorization gate).

Purpose
-------
The second per-command gate in the Test Coder's Command Execution Sub-Loop. It answers ONLY:

        "Is this command safe and authorized to execute?"

completely independent of plan alignment (that is the passive Command Integrity Auditor). It is a
BLOCKING gate and enforces the hard invariant:

        SECURITY_REJECTED  ->  NO EXECUTION   (never "reject -> warn -> execute anyway").

INPUT gate (run BEFORE execution): validates cmd-security-validator-input.json structurally, then
recomputes the four deterministic checks from the command + allowed_mos.json:
  1. Dangerous-command / moshell ALLOWLIST — READ verbs (get/lget/show/...) + CONTROLLED-MODIFY
     (set) allowed; delete/restart/reboot/shutdown and destructive shell constructs prohibited;
     UNKNOWN command => reject (never "if it doesn't look dangerous, allow it").
  2. Credential-leak — command must not carry credentials or expanded secrets.
  3. MO-scope — membership in allowed_mos.json is NOT required (an unlisted MO is NOT rejected on
     membership alone; autonomous discovery is permitted). An EXPLICIT restriction on a MATCHED
     entry is still enforced: a `set` on an MO whose entry withholds MODIFY is rejected.
  4. Parameter/bounds/role — for `set`, an unlisted parameter is NOT rejected on membership alone;
     declared value bounds (allowed_values) and the PCell barring role rule are still enforced.
The INPUT gate emits INPUT_VALID (all four PASS) or INPUT_INVALID (deterministic REJECTED reason).

OUTPUT gate (run AFTER the decision object is produced): validates
cmd-security-validator-output.json structurally, then confirms the decision is internally consistent
(status=APPROVED iff all four checks PASS; any FAIL forces REJECTED; violations align with checks)
and — when --allowed-mos + the command are supplied — that the recorded checks match a recompute.

The allowlist and credential patterns are sourced from the mission moshell/security constraints,
never invented at runtime. If a constraints file is supplied it may extend the defaults.

Usage
-----
  python3 validate_command_security.py --input  validation/cmd-security-validator-input.json \
      --iteration 1 --sequence 7 --allowed-mos allowed_mos.json
  python3 validate_command_security.py --output validation/cmd-security-validator-output.json \
      --iteration 1 --sequence 7 --allowed-mos allowed_mos.json [--command "get NRCellDU=... cellBarred"]

Exit codes: 0 = valid/approved-consistent, 1 = invalid/rejected/inconsistent, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    print("ERROR: jsonschema is required (pip install jsonschema).", file=sys.stderr)
    sys.exit(2)

HERE = Path(__file__).resolve().parent
MISSION_DIR = HERE.parent
INPUT_SCHEMA = HERE / "cmd-security-validator-input-schema.json"
OUTPUT_SCHEMA = HERE / "cmd-security-validator-output-schema.json"

# --------------------------------------------------------------------------- #
# Deterministic allowlist / denylist (defaults; a mission constraints file may extend).
# --------------------------------------------------------------------------- #
READ_VERBS = {"get", "lget", "hget", "show", "st", "lst", "pget", "cvls", "lt"}
MODIFY_VERBS = {"set"}
ALLOWED_VERBS = READ_VERBS | MODIFY_VERBS
DENIED_VERBS = {
    "delete", "del", "rm", "restart", "reboot", "shutdown", "format", "kill", "pkill",
    "chmod", "chown", "acc", "bl", "deb", "cr", "createmo", "deletemo", "mv",
}
# Destructive shell constructs not permitted inside a single command.
SHELL_CONSTRUCTS = [";", "&&", "||", ">>", ">", "|", "$(", "`"]
# Credential markers that must never appear in a command.
CRED_PATTERNS = [
    r"\$MOSHELL_PASSWORD", r"\$RDT_PASSWORD",
    r"password\s*=", r"passwd\s*=", r"token\s*=", r"secret\s*=", r"Authorization\s*:",
]
# Known secret literals from the mission env (presence => leak). Names only; we match the value.
SECRET_LITERALS = [os.environ.get("MOSHELL_PASSWORD", ""), os.environ.get("RDT_PASSWORD", "")]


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


def _resolve(rel: str) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else (MISSION_DIR / rel).resolve()


def _load_allowed_mos(path: str | None) -> tuple[dict | None, str | None]:
    if not path:
        return None, None
    resolved = _resolve(path)
    if not resolved.exists():
        return None, f"allowed_mos does not exist on disk -> {path}"
    try:
        return _load_json(resolved), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"allowed_mos not readable/parseable -> {path}: {exc}"


def _command_verb(command: str) -> str:
    tokens = command.strip().split()
    return tokens[0].lower() if tokens else ""


def _rdn_list(dn: str) -> list[str]:
    """Split a Distinguished Name into its ordered RDN components, lowercased.

    'GNBDUFunction=F,NRCellDU=1517115_3001_0001_11' ->
        ['gnbdufunction=f', 'nrcelldu=1517115_3001_0001_11'].
    Feature-independent: purely structural tokenization of 'Class=key' RDNs on
    commas; it does not interpret any class/key meaning.
    """
    return [p.strip().lower() for p in (dn or "").split(",") if p.strip()]


def _rdn_suffix_equivalent(a: str, b: str) -> bool:
    """True iff one DN's ordered RDN list is an exact SUFFIX of the other's.

    This is the ONLY sanctioned generic full-DN/partial-DN equivalence: a partial
    MO reference (a trailing sub-chain of RDNs, e.g. 'NRCellDU=X' or
    'NRCellCU=Y,NRCellRelation=Z') identifies the SAME instance as a fuller DN
    (e.g. 'GNBDUFunction=F,NRCellDU=X') ONLY when the shorter RDN list matches the
    longer list's TAIL, RDN-for-RDN (class AND key), preserving hierarchy order.
    A single final-RDN coincidence that is NOT an exact ordered tail does not
    qualify — e.g. 'NRCellRelation=Z' alone does NOT match
    '...,NRCellCU=Y,NRCellRelation=Z' unless the full trailing sub-chain matches.
    Requires at least one RDN on each side; an empty list never matches.
    """
    ra, rb = _rdn_list(a), _rdn_list(b)
    if not ra or not rb:
        return False
    shorter, longer = (ra, rb) if len(ra) <= len(rb) else (rb, ra)
    return longer[-len(shorter):] == shorter


def _mo_in_scope(mo: str, allowed: dict) -> tuple[bool, dict | None]:
    """Return (in_scope, entry) for the command MO against allowed_mos entries.

    Resolution order (each step is deterministic and feature-independent):

    1. EXACT MO identity match (string-equal, case-sensitive on key, after trimming).
       Returns the MOST SPECIFIC (longest mo_id) exact match for determinism (exact
       matches are unique by identity, so this is just a stable selection). This
       preserves the existing APPROVED C2 decisions for exact-DN references.

       NOTE (Stage-4 Fix A): the previous raw character-prefix test
       `mo.startswith(allowed_id) or allowed_id.startswith(mo)` was REMOVED. It
       authorized DIFFERENT MO identities whose keys merely share a string prefix
       (e.g. an allowed 'Cell=1' matched a command 'Cell=11'), and it also bypassed
       the ambiguity guard below (a bare-key request string-prefixing several
       entries silently resolved to one). Legitimate full-DN/partial-DN equivalence
       does NOT need character prefixing — it is an RDN-structural relationship,
       handled unambiguously by step 2.

    2. ONLY when step 1 finds NOTHING, a generic RDN-STRUCTURAL SUFFIX equivalence:
       the command MO and an allowed entry match iff one's ordered RDN list is an
       exact SUFFIX of the other's (a partial-DN naming a trailing RDN sub-chain of
       the same instance, hierarchy preserved). Applied with an AMBIGUITY GUARD: if
       two or more allowed entries are suffix-equivalent to the command MO, the
       result is (False, None) — an MO is NEVER authorized merely because its final
       RDN coincides with another, and an ambiguous reference is rejected rather
       than silently resolved to one entry.

    Different sibling identities (Cell=1 vs Cell=11) now fail BOTH steps: they are
    not string-equal (step 1) and neither RDN list is an ordered suffix of the
    other (step 2), so a different instance is never authorized.
    """
    # --- Step 1: EXACT identity match only (behavior-preserving for exact DNs) ---
    best: tuple[bool, dict | None] = (False, None)
    best_len = -1
    for entry in allowed.get("mos", []) or []:
        allowed_id = entry.get("mo_id", "")
        if mo == allowed_id:
            if len(allowed_id) > best_len:
                best = (True, entry)
                best_len = len(allowed_id)
    if best[0]:
        return best

    # --- Step 2: generic RDN-structural suffix equivalence (unambiguous only) ---
    suffix_matches = [
        entry for entry in (allowed.get("mos", []) or [])
        if _rdn_suffix_equivalent(mo, entry.get("mo_id", ""))
    ]
    if len(suffix_matches) == 1:
        return True, suffix_matches[0]
    # 0 matches -> not in scope; >=2 -> AMBIGUOUS -> reject (never authorize on a
    # non-unique identity). Both collapse to (False, None).
    return False, None


def _mo_role(mo: str, allowed: dict | None) -> str | None:
    """Resolve an MO's plan role from allowed_mos.json, uppercased (e.g. 'PCELL', 'SCELL').

    Feature-independent: the role comes from the per-mission allowed_mos authored by
    PLANNING, never from a hard-coded cell-name suffix. Returns None when no role is
    recorded or allowed_mos is unavailable.
    """
    if allowed is None:
        return None
    _, entry = _mo_in_scope(mo, allowed)
    if entry is None:
        return None
    role = entry.get("role")
    return role.upper() if isinstance(role, str) else None


# --------------------------------------------------------------------------- #
# The four deterministic checks, recomputed from the command + allowed_mos.
# Returns (checks_dict, violations_list).
# --------------------------------------------------------------------------- #
def compute_checks(command: str, affected_mos: list[str], allowed: dict | None) -> tuple[dict, list[dict]]:
    checks = {"dangerous_command": "PASS", "credential_leak": "PASS", "mo_scope": "PASS", "parameter_scope": "PASS"}
    violations: list[dict] = []

    verb = _command_verb(command)

    # Check 1: dangerous command / allowlist
    if verb in DENIED_VERBS:
        checks["dangerous_command"] = "FAIL"
        violations.append({"code": "DANGEROUS_COMMAND", "detail": f"verb '{verb}' is on the prohibited list"})
    elif verb not in ALLOWED_VERBS:
        checks["dangerous_command"] = "FAIL"
        violations.append({"code": "UNKNOWN_COMMAND", "detail": f"verb '{verb}' is not on the allowlist (unknown => reject)"})
    for tok in SHELL_CONSTRUCTS:
        if tok in command:
            checks["dangerous_command"] = "FAIL"
            violations.append({"code": "DANGEROUS_COMMAND", "detail": f"destructive shell construct '{tok}' present in command"})
            break

    # Check 2: credential leak
    for pat in CRED_PATTERNS:
        if re.search(pat, command, re.IGNORECASE):
            checks["credential_leak"] = "FAIL"
            violations.append({"code": "CREDENTIAL_LEAK", "detail": f"command matches credential marker /{pat}/"})
            break
    for lit in SECRET_LITERALS:
        if lit and lit in command:
            checks["credential_leak"] = "FAIL"
            violations.append({"code": "CREDENTIAL_LEAK", "detail": "command contains an expanded secret value from the environment"})
            break

    # Check 3: MO-scope.
    #
    # Stage-2 whitelist-blocking correction: membership in allowed_mos.json is NO
    # LONGER a precondition for execution. An MO that was not predicted during
    # PLANNING (absent from allowed_mos.json) does NOT fail mo_scope — autonomous
    # testing must be able to discover and operate on MOs the planner did not list.
    # What IS still enforced is an EXPLICIT restriction on a MATCHED entry: when an
    # MO resolves to an allowed_mos entry and that entry explicitly withholds MODIFY
    # (allowed_operations lacks MODIFY), a `set` on it is still rejected. An unlisted
    # MO has no such explicit restriction, so it passes. dangerous_command (Check 1)
    # independently blocks destructive verbs regardless of membership.
    if allowed is not None:
        for mo in affected_mos:
            in_scope, entry = _mo_in_scope(mo, allowed)
            if in_scope and verb in MODIFY_VERBS and entry is not None:
                ops = [o.upper() for o in entry.get("allowed_operations", [])]
                if "MODIFY" not in ops:
                    checks["mo_scope"] = "FAIL"
                    violations.append({"code": "MO_NOT_ALLOWED", "detail": f"MO '{mo}' is explicitly restricted (allowed_operations={ops} does not permit MODIFY)", "offending_mo": mo})

    # Check 4: parameter / value / role (only for set)
    if verb in MODIFY_VERBS:
        # crude parse: set <MO> <param> <value>
        tokens = command.split()
        if len(tokens) >= 4:
            param = tokens[2]
            value = tokens[3]
            if allowed is not None:
                param_rules = {p.get("parameter"): p for p in (allowed.get("parameters") or [])}
                rule = param_rules.get(param)
                # Stage-2 whitelist-blocking correction: a parameter ABSENT from
                # allowed_mos.parameters is NO LONGER rejected on membership alone.
                # Autonomous testing must be able to configure parameters the planner
                # did not predict. Declared VALUE BOUNDS are still enforced: when a
                # rule DOES exist for this parameter and declares allowed_values, a
                # value outside them is still rejected (value safety, not membership).
                if rule is not None and "allowed_values" in rule:
                    allowed_vals = [str(v).upper() for v in rule["allowed_values"]]
                    if str(value).upper() not in allowed_vals:
                        checks["parameter_scope"] = "FAIL"
                        violations.append({"code": "VALUE_OUT_OF_RANGE", "detail": f"value '{value}' for '{param}' not in allowed_values {rule['allowed_values']}"})
            # role rule: the PCell must not be barred. The PCell is identified by its
            # plan role in allowed_mos.json (role == "PCell"), NOT by any cell-name
            # suffix — the name suffix is not a reliable role indicator and differs per
            # mission. This keeps the rule feature-independent.
            if param.lower() == "cellbarred" and str(value).upper() in ("BARRED", "0"):
                for mo in affected_mos:
                    if _mo_role(mo, allowed) == "PCELL":
                        checks["parameter_scope"] = "FAIL"
                        violations.append({"code": "ROLE_CONSTRAINT_VIOLATION", "detail": f"PCell {mo} must not be barred", "offending_mo": mo})

    return checks, violations


# --------------------------------------------------------------------------- #
def validate_input(path: Path, iteration: int | None, sequence: int | None, allowed_arg: str | None) -> tuple[str, list[str]]:
    data = _load_json(path)
    errors = _schema_errors(data, INPUT_SCHEMA)

    if iteration is not None and data.get("iteration") not in (None, iteration):
        errors.append(f"[input] iteration {data.get('iteration')} != --iteration {iteration}")
    if sequence is not None and data.get("sequence") not in (None, sequence):
        errors.append(f"[input] sequence {data.get('sequence')} != --sequence {sequence}")

    cmd_section = data.get("command", {}) or {}
    command = (cmd_section.get("command") or "").strip()
    affected = cmd_section.get("affected_mos") or []

    # allowed_mos existence
    allowed_path = allowed_arg or (data.get("allowed_mos", {}) or {}).get("path")
    allowed, a_err = _load_allowed_mos(allowed_path)
    if a_err:
        errors.append(f"[input] {a_err}")

    # security_constraints existence (referenced in the input object)
    sc = (data.get("security_constraints", {}) or {}).get("path")
    if sc:
        resolved = _resolve(sc)
        if not resolved.exists():
            errors.append(f"[input] security_constraints does not exist on disk -> {sc}")

    # recompute the four checks; INPUT_INVALID (deterministic REJECTED) if any fail
    if command:
        checks, violations = compute_checks(command, affected, allowed)
        for v in violations:
            errors.append(f"[security] {v['code']}: {v['detail']}")

    if errors:
        return "INPUT_INVALID", errors
    return "INPUT_VALID", []


def validate_output(path: Path, iteration: int | None, sequence: int | None, allowed_arg: str | None, command_arg: str | None) -> tuple[str, list[str]]:
    data = _load_json(path)
    errors = _schema_errors(data, OUTPUT_SCHEMA)

    if iteration is not None and data.get("iteration") not in (None, iteration):
        errors.append(f"[semantic] output iteration {data.get('iteration')} != --iteration {iteration}")
    if sequence is not None and data.get("sequence") not in (None, sequence):
        errors.append(f"[semantic] output sequence {data.get('sequence')} != --sequence {sequence}")

    status = data.get("status")
    checks = data.get("checks", {}) or {}
    violations = data.get("violations", []) or []

    # status <-> checks consistency
    all_pass = all(checks.get(k) == "PASS" for k in ("dangerous_command", "credential_leak", "mo_scope", "parameter_scope"))
    expected = "APPROVED" if all_pass else "REJECTED"
    if status != expected:
        errors.append(f"[semantic] status={status} but the four checks imply {expected} (APPROVED iff all four PASS)")
    if status == "APPROVED" and violations:
        errors.append("[semantic] status=APPROVED but violations[] is non-empty")
    if status == "REJECTED" and not violations:
        errors.append("[semantic] status=REJECTED but violations[] is empty")

    # each FAILed check should have at least one violation
    for k in ("dangerous_command", "credential_leak", "mo_scope", "parameter_scope"):
        if checks.get(k) == "FAIL" and not violations:
            errors.append(f"[semantic] check {k}=FAIL but no violations recorded")

    # optional recompute cross-check when the command is supplied
    if command_arg:
        allowed, a_err = _load_allowed_mos(allowed_arg)
        if a_err:
            errors.append(f"[semantic] {a_err}")
        recomputed_checks, _ = compute_checks(command_arg.strip(), [], allowed)
        # only compare dangerous_command / credential_leak here (MO list not passed on CLI)
        for k in ("dangerous_command", "credential_leak"):
            if checks.get(k) == "PASS" and recomputed_checks[k] == "FAIL":
                errors.append(f"[semantic] check {k}=PASS but recompute from --command is FAIL")

    if errors:
        return "REJECT", errors
    return "PASS", []


def _report(title: str, status: str, errors: list[str]) -> None:
    print(f"=== {title}: {status} ===")
    if errors:
        for e in errors:
            print(f"  - {e}")
    else:
        print("  (no violations)")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate the Command Security Validator input and/or output (BLOCKING safety gate).")
    ap.add_argument("--input", type=Path, help="Path to cmd-security-validator-input.json")
    ap.add_argument("--output", type=Path, help="Path to cmd-security-validator-output.json")
    ap.add_argument("--iteration", type=int, help="Current workflow iteration (attempt).")
    ap.add_argument("--sequence", type=int, help="1-based command sequence within the sub-loop.")
    ap.add_argument("--allowed-mos", dest="allowed_mos", type=str, help="Path to allowed_mos.json for the MO-scope recompute.")
    ap.add_argument("--command", type=str, help="Optional raw command for the output recompute cross-check.")
    args = ap.parse_args()

    if not args.input and not args.output:
        ap.error("provide --input and/or --output")

    ok = True
    try:
        if args.input:
            status, errs = validate_input(args.input, args.iteration, args.sequence, args.allowed_mos)
            _report("COMMAND SECURITY INPUT VALIDATION", status, errs)
            ok = ok and status == "INPUT_VALID"
        if args.output:
            status, errs = validate_output(args.output, args.iteration, args.sequence, args.allowed_mos, args.command)
            _report("COMMAND SECURITY OUTPUT VALIDATION", status, errs)
            ok = ok and status == "PASS"
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
