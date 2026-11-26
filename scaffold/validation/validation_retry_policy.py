#!/usr/bin/env python3
"""
Validation Retry Policy (M budget) — deterministic, orchestrator-owned.

Separates STRUCTURAL / OUTPUT-VALIDATION retries (bounded by M) from ENGINEERING test
iterations (bounded by N). Its single job: when an agent's INPUT or OUTPUT gate returns
INPUT_INVALID / REJECT (a *validation* failure, NOT a feature FAIL), record the retry against
the M budget and decide whether the orchestrator may regenerate the artifact (RETRY) or must
escalate (ESCALATE) — WITHOUT consuming an engineering iteration (N).

Hard invariants (mirrors the workflow's three failure types):
  - failure_class ∈ {INPUT_VALIDATION_FAILED, OUTPUT_VALIDATION_FAILED} only. An
    ENGINEERING_TEST_FAILED (valid output + feature FAIL) is NEVER handled here — it routes to RCA.
  - A validation retry NEVER increments the engineering attempt counter.
  - retries_used <= M. On the (M+1)-th failure -> ESCALATE per the agent's retry-exhausted rule.
  - Deterministic: no LLM. It only counts and thresholds; it never judges content.

Usage:
  # record one validation failure and get the decision
  python3 validation_retry_policy.py record \
      --metrics results/metrics.json --agent test-analyzer --iteration 2 \
      --gate OUTPUT --failure-class OUTPUT_VALIDATION_FAILED \
      --violation "status/verdict inconsistent" [--m 2]

  # query remaining budget
  python3 validation_retry_policy.py status \
      --metrics results/metrics.json --agent test-analyzer --iteration 2

Prints a JSON decision: {"decision": "RETRY"|"ESCALATE", "retries_used": k, "max": M, ...}
Exit 0 always (PASSIVE accounting; the orchestrator acts on the printed decision).
"""
from __future__ import annotations
import argparse, json, sys, datetime
from pathlib import Path

VALID_AGENTS = {"test-planner","test-coder","test-analyzer","test-verifier","semantic-evaluator",
                "test-report-generator","test-rca-analyzer","test-ticket-generator"}
VALID_CLASS = {"INPUT_VALIDATION_FAILED","OUTPUT_VALIDATION_FAILED"}


def _load(p: Path) -> dict:
    with p.open(encoding="utf-8") as fh:
        return json.load(fh)


def _effective_m(metrics: dict, cli_m) -> int:
    if cli_m is not None:
        return cli_m
    m = (metrics.get("workflow") or {}).get("max_validation_retries")
    # pessimistic-but-safe default: if M was never configured, fall back to 2
    return m if isinstance(m, int) else 2


def _find(metrics: dict, agent: str, iteration: int, gate: str):
    for rec in metrics.get("validation_retries", []) or []:
        if rec.get("agent") == agent and rec.get("iteration") == iteration and rec.get("gate") == gate:
            return rec
    return None


def cmd_status(args) -> int:
    metrics = _load(args.metrics)
    M = _effective_m(metrics, args.m)
    rec = _find(metrics, args.agent, args.iteration, args.gate)
    used = rec.get("retries_used", 0) if rec else 0
    print(json.dumps({"agent": args.agent, "iteration": args.iteration, "gate": args.gate,
                      "retries_used": used, "max": M, "remaining": max(0, M - used)}, indent=2))
    return 0


def cmd_record(args) -> int:
    if args.agent not in VALID_AGENTS:
        print(json.dumps({"error": f"unknown agent {args.agent}"})); return 0
    if args.failure_class not in VALID_CLASS:
        print(json.dumps({"error": f"failure_class must be one of {sorted(VALID_CLASS)} "
                                   "(ENGINEERING_TEST_FAILED is NOT a validation retry)"})); return 0

    metrics = _load(args.metrics)
    M = _effective_m(metrics, args.m)
    metrics.setdefault("validation_retries", [])
    rec = _find(metrics, args.agent, args.iteration, args.gate)
    now = datetime.datetime.now().astimezone().isoformat()

    if rec is None:
        rec = {"agent": args.agent, "iteration": args.iteration, "gate": args.gate,
               "failure_class": args.failure_class, "retries_used": 0,
               "max_validation_retries": M, "outcome": "RESOLVED", "violations": [],
               "computed_at": now}
        metrics["validation_retries"].append(rec)

    # this failure consumes one retry attempt
    rec["retries_used"] = int(rec.get("retries_used", 0)) + 1
    rec["max_validation_retries"] = M
    rec["failure_class"] = args.failure_class
    if args.violation:
        rec.setdefault("violations", []).append(args.violation)
    rec["computed_at"] = now

    # decision: may we regenerate again (RETRY) or is M exhausted (ESCALATE)?
    if rec["retries_used"] <= M:
        decision = "RETRY"
        rec["outcome"] = "RESOLVED"   # provisional; set to RESOLVED on the eventual pass, ESCALATED if exhausted
    else:
        decision = "ESCALATE"
        rec["outcome"] = "ESCALATED"

    with args.metrics.open("w", encoding="utf-8") as fh:
        json.dump(metrics, fh, indent=2)

    print(json.dumps({
        "decision": decision,
        "agent": args.agent, "iteration": args.iteration, "gate": args.gate,
        "failure_class": args.failure_class,
        "retries_used": rec["retries_used"], "max": M,
        "consumes_engineering_iteration": False,
        "note": ("Regenerate the artifact and re-run the gate; this does NOT consume an engineering "
                 "iteration (N)." if decision == "RETRY" else
                 "M exhausted: apply the agent's retry-exhausted rule (STOP or downgrade). Still NOT "
                 "an engineering FAIL — it is an OUTPUT_VALIDATION_FAILED.")
    }, indent=2))
    return 0


def cmd_resolve(args) -> int:
    """Mark a validation-retry record RESOLVED after a subsequent regeneration passed the gate."""
    metrics = _load(args.metrics)
    rec = _find(metrics, args.agent, args.iteration, args.gate)
    if rec is not None:
        rec["outcome"] = "RESOLVED"
        rec["computed_at"] = datetime.datetime.now().astimezone().isoformat()
        with args.metrics.open("w", encoding="utf-8") as fh:
            json.dump(metrics, fh, indent=2)
    print(json.dumps({"agent": args.agent, "iteration": args.iteration, "gate": args.gate,
                      "outcome": "RESOLVED" if rec else "NO_RECORD"}, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic M-budget validation-retry policy (orchestrator-owned).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--metrics", type=Path, required=True)
    common.add_argument("--agent", required=True)
    common.add_argument("--iteration", type=int, required=True)
    common.add_argument("--gate", choices=["INPUT", "OUTPUT"], default="OUTPUT")
    common.add_argument("--m", type=int, default=None, help="Override M (else read workflow.max_validation_retries).")

    r = sub.add_parser("record", parents=[common]); r.add_argument("--failure-class", required=True); r.add_argument("--violation", default=None)
    sub.add_parser("status", parents=[common])
    sub.add_parser("resolve", parents=[common])

    args = ap.parse_args()
    try:
        if args.cmd == "record":  return cmd_record(args)
        if args.cmd == "status":  return cmd_status(args)
        if args.cmd == "resolve": return cmd_resolve(args)
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)})); return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
