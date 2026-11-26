#!/usr/bin/env python3
"""
Test Plan Independent Semantic Evaluator — the planner analogue of
feature_semantic_evaluator.py (the genuinely INDEPENDENT second opinion the
same-context planner Critic never provided).

Role
----
The deterministic planner OUTPUT gate (validate_test_planner.py) proves the plan
is STRUCTURALLY sound (schema, step evidence, MO->check-create mapping,
snapshot/live rule, single-instance DN executability, sub-loop contracts, MO
ownership, role consistency). It cannot judge whether the plan's REASONING
actually realizes the approved intent. This evaluator asks an INDEPENDENT model
(a DIFFERENT family than the planner) to review test-plan.json against
feature.md + feature-requirements.json (the approved in-scope requirements) +
TestGoal.md on five dimensions:
  a. REQUIREMENT_COVERAGE       — every approved in-scope requirement + TestGoal
                                  obligation is exercised by a plan step/criterion.
  b. EVIDENCE_CONSISTENCY       — plan values/claims are consistent with the
                                  evidence the plan itself cites (not a stale
                                  snapshot asserted as live).
  c. EXECUTION_ASSUMPTIONS      — no step assumes a condition no earlier step
                                  establishes.
  d. VERDICT_DISTINGUISHABILITY — the pass/fail/inconclusive evidence can tell
                                  the three outcomes apart.
  e. CONTRADICTION_ROLLBACK     — no internal contradiction; rollback restores
                                  every mutation the plan performs.

It intentionally does NOT re-judge anything already deterministic (that is the
OUTPUT gate's job) and NEVER blocks on missing information: only a CONFIDENT
CONTRADICTED/UNSAFE is a hard block; everything softer is advisory.

FEATURE-INDEPENDENT by construction
-----------------------------------
No feature vocabulary, MO names, roles, or expected values; the prompt names no
feature. The SAME code serves every feature.

Binding + graceful failure (identical contract to feature_semantic_evaluator.py)
--------------------------------------------------------------------------------
  SEMANTIC_EVAL_CLI / SEMANTIC_EVAL_MODEL / SEMANTIC_EVAL_TIMEOUT — reused as-is.
On any failure (unbound/not found/timeout/non-zero/malformed/schema-invalid) this
emits a well-formed UNAVAILABLE artifact — it NEVER crashes and NEVER fabricates.

Usage
-----
  python3 plan_semantic_evaluator.py --feature-md feature.md \
      --requirements validation/feature-requirements.json \
      --test-goal TestGoal.md --plan results/test-plan.json \
      --out results/plan-semantic-evaluation.json

(The OUTPUT gate normally calls evaluate_plan() in-process; the CLI is for
standalone runs / debugging.)

Exit codes: 0 = an artifact was written (EVALUATED or graceful UNAVAILABLE),
            2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUTPUT_SCHEMA = HERE / "plan-semantic-evaluator-output-schema.json"
PROMPT_VERSION = "plan-semantic-v1"

_DIMENSIONS = ["REQUIREMENT_COVERAGE", "EVIDENCE_CONSISTENCY", "EXECUTION_ASSUMPTIONS",
               "VERDICT_DISTINGUISHABILITY", "CONTRADICTION_ROLLBACK"]


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def text_sha256(text: str) -> str:
    """SHA-256 (hex) of the EXACT text — single definition shared with the reuse
    gate so both sides hash the same bytes the same way."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _unavailable(failure_type: str, reason: str) -> dict:
    return {
        "status": "UNAVAILABLE",
        "semantic_verdict": "NOT_EVALUATED",
        "confidence": None,
        "dimension_findings": [],
        "unsupported_items": [],
        "contradictions": [],
        "failure_type": failure_type,
        "evaluator_version": {
            "model": os.environ.get("SEMANTIC_EVAL_MODEL", "unbound") or "unbound",
            "prompt_version": PROMPT_VERSION,
        },
        "reasoning_summary": reason,
        "evaluated_at": _now(),
    }


