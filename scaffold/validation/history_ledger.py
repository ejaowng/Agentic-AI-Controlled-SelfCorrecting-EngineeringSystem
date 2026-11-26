#!/usr/bin/env python3
"""
history_ledger.py — shared, engine-owned, append-only integrity ledger for the
CODING command-history audit trail (Stage-2 Work Package A).

FEATURE-INDEPENDENT. This module knows nothing about PMM / CA / SCell / RRC /
F1AP or any feature MO/parameter/evidence. It operates ONLY on generic command
history records (sequence, security verdict, executed flag) and on the exact
bytes of each appended history line.

WHY THIS EXISTS
---------------
`results/command_history_attempt_<it>.jsonl` is the append-only audit trail of
the per-command sub-loop. It lives under `results/`, which the Coder writes. A
Stage-1 finding showed the history (and command_loop metrics and allowed_mos.json)
could be deleted / rewritten out-of-band during an ACTIVE CODING attempt, erasing
recorded SECURITY_REJECTED rows — with no runtime gate detecting it.

The invariant "history is append-only within an attempt" cannot be enforced by a
checksum the Coder can rewrite together with the history. So the ledger is kept in
`state/` (the ENGINE's directory, outside `results/`): every legitimate history
append is mirrored here IN LOCKSTEP by the two recorders (subloop_driver.py and
record_rdt_step.py). The FSM, at the existing CODING-exit boundary, recomputes the
hash of each on-disk history line and requires it to MATCH the ledger 1:1, in order.
Any deletion, truncation, replacement, or in-place modification of a previously
recorded row desynchronizes history from the ledger and is detected.

The ledger is itself append-only and is NEVER rewritten. It is independent of
the history file it protects: an actor that rewrites history in `results/` does
not (and should not) touch `state/`, so the tamper is exposed.

PUBLIC API
----------
  append(mission_dir, iteration, history_path, record_dict) -> str
      Append `record_dict` as one JSON line to the history file AND mirror its
      hash into the ledger. Returns the exact line text written (without newline).
      This is the ONLY sanctioned way to grow the history; both recorders call it.

  verify(mission_dir, iteration, history_path) -> (ok: bool, detail: str)
      Deterministically compare the on-disk history against the ledger. Returns
      (True, "...") when they match 1:1 in order; (False, reason) on any mismatch
      (truncation / deletion / rewrite / extra un-ledgered line / missing ledger
      when history is non-empty). Pure read-only; safe to call from the engine.

  ledger_path(mission_dir, iteration) -> str

All functions are defensive: a missing ledger with an EMPTY/absent history is a
benign, consistent state (returns ok). A missing ledger with a NON-empty history
is a tamper signal (the engine-owned baseline was removed or never written).
"""
from __future__ import annotations

import hashlib
import json
import os


def _state_dir(mission_dir: str) -> str:
    return os.path.join(mission_dir, "state")


def ledger_path(mission_dir: str, iteration) -> str:
    return os.path.join(_state_dir(mission_dir), f"command_ledger_attempt_{iteration}.jsonl")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_line(record: dict) -> str:
    """Serialize a history record to the exact one-line text that is appended.

    Uses compact, key-sorted JSON so the SAME record always yields the SAME bytes
    (and therefore the SAME hash) regardless of dict insertion order. Both the
    history file and the ledger hash are derived from THIS canonical text, so a
    faithful append and its ledger entry are always consistent.
    """
    return json.dumps(record, sort_keys=True, separators=(",", ":"))


def append(mission_dir: str, iteration, history_path: str, record: dict) -> str:
    """Append `record` to the history file and mirror its hash into the ledger.

    Order of operations: write the history line first, then the ledger entry.
    Both are append-only (`"a"`). The ledger entry stores the sequence, the
    security verdict, the executed flag, and the line hash — enough for the engine
    to detect removal/rewrite of any row without interpreting feature behavior.
    """
    line = _canonical_line(record)
    with open(history_path, "a") as fh:
        fh.write(line + "\n")

    os.makedirs(_state_dir(mission_dir), exist_ok=True)
    lp = ledger_path(mission_dir, iteration)
    sec = (record.get("security") or {}).get("status")
    executed = (record.get("execution") or {}).get("executed")
    entry = {
        "seq": record.get("sequence"),
        "line_sha256": _sha256(line),
        "security": sec,
        "executed": executed,
    }
    with open(lp, "a") as fh:
        fh.write(json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n")
    return line


def _read_history_hashes(history_path: str):
    """Return [sha256(line)] for every non-empty line of the history, in order.

    Hashes the canonical re-serialization of each parsed record (not the raw
    bytes) so cosmetic whitespace/key-order differences in a faithfully-rewritten
    line do not cause a false positive — while any CONTENT change (a removed row,
    an altered verdict, a truncation) still changes the hash set/order. A line
    that is not valid JSON is hashed by its raw text so it can never be silently
    ignored.
    """
    hashes = []
    if not os.path.exists(history_path):
        return hashes
    with open(history_path, errors="replace") as fh:
        for raw in fh:
            s = raw.strip()
            if not s:
                continue
            try:
                rec = json.loads(s)
                hashes.append(_sha256(_canonical_line(rec)))
            except (ValueError, TypeError):
                hashes.append(_sha256(s))
    return hashes


def _read_ledger_hashes(mission_dir: str, iteration):
    lp = ledger_path(mission_dir, iteration)
    hashes = []
    present = os.path.exists(lp)
    if not present:
        return hashes, False
    with open(lp, errors="replace") as fh:
        for raw in fh:
            s = raw.strip()
            if not s:
                continue
            try:
                hashes.append(json.loads(s).get("line_sha256"))
            except (ValueError, TypeError):
                hashes.append(None)
    return hashes, True


def verify(mission_dir: str, iteration, history_path: str):
    """Compare on-disk history against the engine-owned ledger (read-only).

    Returns (ok, detail). ok=True ONLY when the ordered list of history-line
    hashes EQUALS the ordered list of ledger hashes (1:1, same count, same order).
    """
    hist = _read_history_hashes(history_path)
    led, led_present = _read_ledger_hashes(mission_dir, iteration)

    if not hist and not led:
        return True, "history and ledger both empty/absent (consistent)"

    if hist and not led_present:
        return False, (
            "history has {} record(s) but the engine-owned ledger "
            "state/command_ledger_attempt_{}.jsonl is absent — the independent "
            "audit baseline was never written or was removed (tamper signal)."
            .format(len(hist), iteration))

    if len(hist) != len(led):
        return False, (
            "history/ledger length mismatch: history has {} record(s), ledger has "
            "{} (deletion, truncation, or an un-ledgered insertion in "
            "command_history_attempt_{}.jsonl)."
            .format(len(hist), len(led), iteration))

    for i, (h, l) in enumerate(zip(hist, led)):
        if h != l:
            return False, (
                "history/ledger hash mismatch at position {} — history record {} "
                "was modified or replaced relative to the independently recorded "
                "ledger entry (in-place rewrite detected)."
                .format(i, i))

    return True, "history matches the engine-owned ledger ({} record(s))".format(len(hist))
