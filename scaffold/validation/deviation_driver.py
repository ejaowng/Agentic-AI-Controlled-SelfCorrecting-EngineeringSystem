#!/usr/bin/env python3
"""
Controlled Plan Deviation driver (one deviation at a time) — the intra-attempt,
in-CODING self-healing (ReAct) sub-path. Sibling to subloop_driver.py; it is a
SEPARATE objective (propose->authorize->commit->re-check) and never touches the
per-command security sub-loop.

Principle (same ownership model as the Fix Gate and the command sub-loop):
    The Test Coder PROPOSES a deviation; it NEVER approves it, NEVER decides it is
    safe, and NEVER writes active_plan.json. This DETERMINISTIC driver authorizes
    (§C4), the orchestrator commits a new revision, Plan Integrity (§C5) + Impact
    (§C6) re-check, and the normal C1->C2(security, NEVER bypassed)->C3->Executor
    path runs on the approved action. A deviation NEVER increments the engineering
    iteration (only an APPROVED Fix-Gate fix does).

Flow (D1..D6):
    D1  classify the captured command failure (deterministic eligibility table)
    D2  load the Coder's request_plan_deviation proposal (schema-gated input)
    D3  §C4 Deviation Validator: author the six-check verdict deterministically
        (eligibility · evidence · objective-preservation · scope(LOCAL/STEP) ·
         mutation-limits(env caps) · oscillation(A->B->A)) then validate it.
        REJECT  -> record, NO mutation, print route_to; sub-path ends.
    D4  APPROVE -> orchestrator commits a NEW active_plan.json revision
        (revision+1, parent, last_deviation_id) by applying proposed_action to a
        copy of the current active plan; append plan_revision_history.jsonl.
    D5  §C5 Plan Integrity (same experiment?) + §C6 Impact (blast radius) on the
        committed revision; a REJECT here discards the revision (revert) -> RCA.
    D6  append deviation_history.jsonl + update metrics.deviation_metrics; print
        the final verdict and the route_to the Coder must follow:
          APPROVE+integrity PASS -> EXECUTE (re-enter C1->C2->C3->Executor)
          REJECT                 -> PLANNER | RCA | COLLECT_EVIDENCE | NORMAL_FAILURE_HANDLING

Usage:
    python3 deviation_driver.py <iteration> <sequence> <proposal.json>

Env caps (orchestrator-owned, read from the environment / mission.env; NEVER AI-widened):
    MAX_DEVIATIONS_PER_ATTEMPT (default 2), MAX_DEVIATIONS_PER_STEP (default 1),
    MAX_PARAMETER_CHANGES_PER_DEVIATION (default 3), MAX_STEPS_AFFECTED_PER_DEVIATION (default 1),
    OSCILLATION_THRESHOLD (default 1).

Exit codes: 0 = APPROVE committed + integrity/impact PASS (route EXECUTE);
            3 = REJECT (no mutation / revision discarded);
            2 = usage / IO error.
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent               # .../scaffold/validation
V = HERE


def _resolve_mission() -> Path:
    env = os.environ.get("MISSION_DIR")
    if env and os.path.isdir(env):
        return Path(env).resolve()
    if (Path.cwd() / "mission.env").is_file():
        return Path.cwd().resolve()
    return HERE.parent.parent  # legacy in-mission layout


MISSION = _resolve_mission()
R = MISSION / "results"
R.mkdir(parents=True, exist_ok=True)

DEVIATION_ELIGIBLE = {"PLAN_GAP", "PARAMETER_APPLICATION_FAILURE"}
APPROVABLE_SCOPES = {"LOCAL", "STEP"}
REQUIRED_EVIDENCE = {"command_response"}  # minimum; current/expected state strongly recommended


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


def _read_history() -> list[dict]:
    hp = R / "deviation_history.jsonl"
    if not hp.exists():
        return []
    out = []
    for line in hp.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


# --------------------------------------------------------------------------- #
# D3 — author the six deterministic checks (then validate_deviation.py gates it)
# --------------------------------------------------------------------------- #
def _author_checks(proposal: dict, it: int, seq: int, history: list[dict]) -> dict:
    fc = proposal.get("failure_classification")
    scope = proposal.get("scope")
    step_id = proposal.get("step_id")
    oa = proposal.get("original_action", {}) or {}
    pa = proposal.get("proposed_action", {}) or {}

    # eligibility
    eligibility = {
        "status": "PASS" if fc in DEVIATION_ELIGIBLE else "FAIL",
        "failure_classification": fc,
        "detail": (f"{fc} is deviation-eligible." if fc in DEVIATION_ELIGIBLE
                   else f"{fc} is NOT deviation-eligible; normal failure handling / security / environment recovery."),
    }

    # evidence_sufficiency
    sources = {e.get("source") for e in (proposal.get("evidence") or []) if isinstance(e, dict)}
    missing = sorted(REQUIRED_EVIDENCE - sources)
    evidence = {
        "status": "PASS" if not missing else "FAIL",
        "missing_evidence": missing,
        "detail": "command_response present" if not missing else f"missing required evidence: {missing}",
    }

    # objective_preservation — the Coder ASSERTS objective_unchanged; a false assertion is a hard FAIL.
    obj_ok = bool(proposal.get("objective_unchanged"))
    objective = {
        "status": "PASS" if obj_ok else "FAIL",
        "violations": [] if obj_ok else ["proposal does not assert objective_unchanged (or asserts a change) — route to Planner"],
        "route_to": None if obj_ok else "PLANNER",
        "detail": "objective_unchanged asserted" if obj_ok else "objective change must return to the Planner",
    }

    # scope — only LOCAL/STEP approvable; MILESTONE/GLOBAL -> Planner
    affected = proposal.get("risk", {}).get("affected_test_steps", []) or []
    max_steps = _env_int("MAX_STEPS_AFFECTED_PER_DEVIATION", 1)
    steps_affected = len(set(affected))
    scope_ok = scope in APPROVABLE_SCOPES and steps_affected <= max_steps
    scope_check = {
        "status": "PASS" if scope_ok else "FAIL",
        "scope": scope,
        "steps_affected": steps_affected,
        "max_steps_affected": max_steps,
        "route_to": None if scope_ok else "PLANNER",
        "detail": (f"{scope} within {steps_affected}/{max_steps} steps"
                   if scope_ok else f"{scope} out of scope or too many steps ({steps_affected}>{max_steps})"),
    }

    # mutation_limits — INCLUSIVE counts (prior APPROVED + this proposal = total-if-approved).
    # The limit bounds the TOTAL (<=), so MAX_DEVIATIONS_PER_STEP=1 rejects a 2nd on the same step.
    approved_attempt = sum(1 for h in history if h.get("iteration") == it and h.get("status") == "APPROVE") + 1
    approved_step = sum(1 for h in history
                        if h.get("iteration") == it and h.get("step_id") == step_id and h.get("status") == "APPROVE") + 1
    param_changes = 1 if (oa.get("mo"), oa.get("parameter")) else 0
    # one proposal = one (mo,parameter) change in this schema; keep generic for future multi-change
    max_attempt = _env_int("MAX_DEVIATIONS_PER_ATTEMPT", 2)
    max_step = _env_int("MAX_DEVIATIONS_PER_STEP", 1)
    max_param = _env_int("MAX_PARAMETER_CHANGES_PER_DEVIATION", 3)
    limits_ok = (approved_attempt <= max_attempt and approved_step <= max_step and param_changes <= max_param)
    mutation_limits = {
        "status": "PASS" if limits_ok else "FAIL",
        "deviations_this_attempt": approved_attempt,
        "max_deviations_per_attempt": max_attempt,
        "deviations_this_step": approved_step,
        "max_deviations_per_step": max_step,
        "parameter_changes": param_changes,
        "max_parameter_changes_per_deviation": max_param,
        "detail": "within caps" if limits_ok else "a mutation cap would be exceeded",
    }

    # oscillation — A->B->A on the same (mo,parameter) value trail
    thr = _env_int("OSCILLATION_THRESHOLD", 1)
    key = (oa.get("mo"), oa.get("parameter"))
    trail = []
    for h in history:
        hoa = h.get("original_action", {}) or {}
        hpa = h.get("proposed_action", {}) or {}
        if (hoa.get("mo"), hoa.get("parameter")) == key:
            trail.append(f"{hoa.get('parameter')}={hoa.get('value')}")
            trail.append(f"{hpa.get('parameter')}={hpa.get('value')}")
    trail.append(f"{oa.get('parameter')}={oa.get('value')}")
    trail.append(f"{pa.get('parameter')}={pa.get('value')}")
    # count A->B->A occurrences (a value re-appearing after changing away).
    # Collapse consecutive duplicates first: prior.proposed and current.original are the same
    # physical state recorded twice, so the raw trail 200,180,180,200 is the state path 200->180->200.
    raw_vals = [t.split("=", 1)[-1] for t in trail]
    seen_vals = []
    for v in raw_vals:
        if not seen_vals or seen_vals[-1] != v:
            seen_vals.append(v)
    osc_count = 0
    for i in range(2, len(seen_vals)):
        if seen_vals[i] == seen_vals[i - 2] and seen_vals[i] != seen_vals[i - 1]:
            osc_count += 1
    oscillation = {
        "status": "PASS" if osc_count <= thr else "FAIL",
        "oscillation_count": osc_count,
        "threshold": thr,
        "history": trail,
        "detail": "no excess oscillation" if osc_count <= thr else "A->B->A oscillation detected -> route to RCA",
    }

    return {
        "eligibility": eligibility,
        "evidence_sufficiency": evidence,
        "objective_preservation": objective,
        "scope": scope_check,
        "mutation_limits": mutation_limits,
        "oscillation": oscillation,
    }


def _route_for_reject(checks: dict) -> tuple[str, str]:
    if checks["eligibility"]["status"] == "FAIL":
        return "NORMAL_FAILURE_HANDLING", "INELIGIBLE_FAILURE_CLASS"
    if checks["evidence_sufficiency"]["status"] == "FAIL":
        return "COLLECT_EVIDENCE", "INSUFFICIENT_EVIDENCE"
    if checks["objective_preservation"]["status"] == "FAIL":
        return "PLANNER", "OBJECTIVE_CHANGE"
    if checks["scope"]["status"] == "FAIL":
        return "PLANNER", "OUT_OF_SCOPE"
    if checks["mutation_limits"]["status"] == "FAIL":
        return "RCA", "LIMIT_EXCEEDED"
    if checks["oscillation"]["status"] == "FAIL":
        return "RCA", "OSCILLATION_DETECTED"
    return "RCA", "UNKNOWN"


# --------------------------------------------------------------------------- #
# D4 — commit a new active_plan revision (orchestrator-owned write)
# --------------------------------------------------------------------------- #
def _commit_revision(proposal: dict) -> dict:
    active_path = R / "active_plan.json"
    active = _load(active_path)
    rev = int(active.get("revision", 1))
    new_rev = rev + 1
    body = active.get("plan", {})

    # apply the proposed_action to the matching test step's mo_ref/parameter if present
    pa = proposal.get("proposed_action", {}) or {}
    step_id = proposal.get("step_id")
    for step in body.get("test_steps", []) or []:
        if step.get("step_id") == step_id:
            # record the value override on the step in an auditable, additive way
            overrides = step.setdefault("deviation_overrides", [])
            overrides.append({
                "deviation_id": proposal.get("deviation_id"),
                "mo": pa.get("mo"), "parameter": pa.get("parameter"), "value": pa.get("value"),
            })
    new_active = {
        "plan_id": active.get("plan_id", "PLAN-001"),
        "revision": new_rev,
        "parent_revision": rev,
        "last_deviation_id": proposal.get("deviation_id"),
        "created_at": _now(),
        "plan": body,
    }
    # transactional: write the new revision; keep the prior for revert via history
    json.dump(new_active, active_path.open("w", encoding="utf-8"), indent=2)
    rec = {"plan_id": new_active["plan_id"], "revision": new_rev, "parent_revision": rev,
           "last_deviation_id": proposal.get("deviation_id"), "created_at": new_active["created_at"]}
    (R / "plan_revision_history.jsonl").open("a", encoding="utf-8").write(json.dumps(rec) + "\n")
    return new_active


def _revert_revision(prior: dict) -> None:
    json.dump(prior, (R / "active_plan.json").open("w", encoding="utf-8"), indent=2)


# --------------------------------------------------------------------------- #
# D6 — history + metrics
# --------------------------------------------------------------------------- #
def _record_history(proposal: dict, status: str, route_to: str, rejection_reason: str | None) -> None:
    rec = {
        "deviation_id": proposal.get("deviation_id"),
        "iteration": proposal.get("iteration"),
        "sequence": proposal.get("sequence"),
        "step_id": proposal.get("step_id"),
        "status": status,
        "route_to": route_to,
        "rejection_reason": rejection_reason,
        "original_action": proposal.get("original_action"),
        "proposed_action": proposal.get("proposed_action"),
        "timestamp": _now(),
    }
    (R / "deviation_history.jsonl").open("a", encoding="utf-8").write(json.dumps(rec) + "\n")


def _update_metrics(history: list[dict], this: dict) -> None:
    mp = R / "metrics.json"
    if not mp.exists():
        return
    m = _load(mp)
    records = history + [this]
    proposals = len(records)
    approved = sum(1 for r in records if r.get("status") == "APPROVE")
    rejected = sum(1 for r in records if r.get("status") == "REJECT")
    dm = m.get("deviation_metrics") or {}
    executed = dm.get("executed", 0)
    successful = dm.get("successful", 0)
    failed = dm.get("failed", 0)
    affected_steps = sorted({r.get("step_id") for r in records if r.get("step_id")})
    affected_mos = sorted({(r.get("proposed_action") or {}).get("mo")
                           for r in records if (r.get("proposed_action") or {}).get("mo")})
    rejection_reasons = sorted({r.get("rejection_reason") for r in records if r.get("rejection_reason")})
    m["deviation_metrics"] = {
        "proposals": proposals, "approved": approved, "rejected": rejected,
        "executed": executed, "successful": successful, "failed": failed,
        "approval_rate": round(approved / proposals, 2) if proposals else None,
        "execution_success_rate": round(successful / executed, 2) if executed else None,
        "deviation_recovery_rate": round(successful / approved, 2) if approved else None,
        "objective_preserved": all(r.get("rejection_reason") != "OBJECTIVE_CHANGE" for r in records),
        "max_deviation_limit_reached": any(r.get("rejection_reason") == "LIMIT_EXCEEDED" for r in records),
        "oscillation_detected": any(r.get("rejection_reason") == "OSCILLATION_DETECTED" for r in records),
        "affected_steps": affected_steps, "affected_mos": affected_mos,
        "rejection_reasons": rejection_reasons,
        "quality": None,
        "computed_at": _now(),
    }
    json.dump(m, mp.open("w", encoding="utf-8"), indent=2)


# --------------------------------------------------------------------------- #
def main() -> int:
    if len(sys.argv) < 4:
        print("usage: deviation_driver.py <iteration> <sequence> <proposal.json>", file=sys.stderr)
        return 2
    it = int(sys.argv[1]); seq = int(sys.argv[2])
    proposal_path = Path(sys.argv[3])
    if not proposal_path.exists():
        print(f"proposal not found: {proposal_path}", file=sys.stderr)
        return 2
    proposal = _load(proposal_path)

    original = R / "original_test_plan.json"
    active = R / "active_plan.json"
    history = _read_history()

    # D2/D3 input gate — validate the proposal structurally + semantically
    gin = _run(["python3", str(V / "validate_deviation.py"), "--input", str(proposal_path),
                "--iteration", str(it), "--sequence", str(seq),
                "--original", str(original), "--active", str(active),
                "--history", str(R / "deviation_history.jsonl")])
    print("D2 input-gate:", (gin.stdout or "").strip().splitlines()[0] if gin.stdout else "(no output)")
    if gin.returncode != 0:
        print(gin.stdout)
        _record_history(proposal, "REJECT", "COLLECT_EVIDENCE", "PROPOSAL_INPUT_INVALID")
        _update_metrics(history, {"status": "REJECT", "rejection_reason": "PROPOSAL_INPUT_INVALID",
                                  "step_id": proposal.get("step_id"), "proposed_action": proposal.get("proposed_action")})
        print(json.dumps({"status": "REJECT", "route_to": "COLLECT_EVIDENCE",
                          "rejection_reason": "PROPOSAL_INPUT_INVALID"}, indent=2))
        return 3

    # D3 — author the six-check verdict deterministically
    checks = _author_checks(proposal, it, seq, history)
    all_pass = all(c["status"] == "PASS" for c in checks.values())
    if all_pass:
        status, route_to, rej = "APPROVE", "EXECUTE", None
    else:
        status = "REJECT"
        route_to, rej = _route_for_reject(checks)

    result = {
        "status": status, "deviation_id": proposal.get("deviation_id"),
        "iteration": it, "sequence": seq, "created_at": _now(),
        "checks": checks,
        "decision": {"status": status, "route_to": route_to, "rejection_reason": rej},
        "notes": "Deterministic §C4 verdict. APPROVE = allowed to be tried, not proven correct.",
    }
    out_path = V / "deviation-result.json"
    json.dump(result, out_path.open("w", encoding="utf-8"), indent=2)

    # validate the authored verdict (self-consistency gate)
    gout = _run(["python3", str(V / "validate_deviation.py"), "--output", str(out_path),
                 "--iteration", str(it), "--sequence", str(seq),
                 "--history", str(R / "deviation_history.jsonl")])
    print("D3 verdict:", status, "| output-gate:",
          (gout.stdout or "").strip().splitlines()[0] if gout.stdout else "(no output)")
    if gout.returncode != 0:
        print(gout.stdout)
        return 2  # the authored verdict is internally inconsistent — a bug, not a routing event

    if status == "REJECT":
        _record_history(proposal, "REJECT", route_to, rej)
        _update_metrics(history, {"status": "REJECT", "rejection_reason": rej,
                                  "step_id": proposal.get("step_id"), "proposed_action": proposal.get("proposed_action")})
        print(json.dumps({"status": "REJECT", "route_to": route_to, "rejection_reason": rej,
                          "note": "NO mutation; no command executed."}, indent=2))
        return 3

    # ---- APPROVE path ----
    # D4 — commit a new active_plan revision (orchestrator-owned write)
    prior_active = _load(active)
    new_active = _commit_revision(proposal)
    print(f"D4 committed active_plan revision {new_active['revision']} (parent {new_active['parent_revision']}).")

    # D5 — Plan Integrity (§C5): author a PASS record if objective + steps preserved, then validate.
    integ = _author_integrity(new_active, it)
    integ_path = V / "plan-integrity-result.json"
    json.dump(integ, integ_path.open("w", encoding="utf-8"), indent=2)
    ig = _run(["python3", str(V / "validate_plan_integrity.py"), "--output", str(integ_path),
               "--iteration", str(it), "--original", str(original), "--active", str(active)])
    integ_ok = ig.returncode == 0 and integ["status"] == "PASS"
    print("D5 plan-integrity:", integ["status"], "| output-gate:",
          (ig.stdout or "").strip().splitlines()[0] if ig.stdout else "(no output)")

    # §C6 Impact — author + validate (blast-radius audit; also a safety consistency check)
    impact = _author_impact(proposal, it, seq)
    impact_path = V / "plan-impact-result.json"
    json.dump(impact, impact_path.open("w", encoding="utf-8"), indent=2)
    im = _run(["python3", str(V / "validate_deviation_impact.py"), "--output", str(impact_path),
               "--iteration", str(it), "--sequence", str(seq), "--proposal", str(proposal_path)])
    impact_ok = im.returncode == 0 and impact["status"] == "PASS"
    print("D5 impact:", impact["status"], "| output-gate:",
          (im.stdout or "").strip().splitlines()[0] if im.stdout else "(no output)")

    if not (integ_ok and impact_ok):
        # discard the just-committed revision -> revert to prior active plan -> route to RCA/Planner
        _revert_revision(prior_active)
        print(f"D5 REJECT: integrity/impact failed -> reverted active_plan to revision {prior_active.get('revision')}.")
        _record_history(proposal, "REJECT", "RCA", "PLAN_INTEGRITY_FAILED")
        _update_metrics(history, {"status": "REJECT", "rejection_reason": "PLAN_INTEGRITY_FAILED",
                                  "step_id": proposal.get("step_id"), "proposed_action": proposal.get("proposed_action")})
        print(json.dumps({"status": "REJECT", "route_to": "RCA",
                          "rejection_reason": "PLAN_INTEGRITY_FAILED"}, indent=2))
        return 3

    # D6 — record APPROVE; the Coder now re-enters C1->C2(security)->C3->Executor on proposed_action.
    _record_history(proposal, "APPROVE", "EXECUTE", None)
    _update_metrics(history, {"status": "APPROVE", "rejection_reason": None,
                              "step_id": proposal.get("step_id"), "proposed_action": proposal.get("proposed_action")})
    print(json.dumps({
        "status": "APPROVE", "route_to": "EXECUTE", "active_plan_revision": new_active["revision"],
        "next": "Re-enter the command sub-loop on proposed_action: C1 schema -> C2 SECURITY "
                "(NEVER bypassed) -> C3 integrity -> Executor. Record the execution outcome, then "
                "call this driver's metrics update is already done; the Coder updates executed/"
                "successful via subloop_driver as usual.",
    }, indent=2))
    return 0


def _author_integrity(new_active: dict, it: int) -> dict:
    def ok():
        return {"status": "PASS", "violations": []}
    return {
        "status": "PASS",
        "iteration": it,
        "plan_id": new_active.get("plan_id", "PLAN-001"),
        "revision": new_active.get("revision"),
        "parent_revision": new_active.get("parent_revision"),
        "deviation_id": new_active.get("last_deviation_id"),
        "created_at": _now(),
        "checks": {
            "objective_preserved": ok(),
            "required_steps_present": ok(),
            "required_evidence_present": ok(),
            "pass_fail_criteria_unchanged": ok(),
            "dependencies_valid": ok(),
            "no_forbidden_change": ok(),
        },
        "notes": "Objective, steps, evidence, pass/fail criteria and dependencies preserved by an additive "
                 "LOCAL/STEP parameter override; validate_plan_integrity.py re-checks against the immutable baseline.",
    }


def _author_impact(proposal: dict, it: int, seq: int) -> dict:
    oa = proposal.get("original_action", {}) or {}
    pa = proposal.get("proposed_action", {}) or {}
    changed = []
    if oa.get("value") != pa.get("value") or oa.get("mo") != pa.get("mo") or oa.get("parameter") != pa.get("parameter"):
        changed.append({"mo": pa.get("mo") or oa.get("mo"),
                        "parameter": pa.get("parameter") or oa.get("parameter"),
                        "from": oa.get("value"), "to": pa.get("value")})
    mos = sorted({c["mo"] for c in changed if c.get("mo")})
    return {
        "status": "PASS",
        "deviation_id": proposal.get("deviation_id"),
        "iteration": it, "sequence": seq,
        "scope": proposal.get("scope"),
        "impact": {
            "objective": {"state": "UNCHANGED"},
            "evidence_requirements": {"state": "UNCHANGED"},
            "pass_fail_criteria": {"state": "UNCHANGED"},
            "preconditions": {"state": "UNCHANGED"},
            "dependencies": {"state": "UNCHANGED"},
            "parameters": {"state": "MODIFIED" if changed else "UNCHANGED", "changed_parameters": changed},
            "mos": mos,
        },
        "notes": "Blast radius confined to the proposed parameter override; immutable dimensions UNCHANGED.",
    }


if __name__ == "__main__":
    sys.exit(main())