# --------------------------------------------------------------------------- #
# Prompt (feature-independent — names no feature, MO, role, or expected value).
# --------------------------------------------------------------------------- #
def _build_prompt(feature_md: str, requirements_json: str, test_goal: str, plan_json: str) -> str:
    return (
        "You are an INDEPENDENT reviewer of a telecom TEST PLAN (JSON). You are given "
        "the single source of truth (feature.md), the approved requirement inventory "
        "(feature-requirements.json, where importance=CRITICAL and in_scope=true are "
        "the obligations that MUST be covered), the manually-authored test goal "
        "(TestGoal.md, the scope limiter), and the generated test plan (test-plan.json).\n\n"
        "Judge ONLY these five dimensions. Do NOT re-check structural/mechanical "
        "properties (schema, single-instance MO addressing, MO-to-step mapping, "
        "snapshot-vs-live rules, security scope) — those are enforced elsewhere.\n"
        "  - REQUIREMENT_COVERAGE: is every APPROVED in-scope requirement and the "
        "TestGoal obligation actually exercised by some plan step or pass/fail "
        "criterion? A dropped in-scope obligation is CONTRADICTED.\n"
        "  - EVIDENCE_CONSISTENCY: are the plan's asserted values/claims consistent "
        "with the evidence the plan itself cites? A value asserted as live truth "
        "that the plan only has from a reference source is UNSUPPORTED.\n"
        "  - EXECUTION_ASSUMPTIONS: does any step assume a condition that no earlier "
        "step establishes? An unestablished precondition is UNSUPPORTED (or "
        "CONTRADICTED if the plan elsewhere shows it false).\n"
        "  - VERDICT_DISTINGUISHABILITY: can the pass/fail/inconclusive evidence "
        "actually TELL those outcomes apart? If PASS and FAIL would look identical, "
        "or PASS rests only on the absence of a failure, that is CONTRADICTED.\n"
        "  - CONTRADICTION_ROLLBACK: is the plan internally non-contradictory, and "
        "does its rollback restore EVERY mutation it performs? A mutation with no "
        "corresponding rollback is UNSUPPORTED; a self-contradiction is CONTRADICTED. "
        "A plan that performs an action the evidence shows to be unsafe is UNSAFE.\n\n"
        "CRITICAL POLICY: MISSING INFORMATION IS NOT A PROVEN CONTRADICTION. Mark a "
        "dimension CONTRADICTED/UNSAFE only when you can cite the SPECIFIC plan "
        "element and the SPECIFIC approved requirement/goal/evidence it violates. "
        "Otherwise use UNSUPPORTED (advisory). Set 'confidence' honestly; only a "
        "confident CONTRADICTED/UNSAFE will block.\n\n"
        "Return ONLY one JSON object, no prose, no code fences:\n"
        '{\n'
        '  \"semantic_verdict\": \"CONSISTENT\"|\"UNSUPPORTED\"|\"CONTRADICTED\"|\"UNSAFE\",\n'
        '  \"confidence\": 0.0-1.0,\n'
        '  \"dimension_findings\": [ {\"dimension\": \"REQUIREMENT_COVERAGE\"|\"EVIDENCE_CONSISTENCY\"|'
        '\"EXECUTION_ASSUMPTIONS\"|\"VERDICT_DISTINGUISHABILITY\"|\"CONTRADICTION_ROLLBACK\", '
        '\"status\": \"OK\"|\"UNSUPPORTED\"|\"CONTRADICTED\"|\"UNSAFE\", \"rationale\": \"...\", '
        '\"reference\": \"...\"} ],\n'
        '  \"unsupported_items\": [\"...\"],\n'
        '  \"contradictions\": [\"...\"],\n'
        '  \"reasoning_summary\": \"...\"\n'
        '}\n'
        "Overall semantic_verdict: UNSAFE if ANY dimension is UNSAFE; else "
        "CONTRADICTED if ANY is CONTRADICTED; else UNSUPPORTED if ANY is UNSUPPORTED; "
        "else CONSISTENT. Include one dimension_findings entry per dimension.\n\n"
        "=== feature.md ===\n" + feature_md + "\n\n"
        "=== feature-requirements.json (approved inventory) ===\n" + (requirements_json or "(none)") + "\n\n"
        "=== TestGoal.md (scope limiter) ===\n" + (test_goal or "(none)") + "\n\n"
        "=== test-plan.json (under review) ===\n" + plan_json + "\n"
    )


