#!/usr/bin/env python3
"""
Failure Classifier (Gap 2) — deterministic, orchestrator-owned.

Normalizes every gate/agent outcome into ONE first-class `failure_class` so the three-way
Validation-vs-Engineering separation (and its security/evidence/environment siblings) is a
queryable value, not something re-derived from prose each time.

failure_class enum (single source of truth):
  NONE                     - gate PASSED / agent succeeded; no failure.
  INPUT_VALIDATION_FAILED  - an INPUT gate returned INPUT_INVALID (inputs cannot be trusted).      [M]
  OUTPUT_VALIDATION_FAILED - an OUTPUT gate returned REJECT (malformed/unsupported artifact).      [M]
  ENGINEERING_TEST_FAILED  - VALID output + valid analysis, but the feature actually failed.       [N]
  ANALYSIS_UNRELIABLE      - Verifier gate: Analyzer output well-formed but its conclusion is NOT
                             sufficiently supported (verification_status=UNRELIABLE) -> route to RCA. [N]
  SECURITY_VIOLATION       - Command Security Validator REJECTED (hard stop; never M/N retryable).
  EVIDENCE_UNAVAILABLE     - log download / evidence acquisition failed -> INCONCLUSIVE (not a FAIL).
  ENVIRONMENT_FAILURE      - node/RDT/moshell unreachable etc. (recover, not a feature FAIL).

Decision inputs (deterministic, no LLM):
  --gate {INPUT,OUTPUT,SECURITY,DOWNLOAD,ANALYZER_VERDICT,VERIFIER_VERDICT}
  --gate-result {VALID,INVALID,PASS,REJECT,APPROVED,REJECTED,SUCCEEDED,FAILED}
  --verdict {PASS,FAIL,INCONCLUSIVE}             (for ANALYZER_VERDICT)
            {RELIABLE,UNRELIABLE,INCONCLUSIVE}   (for VERIFIER_VERDICT)

The mapping is a fixed table; this tool only looks it up, records it, and prints it.
Records to metrics.json -> step_failures[] (append-only, orchestrator-owned).

Quality attribution (B2): the record also carries an OPTIONAL originating_stage,
copied verbatim from a gate-validated RCA output's root_cause.originating_stage
(via --rca-output) or passed explicitly (--originating-stage). This makes the
feature.md-attributed failure rate queryable from metrics.json WITHOUT re-opening
each RCA. The classifier NEVER infers a stage; absent an RCA attribution it is null.
Exit 0 always (PASSIVE accounting).
"""
from __future__ import annotations
import argparse, json, sys, datetime
from pathlib import Path

ENUM = {"NONE","INPUT_VALIDATION_FAILED","OUTPUT_VALIDATION_FAILED","ENGINEERING_TEST_FAILED",
        "ANALYSIS_UNRELIABLE","SECURITY_VIOLATION","EVIDENCE_UNAVAILABLE","ENVIRONMENT_FAILURE"}

# Budget each class draws from (for traceability; the retry policy enforces counts).
BUDGET = {
    "NONE": None,
    "INPUT_VALIDATION_FAILED": "M",
    "OUTPUT_VALIDATION_FAILED": "M",
    "ENGINEERING_TEST_FAILED": "N",
    "ANALYSIS_UNRELIABLE": "N",         # Verifier found the Analyzer's conclusion not sufficiently
                                        # supported -> route to RCA (NOT an M regenerate of the verifier).
    "SECURITY_VIOLATION": "NONE",       # hard stop, never retried
    "EVIDENCE_UNAVAILABLE": "N",        # re-collect evidence on the next engineering iteration
    "ENVIRONMENT_FAILURE": "NONE",      # environment recovery, not a budgeted retry
}


