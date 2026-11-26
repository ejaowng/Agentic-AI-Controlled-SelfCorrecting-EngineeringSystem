#!/usr/bin/env python3
"""
Record ONE RDT / UE / log-collection step into the command sub-loop history
(and metrics), as a first-class NON-MOSHELL channel.

Why (Option 1 — recorder, not a new gate)
------------------------------------------
RDT/UE/log-collection skill steps (start_log.py, stop_log.py, download_log.py,
run_on_rdt.py) are NOT moshell MO commands and touch NO MOs, so they do not belong
in the moshell Command Security Validator — routing them through subloop_driver.py
gets them REJECTED as unknown verbs, which previously forced a hand-built, post-hoc
history rebuild each iteration. This recorder formalises that bookkeeping into a
single, labeled call. It deliberately does NOT modify validate_command_security.py
and introduces NO new authorization path: the moshell security surface is unchanged.
These steps are RECORDED (channel="rdt_log", security.status="NOT_APPLICABLE"),
not security-gated — honest about what the workflow actually does with them.

The history record and metrics entry are structurally identical to what
subloop_driver.py writes for moshell commands, so downstream readers
(analyzer input generator, metrics validator, reports) see a uniform trail.

Usage
-----
  python3 record_rdt_step.py <iteration> <sequence> <milestone> <intent> \
      --command "run_on_rdt.py $RDT_HOST $RDT_USER $RDT_PASSWORD results/scriptB_traffic.ps1" \
      --observation "iperf3 flowing ~21 Mbit/s" \
      --exec-out /tmp/step.out --exit 0

Resolves the mission like run.sh/fsm.py/subloop_driver.py: $MISSION_DIR, else CWD if
it looks like a mission, else the scaffold (legacy in-mission layout).
Exit codes: 0 = recorded, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

# Shared, engine-owned append-only ledger (Stage-2 WP-A). The rdt_log channel's
# history appends are mirrored into state/command_ledger_attempt_<it>.jsonl in
# lockstep with the moshell channel, so BOTH channels are covered by the FSM's
# CODING-exit integrity check. Feature-independent.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import history_ledger as _LEDGER

# Vetted RDT/UE/log-collection skill scripts this recorder is intended for. Used
# only for a soft advisory warning (this is a recorder, not an authorization gate);
# it never blocks.
KNOWN_SKILL_SCRIPTS = {"start_log.py", "stop_log.py", "download_log.py", "run_on_rdt.py",
                       "pm_sample_collect.py"}
VALID_INTENTS = {"setup", "teardown", "observe", "collect_evidence", "verify_state", "modify_state"}


def _resolve_mission() -> str:
    env = os.environ.get("MISSION_DIR")
    if env and os.path.isdir(env):
        return os.path.abspath(env)
    if os.path.isfile(os.path.join(os.getcwd(), "mission.env")):
        return os.path.abspath(os.getcwd())
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _leading_script(command: str) -> str | None:
    for tok in command.strip().split():
        base = tok.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if base in KNOWN_SKILL_SCRIPTS:
            return base
    return None


def _record(results_dir: str, it: int, seq: int, milestone: str, command: str,
            intent: str, observation: str, reason: str,
            executed: bool, exit_code: int | None, exec_out: str | None) -> None:
    stdout_txt = ""
    if exec_out and os.path.exists(exec_out):
        stdout_txt = open(exec_out, errors="replace").read()
    ts = datetime.datetime.now().astimezone().isoformat()
    rec = {
        "sequence": seq,
        "timestamp": ts,
        "milestone": milestone,
        "channel": "rdt_log",
        "coder": {
            "command": command,
            "execution_intent": intent,
            "target_milestone": milestone,
            "expected_observation": observation,
            "affected_mos": [],
            "reason": reason,
        },
        # NOT a moshell MO command -> the moshell Command Security Validator does not
        # apply. Recorded as NOT_APPLICABLE rather than APPROVED/REJECTED so the audit
        # trail is honest: this step was recorded on the rdt_log channel, not gated.
        "security": {"status": "NOT_APPLICABLE", "channel": "rdt_log", "checks": None, "violations": []},
        "integrity": {"status": "OBSERVED", "alignment": None, "quality_score": None,
                      "checks": None, "milestone_recommendation": None},
        "execution": {"executed": executed, "exit_code": exit_code,
                      "stdout_excerpt": stdout_txt[-1800:], "plan_revision": 1},
    }
    # Append-only audit trail via the shared engine-owned ledger: write the
    # history line AND mirror its hash into state/command_ledger_attempt_<it>.jsonl
    # in lockstep. Never rewrite the file; de-duplication happens only in metrics.
    _mission = os.path.dirname(os.path.abspath(results_dir))
    _LEDGER.append(_mission, it, os.path.join(results_dir, f"command_history_attempt_{it}.jsonl"), rec)


def _metrics(results_dir: str, it: int, seq: int, intent: str,
             executed: bool, exit_code: int | None) -> None:
    """Mirror subloop_driver._metrics exactly so the two channels aggregate uniformly."""
    p = os.path.join(results_dir, "metrics.json")
    m = json.load(open(p))
    # Idempotent attempt initialization (mirrors subloop_driver._metrics): create the
    # command_loop.attempts entry for the CURRENT attempt if it is missing, instead of
    # raising StopIteration. Existing attempts/commands/values are preserved; at most
    # ONE entry is appended per iteration (never duplicated). Feature-independent.
    m.setdefault("command_loop", {}).setdefault("attempts", [])
    att = next((a for a in m["command_loop"]["attempts"] if a["attempt"] == it), None)
    if att is None:
        att = {"attempt": it, "commands": [], "total_commands": 0,
               "successful_commands": 0, "attempt_success_rate": None}
        m["command_loop"]["attempts"].append(att)
    success = executed and exit_code == 0
    entry = {
        "command_index": seq, "command_intent": intent, "exit_code": exit_code,
        "success": success, "timestamp": datetime.datetime.now().astimezone().isoformat(),
    }
    # Upsert by command_index so a re-record of the same step is counted once.
    existing = next((c for c in att["commands"] if c.get("command_index") == seq), None)
    if existing is None:
        att["commands"].append(entry)
    elif success or existing.get("success") is not True:
        existing.update(entry)
    att["commands"].sort(key=lambda c: c.get("command_index", 0))
    att["total_commands"] = len(att["commands"])
    att["successful_commands"] = sum(1 for c in att["commands"] if c["success"])
    att["attempt_success_rate"] = att["successful_commands"] / att["total_commands"] if att["total_commands"] else None
    tot = sum(a["total_commands"] for a in m["command_loop"]["attempts"])
    suc = sum(a["successful_commands"] for a in m["command_loop"]["attempts"])
    m["command_loop"]["total_commands"] = tot
    m["command_loop"]["successful_commands"] = suc
    m["command_loop"]["execution_success_rate"] = suc / tot if tot else None
    json.dump(m, open(p, "w"), indent=2)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Record one RDT/UE/log-collection step into the sub-loop history + metrics "
                    "(non-moshell 'rdt_log' channel; recorded, not security-gated).")
    ap.add_argument("iteration", type=int)
    ap.add_argument("sequence", type=int)
    ap.add_argument("milestone")
    ap.add_argument("intent", help="One of: " + ", ".join(sorted(VALID_INTENTS)))
    ap.add_argument("--command", required=True, help="The exact skill-step command (one step).")
    ap.add_argument("--observation", default="", help="Expected/observed result (short).")
    ap.add_argument("--reason", default="RDT/UE/log-collection step", help="Short rationale.")
    ap.add_argument("--exec-out", default=None, help="File whose contents are the step's stdout.")
    ap.add_argument("--exit", type=int, default=0, dest="exit_code", help="Step exit code (0 = success).")
    ap.add_argument("--strict", action="store_true",
                    help="Restrict recording to recognized skill scripts "
                         f"({sorted(KNOWN_SKILL_SCRIPTS)}): an unrecognized leading script is "
                         "REFUSED (exit 3, nothing recorded) instead of soft-advised. Use this "
                         "in automated runs so an arbitrary command cannot be recorded on the "
                         "rdt_log channel. The default stays soft-advisory for manual use.")
    args = ap.parse_args()

    if args.intent not in VALID_INTENTS:
        print(f"usage error: intent '{args.intent}' not in {sorted(VALID_INTENTS)}", file=sys.stderr)
        return 2

    mission = _resolve_mission()
    results_dir = os.path.join(mission, "results")
    os.makedirs(results_dir, exist_ok=True)

    # Authorization of the SKILL itself (which scripts may use this channel) is distinct
    # from CODING-state enforcement (owned by skills/_collection_guard.py on the skill
    # scripts). In --strict mode an unrecognized leading script is refused so the rdt_log
    # channel cannot be used to record an arbitrary command; nothing is written.
    script = _leading_script(args.command)
    if script is None:
        if args.strict:
            print(f"REFUSED: '{args.command.strip().split()[0] if args.command.strip() else args.command}' "
                  f"is not a recognized skill script {sorted(KNOWN_SKILL_SCRIPTS)}; "
                  f"--strict forbids recording it on the rdt_log channel. Not recorded.",
                  file=sys.stderr)
            return 3
        print(f"[advisory] command does not start with a known skill script "
              f"({sorted(KNOWN_SKILL_SCRIPTS)}); recording anyway on the rdt_log channel.",
              file=sys.stderr)

    executed = args.exec_out is not None or args.exit_code == 0
    try:
        _record(results_dir, args.iteration, args.sequence, args.milestone, args.command,
                args.intent, args.observation, args.reason, executed, args.exit_code, args.exec_out)
        _metrics(results_dir, args.iteration, args.sequence, args.intent, executed, args.exit_code)
    except (OSError, KeyError, StopIteration, json.JSONDecodeError) as exc:
        print(f"record error: {exc} (is results/metrics.json seeded with this attempt?)", file=sys.stderr)
        return 2

    print(f"recorded rdt_log step seq={args.sequence} intent={args.intent} "
          f"exit={args.exit_code} ({script or 'unrecognized-script'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