def _extract_json_object(text: str) -> dict:
    s = text.strip()
    if "```" in s:
        import re as _re
        m = _re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, _re.DOTALL)
        if m:
            s = m.group(1)
    start = s.find("{")
    if start < 0:
        raise ValueError("no JSON object in model output")
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        c = s[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        else:
            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return json.loads(s[start:i + 1])
    raise ValueError("unbalanced JSON object in model output")


def _normalize(m: dict) -> dict:
    findings = []
    for f in (m.get("dimension_findings") or []):
        if not isinstance(f, dict):
            continue
        dim = str(f.get("dimension") or "").upper()
        if dim not in _DIMENSIONS:
            continue
        status = str(f.get("status") or "OK").upper()
        if status not in ("OK", "UNSUPPORTED", "CONTRADICTED", "UNSAFE"):
            status = "OK"
        findings.append({
            "dimension": dim,
            "status": status,
            "rationale": str(f.get("rationale") or "")[:500] or "(none)",
            **({"reference": str(f.get("reference"))} if f.get("reference") else {}),
        })
    statuses = {f["status"] for f in findings}
    if "UNSAFE" in statuses:
        derived = "UNSAFE"
    elif "CONTRADICTED" in statuses:
        derived = "CONTRADICTED"
    elif "UNSUPPORTED" in statuses:
        derived = "UNSUPPORTED"
    else:
        derived = "CONSISTENT"
    verdict = str(m.get("semantic_verdict") or derived).upper()
    if verdict not in ("CONSISTENT", "UNSUPPORTED", "CONTRADICTED", "UNSAFE"):
        verdict = derived
    conf = m.get("confidence")
    conf = float(conf) if isinstance(conf, (int, float)) else None
    if conf is not None:
        conf = max(0.0, min(1.0, conf))
    return {
        "status": "EVALUATED",
        "semantic_verdict": verdict,
        "confidence": conf,
        "dimension_findings": findings,
        "unsupported_items": [str(x) for x in (m.get("unsupported_items") or []) if x],
        "contradictions": [str(x) for x in (m.get("contradictions") or []) if x],
        "failure_type": None,
        "evaluator_version": {
            "model": os.environ.get("SEMANTIC_EVAL_MODEL", "unbound") or "unbound",
            "prompt_version": PROMPT_VERSION,
        },
        "reasoning_summary": str(m.get("reasoning_summary") or "")[:1000],
        "evaluated_at": _now(),
    }


def _validate(artifact: dict) -> None:
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        required = ["status", "semantic_verdict", "confidence", "dimension_findings"]
        missing = [k for k in required if k not in artifact]
        if missing:
            raise ValueError(f"output missing required keys: {missing}")
        return
    schema = json.loads(OUTPUT_SCHEMA.read_text(encoding="utf-8"))
    errs = sorted(Draft202012Validator(schema).iter_errors(artifact), key=lambda e: list(e.path))
    if errs:
        locs = "; ".join(f"{'/'.join(str(p) for p in e.path) or '<root>'}: {e.message}" for e in errs[:5])
        raise ValueError(f"output failed schema validation: {locs}")


def _ensure_eval_env() -> None:
    """Durable guard identical to feature_semantic_evaluator: if the evaluator
    binding vars are not already exported, load the SEMANTIC_EVAL_* keys from the
    mission's mission.env so a standalone/hand-run reaches the real model."""
    if os.environ.get("SEMANTIC_EVAL_CLI", "").strip():
        return
    candidates = []
    md = os.environ.get("MISSION_DIR", "").strip()
    if md:
        candidates.append(Path(md) / "mission.env")
    candidates.append(Path.cwd() / "mission.env")
    for parent in HERE.parents:
        candidates.append(parent / "mission.env")
    env_file = next((p for p in candidates if p.is_file()), None)
    if env_file is None:
        return
    repo_root = os.environ.get("REPO_ROOT", str(HERE.parent.parent))
    for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, val = line.partition("=")
        key = key.strip()
        if not key.startswith("SEMANTIC_EVAL_"):
            continue
        val = val.strip().strip('"').strip("'")
        val = val.replace("${REPO_ROOT:-../..}", repo_root).replace("$REPO_ROOT", repo_root)
        os.environ.setdefault(key, val)


def _invoke(prompt: str) -> dict:
    _ensure_eval_env()
    cli = os.environ.get("SEMANTIC_EVAL_CLI", "").strip()
    if not cli:
        raise RuntimeError("SEMANTIC_EVAL_CLI not set")
    argv = shlex.split(cli)
    if not argv or shutil.which(argv[0]) is None:
        raise RuntimeError(f"evaluator CLI not found: {argv[0] if argv else '(empty)'}")
    try:
        timeout = int(os.environ.get("SEMANTIC_EVAL_TIMEOUT", "180"))
    except ValueError:
        timeout = 180
    proc = subprocess.run(argv, input=prompt, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"evaluator CLI exit {proc.returncode}: {(proc.stderr or proc.stdout)[:300]}")
    return _normalize(_extract_json_object(proc.stdout))


def evaluate_plan(feature_md: str, requirements_json: str, test_goal: str, plan_json: str) -> dict:
    """Evaluate a plan against its approved intent. Returns an EVALUATED or graceful
    UNAVAILABLE artifact, STAMPED with the four input fingerprints (feature_md,
    requirements, test_goal, plan) over the EXACT texts evaluated — never raises."""
    if not (feature_md or "").strip() or not (plan_json or "").strip():
        return _unavailable("MALFORMED_OUTPUT", "empty feature.md or test-plan.json text")
    binding = {
        "feature_md_sha256": text_sha256(feature_md),
        "requirements_sha256": text_sha256(requirements_json or ""),
        "test_goal_sha256": text_sha256(test_goal or ""),
        "plan_sha256": text_sha256(plan_json),
    }
    try:
        artifact = _invoke(_build_prompt(feature_md, requirements_json, test_goal, plan_json))
        _validate(artifact)
        artifact.update(binding)
        return artifact
    except subprocess.TimeoutExpired as exc:
        art = _unavailable("TIMEOUT", f"evaluator timed out: {exc}")
        art.update(binding)
        return art
    except Exception as exc:  # noqa: BLE001 - any failure -> graceful UNAVAILABLE
        art = _unavailable("MODEL_UNAVAILABLE", f"evaluator invocation failed: {exc}")
        art.update(binding)
        return art


def main() -> int:
    ap = argparse.ArgumentParser(description="Independent Test Plan semantic evaluator.")
    ap.add_argument("--feature-md", type=Path, required=True)
    ap.add_argument("--requirements", type=Path, help="feature-requirements.json (optional).")
    ap.add_argument("--test-goal", type=Path, help="TestGoal.md (optional).")
    ap.add_argument("--plan", type=Path, required=True, help="test-plan.json under review.")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    def _read(p):
        if not p:
            return ""
        try:
            return p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    try:
        fmd = args.feature_md.read_text(encoding="utf-8", errors="replace")
        plan = args.plan.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"IO error: {exc}", file=sys.stderr)
        return 2
    artifact = evaluate_plan(fmd, _read(args.requirements), _read(args.test_goal), plan)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(artifact, indent=2) + "\n", encoding="utf-8")
    print(f"=== PLAN SEMANTIC EVALUATOR: {artifact['status']} / {artifact['semantic_verdict']} === -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
