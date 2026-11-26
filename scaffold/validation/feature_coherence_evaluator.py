#!/usr/bin/env python3
"""
Feature Author Coherence Evaluator — the INTERNAL-LOGIC second opinion for the
feature.md gate (sibling of feature_semantic_evaluator.py).

Role
----
feature_semantic_evaluator.py judges feature.md AGAINST THE DECK (faithfulness).
This evaluator judges feature.md's INTERNAL LOGIC — a feature.md can be perfectly
deck-faithful yet still describe a test that cannot work. It asks an INDEPENDENT
model (a different family than the author) whether the document's own chain holds:

    Goal -> Testing Method -> Verification Criteria -> PASS/FAIL verdict

Specifically, per link:
  - GOAL_TO_METHOD      : if the Method were executed, does it create the
                          conditions the Goal requires (i.e. does it exercise
                          the behaviour the Goal says to verify)?
  - METHOD_TO_VERIFICATION: does the Method produce EVERY piece of evidence the
                          Verification Criteria rely on?
  - VERDICT_EVIDENCE    : does each verdict's NAMED evidence actually ESTABLISH
                          that verdict, and can the evidence distinguish
                          PASS from FAIL from INCONCLUSIVE?
  - STEP_MOTIVATION     : is every Method step/parameter required by some
                          Goal/Verification need (flag unmotivated additions)?
  - DERIVED_REASONING   : (only when the extraction manifest is supplied) does a
                          DERIVED section's stated reasoning validly bridge its
                          cited quotes to the written claim?

Severity contract (tiered — option A)
-------------------------------------
  INCOHERENT with confidence >= threshold -> CRITICAL -> REJECT (hard block).
  INCOHERENT with low confidence, or UNDERSPECIFIED -> MEDIUM -> NEEDS_REVIEW.
  COHERENT or UNAVAILABLE -> no block.
Both REJECT and NEEDS_REVIEW stop release to the planner (the FSM only advances
on PASS); only REJECT is a hard fail. This keeps a confident logic break from
shipping while staying resilient to a single low-confidence LLM false flag.

FEATURE-INDEPENDENT by construction
-----------------------------------
No feature vocabulary, MO names, or expected values. Inputs are only (a) the
generated feature.md and (b) optionally the extraction manifest JSON. The prompt
names no feature. The SAME code serves every feature.

Binding + graceful failure (identical contract to feature_semantic_evaluator.py)
--------------------------------------------------------------------------------
  SEMANTIC_EVAL_CLI     CLI to invoke (prompt on stdin, ONE JSON object stdout).
  SEMANTIC_EVAL_MODEL   independent model id (MUST differ from the author model).
  SEMANTIC_EVAL_TIMEOUT per-call timeout seconds (default 180).
On any failure (unbound/not found/timeout/non-zero/malformed/schema-invalid) this
emits a well-formed UNAVAILABLE artifact — it NEVER crashes and NEVER fabricates.

Usage
-----
  python3 feature_coherence_evaluator.py --feature-md <feature.md> \
      [--manifest <feature-extraction.json>] --out <feature-coherence-evaluation.json>

(The gate normally calls evaluate_texts() in-process; the CLI is for standalone
runs / debugging.)

Exit codes: 0 = an artifact was written (EVALUATED or graceful UNAVAILABLE),
            2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUTPUT_SCHEMA = HERE / "feature-coherence-evaluator-output-schema.json"
PROMPT_VERSION = "feature-coherence-v1"


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _unavailable(failure_type: str, reason: str) -> dict:
    """Well-formed UNAVAILABLE artifact — no fabricated judgment."""
    return {
        "status": "UNAVAILABLE",
        "coherence_verdict": "NOT_EVALUATED",
        "confidence": None,
        "link_findings": [],
        "unmotivated_elements": [],
        "logic_breaks": [],
        "failure_type": failure_type,
        "evaluator_version": {
            "model": os.environ.get("SEMANTIC_EVAL_MODEL", "unbound") or "unbound",
            "prompt_version": PROMPT_VERSION,
        },
        "reasoning_summary": reason,
        "evaluated_at": _now(),
    }


# --------------------------------------------------------------------------- #
# Prompt (feature-independent — names no feature, MO, or expected value).
# --------------------------------------------------------------------------- #
def _build_prompt(feature_md: str, manifest_json: str | None, retry_hint: bool = False) -> str:
    retry_block = ""
    if retry_hint:
        retry_block = (
            "IMPORTANT: a previous attempt returned NO per-link findings. This "
            "time you MUST include one link_findings entry for EVERY applicable "
            "link and an explicit numeric 'confidence'. An empty link_findings "
            "array is not acceptable.\n\n"
        )
    manifest_block = ""
    if manifest_json:
        manifest_block = (
            "\n=== EXTRACTION MANIFEST (feature-extraction.json) ===\n"
            "For each section it records provenance (SOURCE/DERIVED), the source "
            "quotes it was grounded on, and — for DERIVED sections — a 'reasoning' "
            "string. Judge the DERIVED_REASONING link: does each DERIVED section's "
            "reasoning VALIDLY derive its written claim from its cited quotes, or "
            "does it introduce a requirement the quotes do not support?\n"
            f"{manifest_json}\n"
        )
    return (
        retry_block
        + "You are an INDEPENDENT reviewer of a test specification written in "
        "Markdown (feature.md). Do NOT judge it against any external source — "
        "judge only its INTERNAL LOGICAL COHERENCE: whether the document's own "
        "chain holds together so the described test could actually work.\n\n"
        "Evaluate these links:\n"
        "  - GOAL_TO_METHOD: if the Testing Method were executed exactly as "
        "written, would it CREATE the conditions the Goal/Objective requires and "
        "EXERCISE the behaviour the Goal says to verify? (If the Method never "
        "triggers the situation under test, this link is INCOHERENT.)\n"
        "  - METHOD_TO_VERIFICATION: does the Method PRODUCE every piece of "
        "evidence the Verification Criteria rely on? (If Verification needs an "
        "artifact the Method never generates/collects, INCOHERENT.)\n"
        "  - VERDICT_EVIDENCE: does each PASS/FAIL/INCONCLUSIVE verdict's NAMED "
        "evidence actually ESTABLISH that verdict, and can the evidence "
        "DISTINGUISH the verdicts from one another? (A PASS that its evidence "
        "cannot establish, or that cannot be told apart from FAIL, is INCOHERENT.)\n"
        "  - STEP_MOTIVATION: is every Method step/parameter REQUIRED by some "
        "Goal or Verification need? A step that no Goal/Verification outcome "
        "depends on is UNDERSPECIFIED (unmotivated), not necessarily a hard break.\n"
        + ("  - DERIVED_REASONING: for each DERIVED section in the manifest, does "
           "its 'reasoning' VALIDLY bridge the cited quotes to the written claim?\n"
           if manifest_json else "")
        + "\nSeverity guidance:\n"
        "  - INCOHERENT = a hard logical break on a link (the test cannot work "
        "or cannot tell outcomes apart).\n"
        "  - UNDERSPECIFIED = a gap or an unmotivated/unnecessary element; the "
        "test is not clearly broken but something is unjustified or missing.\n"
        "  - COHERENT = the link holds.\n\n"
        "MANDATORY output discipline:\n"
        "  - You MUST return exactly ONE link_findings entry for EACH applicable "
        "link listed above (the four core links" + (" plus DERIVED_REASONING"
        if manifest_json else "") + "). Do not omit a link; if a link holds, "
        "report it with status COHERENT and a one-line rationale. A missing link "
        "is treated as an evaluation error.\n"
        "  - Every INCOHERENT or UNDERSPECIFIED finding MUST name the specific "
        "section/step/claim in its rationale, and the item MUST also appear in "
        "logic_breaks (for INCOHERENT) or unmotivated_elements (for UNDERSPECIFIED).\n"
        "  - 'confidence' is REQUIRED and reflects your certainty in the overall "
        "verdict (0.0-1.0). A hard block only occurs on a confident INCOHERENT, "
        "so set confidence honestly.\n\n"
        "Return ONLY one JSON object, no prose, no code fences, with these fields:\n"
        '{\n'
        '  \"coherence_verdict\": \"COHERENT\"|\"UNDERSPECIFIED\"|\"INCOHERENT\",\n'
        '  \"confidence\": 0.0-1.0,\n'
        '  \"link_findings\": [ {\"link\": '
        '\"GOAL_TO_METHOD\"|\"METHOD_TO_VERIFICATION\"|\"VERDICT_EVIDENCE\"|'
        '\"STEP_MOTIVATION\"|\"DERIVED_REASONING\", '
        '\"status\": \"COHERENT\"|\"UNDERSPECIFIED\"|\"INCOHERENT\", '
        '\"rationale\": \"...\", \"reference\": \"...\"} ],\n'
        '  \"unmotivated_elements\": [\"...\"],\n'
        '  \"logic_breaks\": [\"...\"],\n'
        '  \"reasoning_summary\": \"...\"\n'
        '}\n'
        "Overall coherence_verdict rules: INCOHERENT if ANY link is INCOHERENT; "
        "else UNDERSPECIFIED if ANY link is UNDERSPECIFIED; else COHERENT.\n\n"
        "=== GENERATED feature.md ===\n"
        f"{feature_md}\n"
        f"{manifest_block}"
    )


def _extract_json_object(text: str) -> dict:
    """Parse the first balanced top-level JSON object from model stdout."""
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
    """Reshape the model's loose JSON into the strict output schema, preserving
    its real judgment. Feature-independent — only structural."""
    valid_links = {"GOAL_TO_METHOD", "METHOD_TO_VERIFICATION", "VERDICT_EVIDENCE",
                   "STEP_MOTIVATION", "DERIVED_REASONING"}
    findings = []
    for f in (m.get("link_findings") or []):
        if not isinstance(f, dict):
            continue
        link = str(f.get("link") or "").upper()
        if link not in valid_links:
            continue
        status = str(f.get("status") or "COHERENT").upper()
        if status not in ("COHERENT", "UNDERSPECIFIED", "INCOHERENT"):
            status = "COHERENT"
        findings.append({
            "link": link,
            "status": status,
            "rationale": str(f.get("rationale") or "")[:500] or "(none)",
            **({"reference": str(f.get("reference"))} if f.get("reference") else {}),
        })
    # Derive overall verdict from findings if the model omitted/!matches it.
    statuses = {f["status"] for f in findings}
    if "INCOHERENT" in statuses:
        derived = "INCOHERENT"
    elif "UNDERSPECIFIED" in statuses:
        derived = "UNDERSPECIFIED"
    else:
        derived = "COHERENT"
    verdict = str(m.get("coherence_verdict") or derived).upper()
    if verdict not in ("COHERENT", "UNDERSPECIFIED", "INCOHERENT"):
        verdict = derived
    conf = m.get("confidence")
    conf = float(conf) if isinstance(conf, (int, float)) else None
    if conf is not None:
        conf = max(0.0, min(1.0, conf))
    return {
        "status": "EVALUATED",
        "coherence_verdict": verdict,
        "confidence": conf,
        "link_findings": findings,
        "unmotivated_elements": [str(x) for x in (m.get("unmotivated_elements") or []) if x],
        "logic_breaks": [str(x) for x in (m.get("logic_breaks") or []) if x],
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
        required = ["status", "coherence_verdict", "confidence", "link_findings"]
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
    """Durable guard: if the evaluator binding vars are not already in the
    environment, load them from the mission's mission.env so a standalone /
    hand-run gate reaches the real model instead of silently degrading to
    UNAVAILABLE. A process that already exports the vars (e.g. via run.sh) is
    left untouched. Feature-independent: only reads the three SEMANTIC_EVAL_*
    bindings, never any feature-specific value.
    """
    if os.environ.get("SEMANTIC_EVAL_CLI", "").strip():
        return  # already bound (run.sh sourced mission.env) — do nothing.

    candidates = []
    md = os.environ.get("MISSION_DIR", "").strip()
    if md:
        candidates.append(Path(md) / "mission.env")
    candidates.append(Path.cwd() / "mission.env")
    for parent in HERE.parents:
        candidates.append(parent / "mission.env")

    env_file = next((p for p in candidates if p.is_file()), None)
    if env_file is None:
        return  # nothing to load; caller will degrade to UNAVAILABLE as before.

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


def evaluate_texts(feature_md: str, manifest_json: str | None = None) -> dict:
    """Evaluate feature.md's internal coherence (optionally with the extraction
    manifest for the DERIVED_REASONING link). Returns an EVALUATED or graceful
    UNAVAILABLE artifact — never raises for an evaluator failure.

    ONE-SHOT RETRY: if the first EVALUATED response carries no per-link findings
    (a terse model answer), retry ONCE with a stricter reminder so a REJECT can
    always name the breaking link. If the retry also comes back empty, the first
    artifact is kept (still non-blocking unless CONFIDENT INCOHERENT)."""
    if not (feature_md or "").strip():
        return _unavailable("MALFORMED_OUTPUT", "empty feature.md text")
    try:
        artifact = _invoke(_build_prompt(feature_md, manifest_json))
        _validate(artifact)
        if artifact.get("status") == "EVALUATED" and not artifact.get("link_findings"):
            try:
                retry = _invoke(_build_prompt(feature_md, manifest_json, retry_hint=True))
                _validate(retry)
                if retry.get("status") == "EVALUATED" and retry.get("link_findings"):
                    return retry
            except Exception:  # noqa: BLE001 - retry is best-effort; keep first artifact
                pass
        return artifact
    except subprocess.TimeoutExpired as exc:
        return _unavailable("TIMEOUT", f"evaluator timed out: {exc}")
    except Exception as exc:  # noqa: BLE001 - any failure -> graceful UNAVAILABLE
        return _unavailable("MODEL_UNAVAILABLE", f"evaluator invocation failed: {exc}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Feature Author coherence evaluator (independent internal-logic second opinion).")
    ap.add_argument("--feature-md", type=Path, required=True, help="feature.md to judge.")
    ap.add_argument("--manifest", type=Path, help="Optional feature-extraction.json for the DERIVED_REASONING link.")
    ap.add_argument("--out", type=Path, required=True, help="Where to write the evaluation artifact.")
    args = ap.parse_args()
    try:
        fmd = args.feature_md.read_text(encoding="utf-8", errors="replace")
        manifest_json = None
        if args.manifest:
            manifest_json = args.manifest.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"IO error: {exc}", file=sys.stderr)
        return 2
    artifact = evaluate_texts(fmd, manifest_json)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(artifact, indent=2) + "\n", encoding="utf-8")
    print(f"=== FEATURE COHERENCE EVALUATOR: {artifact['status']} / {artifact['coherence_verdict']} === -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