def classify(gate: str, result: str, verdict: str | None) -> str:
    g, r = gate.upper(), (result or "").upper()
    v = (verdict or "").upper()

    if g == "INPUT":
        return "NONE" if r in ("VALID", "INPUT_VALID", "PASS") else "INPUT_VALIDATION_FAILED"
    if g == "OUTPUT":
        return "NONE" if r in ("PASS", "VALID") else "OUTPUT_VALIDATION_FAILED"
    if g == "SECURITY":
        return "NONE" if r in ("APPROVED", "PASS", "VALID") else "SECURITY_VIOLATION"
    if g == "DOWNLOAD":
        return "NONE" if r in ("SUCCEEDED", "PASS", "VALID") else "EVIDENCE_UNAVAILABLE"
    if g == "ANALYZER_VERDICT":
        # Only classified AFTER the analyzer OUTPUT gate said the artifact is well-formed.
        if v == "PASS":
            return "NONE"
        if v == "FAIL":
            return "ENGINEERING_TEST_FAILED"
        if v == "INCONCLUSIVE":
            return "EVIDENCE_UNAVAILABLE"
        return "OUTPUT_VALIDATION_FAILED"  # malformed/absent verdict
    if g == "VERIFIER_VERDICT":
        # Only classified AFTER the verifier OUTPUT gate said the verifier artifact is well-formed
        # (a malformed verifier artifact is OUTPUT_VALIDATION_FAILED via the OUTPUT gate, drawing M).
        # Here the artifact is valid and we classify the RELIABILITY verdict itself. UNRELIABLE /
        # INCONCLUSIVE are NOT malformed outputs and must NOT draw the M regenerate budget — they
        # route to RCA (N). The verifier never retry-loops on a legitimately untrustworthy analysis.
        #   --verdict carries the verification_status (RELIABLE | UNRELIABLE | INCONCLUSIVE).
        if v == "RELIABLE":
            return "NONE"
        if v == "UNRELIABLE":
            return "ANALYSIS_UNRELIABLE"
        if v == "INCONCLUSIVE":
            return "EVIDENCE_UNAVAILABLE"
        return "OUTPUT_VALIDATION_FAILED"  # malformed/absent verification_status
    if g == "ENVIRONMENT":
        return "NONE" if r in ("OK", "PASS", "VALID", "REACHABLE") else "ENVIRONMENT_FAILURE"
    return "OUTPUT_VALIDATION_FAILED"  # unknown gate -> pessimistic (treat as untrusted output)


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic failure classifier (Gap 2).")
    ap.add_argument("--metrics", type=Path, required=True)
    ap.add_argument("--agent", required=True)
    ap.add_argument("--iteration", type=int, required=True)
    ap.add_argument("--gate", required=True,
                    choices=["INPUT","OUTPUT","SECURITY","DOWNLOAD","ANALYZER_VERDICT","VERIFIER_VERDICT","ENVIRONMENT"])
    ap.add_argument("--gate-result", required=True)
    ap.add_argument("--verdict", default=None)
    ap.add_argument("--detail", default=None)
    ap.add_argument("--originating-stage", default=None,
                    choices=["FEATURE_MD","PLANNER","CODER","ENVIRONMENT","NODE","FEATURE_BUG","UNKNOWN"],
                    help="Quality-attribution stage to record (usually read from --rca-output instead).")
    ap.add_argument("--rca-output", type=Path, default=None,
                    help="Optional gate-validated RCA output JSON; its root_cause.originating_stage "
                         "is copied into the record (an explicit --originating-stage overrides it).")
    ap.add_argument("--no-record", action="store_true", help="Classify and print only; do not write metrics.")
    args = ap.parse_args()

    fc = classify(args.gate, args.gate_result, args.verdict)

    # Resolve the quality-attribution stage. Prefer the explicit flag; otherwise
    # read it from a provided RCA output (the single source of truth — it has
    # already passed the RCA OUTPUT gate's Rule 6 evidence discipline). We NEVER
    # infer a stage here; absent an RCA attribution it stays null.
    stage = args.originating_stage
    if stage is None and args.rca_output is not None:
        try:
            rca = json.load(args.rca_output.open(encoding="utf-8"))
            stage = (rca.get("root_cause") or {}).get("originating_stage")
        except (OSError, json.JSONDecodeError):
            stage = None

    rec = {
        "agent": args.agent, "iteration": args.iteration, "gate": args.gate,
        "gate_result": args.gate_result, "verdict": args.verdict,
        "failure_class": fc, "budget": BUDGET[fc],
        "originating_stage": stage, "detail": args.detail,
        "computed_at": datetime.datetime.now().astimezone().isoformat(),
    }

    if not args.no_record:
        try:
            metrics = json.load(args.metrics.open(encoding="utf-8"))
            metrics.setdefault("step_failures", []).append(rec)
            json.dump(metrics, args.metrics.open("w", encoding="utf-8"), indent=2)
        except (OSError, json.JSONDecodeError) as exc:
            print(json.dumps({"error": str(exc), "classification": rec})); return 0

    print(json.dumps({"failure_class": fc, "budget": BUDGET[fc],
                      "originating_stage": stage,
                      "advances_engineering_iteration": fc in ("ENGINEERING_TEST_FAILED", "ANALYSIS_UNRELIABLE", "EVIDENCE_UNAVAILABLE"),
                      "record": rec}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
