#!/usr/bin/env python3
"""
Semantic Evaluator (V5.0) — runtime helper (LLM invocation boundary).

Role
----
This is the LLM-facing half of the Semantic Evaluator. During a live mission the orchestrator:

  1. Builds the input (semantic-evaluator-input.json) and runs the INPUT gate
     (validate_semantic_evaluator.py --input).
  2. Invokes the strong evaluator LLM with the versioned prompt
     (evaluation/prompts/semantic-evaluator-v1.txt) + rubric
     (evaluation/rubrics/semantic-evaluation-rubric.json) over the Analyzer output, Verifier output,
     and the ORIGINAL test plan, producing a candidate conforming to
     semantic-evaluator-output-schema.json.
  3. Runs the OUTPUT gate (validate_semantic_evaluator.py --output ...). Only a gated artifact is
     trusted downstream.

This module is the seam for step 2. It binds to a LOCAL LLM CLI via subprocess (configurable),
and degrades gracefully when no CLI is configured/available:
  * assembles the evaluation context deterministically, and
  * invoke_llm() runs the CLI named by the SEMANTIC_EVAL_CLI environment variable (prompt + rubric +
    context on stdin; JSON object on stdout, validated against semantic-evaluator-output-schema.json),
  * on any evaluator failure (SEMANTIC_EVAL_CLI unset / CLI not found, timeout, non-zero exit,
    malformed response, schema failure, model unavailable) emits a well-formed UNAVAILABLE artifact
    (consistency_score=null, semantic_verdict=NOT_EVALUATED, hallucination_risk=UNKNOWN, failure_type
    set) rather than inventing a score.

Binding (option 1 — local CLI; no SDK/network credentials in code):
  SEMANTIC_EVAL_CLI    REQUIRED to bind. The CLI command (may include args, shlex-parsed), e.g.
                       "cr --json" or "q chat --no-interactive". Unset -> graceful UNAVAILABLE.
  SEMANTIC_EVAL_MODEL  optional model id (recorded in evaluator_version.model; appended as
                       "--model <id>" only when SEMANTIC_EVAL_CLI_ADD_MODEL_FLAG=1).
  SEMANTIC_EVAL_TIMEOUT optional per-call timeout seconds (default 120).

GRACEFUL FAILURE (cross-cutting invariant): a semantic-evaluator failure MUST NOT crash the workflow.
It is recorded as structured evidence; the orchestrator records
`missing_metrics += semantic_eval.consistency_score` and the Confidence/Evidence/Semantic Gate applies
the deterministic fallback. Missing metrics are pessimistic, never favourable.

To wire a hosted model instead of a local CLI, re-implement `invoke_llm(context)` to call the provider
and return a dict conforming to semantic-evaluator-output-schema.json; keep the try/except so a raised
error becomes an UNAVAILABLE artifact, never an unhandled exception.

Usage
-----
  python3 semantic_evaluator.py --input semantic-evaluator-input.json \
      --out results/semantic-evaluation.json [--pass-threshold 70]

Exit codes: 0 = an artifact was written (PASS or a graceful UNAVAILABLE), 2 = usage/IO error.
The artifact is authoritative only AFTER validate_semantic_evaluator.py --output accepts it.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MISSION_DIR = HERE.parent
PROMPT = HERE / "evaluation" / "prompts" / "semantic-evaluator-v1.txt"
RUBRIC = HERE / "evaluation" / "rubrics" / "semantic-evaluation-rubric.json"

EVALUATOR_VERSION = {
    "evaluator_version": "1.0",
    "rubric_version": "v1",
    "prompt_version": "semantic-evaluator-v1",
    "model": "unbound",
    "golden_dataset_version": "v1.0",
}


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _resolve(rel: str) -> Path:
    p = Path(rel)
    if p.is_absolute():
        return p
    # Resolve mission-relative artifact paths against the ACTIVE mission dir
    # (MISSION_DIR env var), falling back to the module default. HERE.parent is
    # the scaffold dir, which is NOT where per-run artifacts live.
    base = os.environ.get("MISSION_DIR", "").strip()
    root = Path(base).resolve() if base and Path(base).is_dir() else MISSION_DIR
    return (root / rel).resolve()


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _unavailable(iteration, analyzer_verdict, verification_status, raw_conf, failure_type, reason):
    """Well-formed UNAVAILABLE artifact — no invented score."""
    return {
        "status": "UNAVAILABLE",
        "analyzer_verdict": analyzer_verdict or "INCONCLUSIVE",
        "verification_status": verification_status or "INCONCLUSIVE",
        "iteration": iteration,
        "consistency_score": None,
        "semantic_verdict": "NOT_EVALUATED",
        "hallucination_risk": "UNKNOWN",
        "dimensions": {k: 0 for k in [
            "evidence_grounding", "causal_consistency", "objective_alignment",
            "expected_actual_consistency", "temporal_consistency", "configuration_consistency",
            "alternative_explanation", "unsupported_claim_penalty",
        ]},
        "logical_chain": [],
        "unsupported_claims": [],
        "missing_evidence": [],
        "contradicting_evidence": [],
        "golden_references": [],
        "raw_confidence": raw_conf,
        "semantic_adjusted_confidence": None,
        "reasoning_summary": reason,
        "failure_type": failure_type,
        "evaluator_version": dict(EVALUATOR_VERSION),
        "evaluated_at": _now(),
        "notes": "Graceful evaluator failure — the Gate applies the deterministic fallback; consistency_score is a missing metric (pessimistic).",
    }


def _build_evaluator_prompt(context: dict) -> str:
    """Compose the full model prompt: versioned instructions + rubric + evaluation context.

    The returned string is self-contained and instructs the model to emit ONLY a single JSON
    object conforming to semantic-evaluator-output-schema.json.
    """
    prompt_txt = ""
    rubric_txt = ""
    try:
        prompt_txt = Path(context.get("prompt_path", str(PROMPT))).read_text(encoding="utf-8")
    except OSError:
        prompt_txt = ""
    try:
        rubric_txt = Path(context.get("rubric_path", str(RUBRIC))).read_text(encoding="utf-8")
    except OSError:
        rubric_txt = ""
    data = context.get("input", {})
    artifacts = context.get("artifacts", {}) or {}
    pass_thr = context.get("pass_threshold", 70)
    parts = [
        prompt_txt.strip(),
        "\n\n=== RUBRIC (semantic-evaluation-rubric.json) ===\n" + rubric_txt.strip(),
        "\n\n=== SEMANTIC_PASS_THRESHOLD ===\n" + str(pass_thr),
        "\n\n=== EVALUATION CONTEXT (analyzer/verifier/plan pointers for THIS iteration) ===\n"
        + json.dumps(data, indent=2),
        "\n\n=== ANALYZER OUTPUT (results.json — the reasoning + claims + evidence you must evaluate) ===\n"
        + json.dumps(artifacts.get("analyzer_output"), indent=2),
        "\n\n=== VERIFIER OUTPUT (reliability context) ===\n"
        + json.dumps(artifacts.get("verifier_output"), indent=2),
        "\n\n=== ORIGINAL TEST PLAN (immutable objective + mandatory pass criteria) ===\n"
        + json.dumps(artifacts.get("original_test_plan"), indent=2),
        "\n\nAll material needed is embedded ABOVE; do NOT attempt to read any files. "
        "Return ONLY the JSON object described in OUTPUT. No prose, no code fences.",
    ]
    return "\n".join(p for p in parts if p)


def _extract_json_object(text: str) -> dict:
    """Parse the first complete top-level JSON object from model stdout.

    Tolerant of leading/trailing prose or a ```json fence; raises ValueError if none is found.
    """
    s = text.strip()
    # strip a code fence if present
    if "```" in s:
        import re as _re
        m = _re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, _re.DOTALL)
        if m:
            s = m.group(1)
    # find the first balanced {...}
    start = s.find("{")
    if start < 0:
        raise ValueError("no JSON object found in model output")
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


def _validate_against_output_schema(artifact: dict) -> None:
    """Raise if the artifact does not conform to semantic-evaluator-output-schema.json.

    A schema violation here becomes a graceful UNAVAILABLE in evaluate() (never a bad score).
    """
    schema_path = HERE / "semantic-evaluator-output-schema.json"
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        # jsonschema not installed: fall back to a minimal structural check.
        required = ["status", "consistency_score", "semantic_verdict", "dimensions"]
        missing = [k for k in required if k not in artifact]
        if missing:
            raise ValueError(f"model output missing required keys: {missing}")
        return
    schema = _load_json(schema_path)
    errors = sorted(Draft202012Validator(schema).iter_errors(artifact), key=lambda e: list(e.path))
    if errors:
        locs = "; ".join(f"{'/'.join(str(p) for p in e.path) or '<root>'}: {e.message}" for e in errors[:5])
        raise ValueError(f"model output failed schema validation: {locs}")


def invoke_llm(context: dict) -> dict:
    """Bind the Semantic Evaluator to a local LLM CLI via subprocess (option 1).

    Configuration (environment, never hard-coded):
      SEMANTIC_EVAL_CLI    - the CLI command to run; may contain arguments, parsed with shlex
                             (e.g. "cr --json", "q chat --no-interactive"). REQUIRED to bind.
      SEMANTIC_EVAL_MODEL  - optional model id, recorded in evaluator_version.model and appended
                             as "--model <id>" ONLY when SEMANTIC_EVAL_CLI_ADD_MODEL_FLAG=1.
      SEMANTIC_EVAL_TIMEOUT- optional per-call timeout seconds (default 120).

    Behaviour contract (do NOT weaken):
      * If SEMANTIC_EVAL_CLI is unset or the binary is not found -> raise -> the caller records a
        graceful UNAVAILABLE artifact (this is the "unbound in this environment" default).
      * The prompt (versioned instructions + rubric + evaluation context) is sent on stdin.
      * stdout is parsed as a single JSON object and validated against the output schema; any
        parse/validation/timeout/non-zero-exit failure RAISES -> graceful UNAVAILABLE (never a
        fabricated score).
      * evaluator_version.model is stamped from SEMANTIC_EVAL_MODEL (or the CLI name).
    """
    import os
    import shlex
    import shutil
    import subprocess
    from pathlib import Path

    # Durable guard: if the evaluator is not already bound in this process,
    # load the SEMANTIC_EVAL_* vars from the mission's mission.env so a
    # standalone / hand-run gate reaches the real model instead of silently
    # degrading to UNAVAILABLE. A process that already exports the vars (e.g.
    # via run.sh) is left untouched. Feature-independent: only the three
    # SEMANTIC_EVAL_* bindings are read.
    if not os.environ.get("SEMANTIC_EVAL_CLI", "").strip():
        _here = Path(__file__).resolve().parent
        _cands = []
        _md = os.environ.get("MISSION_DIR", "").strip()
        if _md:
            _cands.append(Path(_md) / "mission.env")
        _cands.append(Path.cwd() / "mission.env")
        _cands += [p / "mission.env" for p in _here.parents]
        _env_file = next((p for p in _cands if p.is_file()), None)
        if _env_file is not None:
            _repo_root = os.environ.get("REPO_ROOT", str(_here.parent.parent))
            for _raw in _env_file.read_text(encoding="utf-8", errors="replace").splitlines():
                _line = _raw.strip()
                if not _line or _line.startswith("#") or "=" not in _line:
                    continue
                if _line.startswith("export "):
                    _line = _line[len("export "):]
                _k, _, _v = _line.partition("=")
                _k = _k.strip()
                if not _k.startswith("SEMANTIC_EVAL_"):
                    continue
                _v = _v.strip().strip('"').strip("'")
                _v = _v.replace("${REPO_ROOT:-../..}", _repo_root).replace("$REPO_ROOT", _repo_root)
                os.environ.setdefault(_k, _v)

    cli = os.environ.get("SEMANTIC_EVAL_CLI", "").strip()
    if not cli:
        raise RuntimeError("no evaluator model bound: SEMANTIC_EVAL_CLI is not set")
    argv = shlex.split(cli)
    if not argv or shutil.which(argv[0]) is None:
        raise RuntimeError(f"evaluator CLI not found on PATH: {argv[0] if argv else '(empty)'}")

    model_id = os.environ.get("SEMANTIC_EVAL_MODEL", "").strip()
    if model_id and os.environ.get("SEMANTIC_EVAL_CLI_ADD_MODEL_FLAG") == "1":
        argv += ["--model", model_id]
    try:
        per_attempt_timeout = int(os.environ.get("SEMANTIC_EVAL_TIMEOUT", "120"))
    except ValueError:
        per_attempt_timeout = 120
    # SEMANTIC_EVAL_TIMEOUT is the PER-ATTEMPT budget (that is how the wrapper, our
    # SEMANTIC_EVAL_CLI, interprets it for each kiro-cli turn). The wrapper may run up
    # to SEMANTIC_EVAL_ATTEMPTS bounded internal retries, so this OUTER cap on the whole
    # wrapper process must accommodate that bounded sequence plus modest process overhead
    # — otherwise the outer subprocess.run would kill the wrapper mid-retry (surfacing as
    # a TIMEOUT) and discard the wrapper's own attempts. We do NOT change the per-attempt
    # budget, the model, thresholds, the attempt COUNT, or the workflow M-retry budget;
    # we only size the outer cap to the retry policy the wrapper already has. The attempts
    # value mirrors the wrapper's own env name/default/clamp exactly.
    try:
        _attempts = int(os.environ.get("SEMANTIC_EVAL_ATTEMPTS", "3"))
    except ValueError:
        _attempts = 3
    _attempts = max(1, min(_attempts, 5))
    _OVERHEAD_SECONDS = 15  # process spawn + stdout handling per attempt; small, bounded
    timeout = per_attempt_timeout * _attempts + _OVERHEAD_SECONDS

    prompt = _build_evaluator_prompt(context)
    proc = subprocess.run(argv, input=prompt, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"evaluator CLI exit {proc.returncode}: {(proc.stderr or proc.stdout)[:300]}")

    artifact = _extract_json_object(proc.stdout)
    _validate_against_output_schema(artifact)
    # Record which model produced the score (config wins; else the CLI name).
    ev = dict(EVALUATOR_VERSION)
    ev["model"] = model_id or argv[0]
    artifact.setdefault("evaluator_version", {})
    if isinstance(artifact["evaluator_version"], dict):
        artifact["evaluator_version"].update({k: v for k, v in ev.items()
                                              if k not in artifact["evaluator_version"]})
        artifact["evaluator_version"]["model"] = ev["model"]
    else:
        artifact["evaluator_version"] = ev
    return artifact


def evaluate(input_path: Path, pass_threshold: int) -> dict:
    data = _load_json(input_path)
    iteration = data.get("iteration")

    analyzer_verdict = verification_status = raw_conf = None
    try:
        ao = _load_json(_resolve(data["analyzer_output"]["path"]))
        analyzer_verdict = ao.get("verdict")
        conf = ao.get("confidence") or {}
        if isinstance(conf, dict) and isinstance(conf.get("score"), (int, float)):
            raw_conf = float(conf["score"])
    except (OSError, json.JSONDecodeError, KeyError):
        analyzer_verdict = None
    try:
        vo = _load_json(_resolve(data["verifier_output"]["path"]))
        verification_status = vo.get("verification_status")
    except (OSError, json.JSONDecodeError, KeyError):
        verification_status = None

    # Inline the ACTUAL artifact contents (not just path pointers) so the
    # independent model can judge the real analyzer reasoning + verifier result +
    # original objective. The model runs in a neutral CWD and cannot open these
    # files itself; passing only paths yields a spurious "files not found" / empty
    # judgment. We embed the resolved JSON contents directly.
    embedded = {}
    for _key in ("analyzer_output", "verifier_output", "original_test_plan"):
        try:
            _ref = data.get(_key) or {}
            _p = _ref.get("path") if isinstance(_ref, dict) else _ref
            if _p:
                embedded[_key] = _load_json(_resolve(_p))
        except (OSError, json.JSONDecodeError, KeyError, TypeError):
            embedded[_key] = None
    context = {"input": data, "artifacts": embedded, "prompt_path": str(PROMPT),
               "rubric_path": str(RUBRIC), "pass_threshold": pass_threshold}
    try:
        artifact = invoke_llm(context)
        # A real integration would normally trust invoke_llm's own copy-through; enforce the
        # immutable/immovable fields defensively here regardless.
        artifact.setdefault("iteration", iteration)
        artifact["analyzer_verdict"] = analyzer_verdict or artifact.get("analyzer_verdict")
        artifact["verification_status"] = verification_status or artifact.get("verification_status")
        artifact["raw_confidence"] = raw_conf if raw_conf is not None else artifact.get("raw_confidence")
        artifact.setdefault("evaluator_version", dict(EVALUATOR_VERSION))
        return artifact
    except Exception as exc:  # noqa: BLE001 - any evaluator failure is non-fatal, structured
        # Classify the failure accurately WITHOUT changing routing: every branch below
        # still emits status=UNAVAILABLE / consistency_score=null and fails closed
        # (the Gate applies the deterministic fallback -> RETRY_SEMANTIC/RCA, never
        # ACCEPT_PASS). Only the failure_type LABEL is made truthful so an evaluator
        # whose model actually RESPONDED (but unusably) is no longer reported as
        # MODEL_UNAVAILABLE. All labels are drawn from the values already named in
        # semantic-evaluator-output-schema.json (no new failure types, no schema change).
        #
        #   ValueError                      -> SCHEMA_FAILURE      (evaluator-layer parse/schema
        #                                      failure: no JSON / schema-invalid artifact)
        #   subprocess.TimeoutExpired       -> TIMEOUT             (the CLI did not finish within
        #                                      the outer budget)
        #   RuntimeError "evaluator CLI exit 6|7: ..."
        #                                   -> MALFORMED_RESPONSE  (the model WAS reachable and
        #                                      responded, but produced no parseable JSON (6) or a
        #                                      non-substantive/incomplete turn (7) after the
        #                                      wrapper's bounded retries)
        #   any other RuntimeError / error  -> MODEL_UNAVAILABLE   (genuine binding/availability
        #                                      failure: SEMANTIC_EVAL_CLI unset, CLI not found,
        #                                      invocation failed, or a non-6/7 non-zero exit)
        #
        # The exit-code heuristic reads ONLY our own internally-generated message
        # ("evaluator CLI exit <rc>: ...", produced by invoke_llm from the wrapper's
        # bounded-retry exhaustion), so it is deterministic and introduces no new
        # dependency. The full detail (including the wrapper's own stderr tail, which
        # carries no credentials) is preserved in reasoning_summary for troubleshooting.
        import re as _re_cls
        import subprocess as _sp_cls
        _diag_class = None
        if isinstance(exc, ValueError):
            failure_type = "SCHEMA_FAILURE"
        elif isinstance(exc, _sp_cls.TimeoutExpired):
            failure_type = "TIMEOUT"
        else:
            _m = _re_cls.search(r"evaluator CLI exit (\d+)", str(exc))
            if _m and _m.group(1) in ("6", "7"):
                failure_type = "MALFORMED_RESPONSE"
            else:
                failure_type = "MODEL_UNAVAILABLE"
        # Clearer, auditable diagnostic distinction (same failure_type / same
        # fail-closed routing). The wrapper's bounded-retry messages (relayed verbatim
        # in `exc`) distinguish two MALFORMED_RESPONSE sub-cases that matter for
        # triage: a model turn that was INCOMPLETE (parseable JSON but no usable
        # dimension breakdown / missing the score-vs-sum audit trail) versus one that
        # was internally CONTRADICTORY (e.g. status=PASS with an unsupported mandatory
        # claim, SUPPORTED chain row with no evidence_refs, score != sum(dimensions)).
        # This reads ONLY our own wrapper-generated phrases (no new dependency) and
        # changes NO routing, NO threshold, and NO failure_type enum value — it only
        # annotates reasoning_summary so operators can tell "evaluator produced an
        # incomplete turn" from "evaluator produced a self-contradictory turn".
        if failure_type == "MALFORMED_RESPONSE":
            _msg = str(exc).lower()
            if "incomplete model response" in _msg or "no usable dimension breakdown" in _msg:
                _diag_class = "INCOMPLETE"
            elif ("inconsistent model response" in _msg
                  or "no evidence -> no semantic pass" in _msg
                  or "cannot reconcile" in _msg
                  or "also listed" in _msg):
                _diag_class = "CONTRADICTORY"
            elif "non-substantive model response" in _msg:
                _diag_class = "INCOMPLETE"
        _reason = f"evaluator invocation failed: {exc}"
        if _diag_class:
            _reason = f"[{_diag_class}] {_reason}"
        return _unavailable(iteration, analyzer_verdict, verification_status, raw_conf,
                            failure_type, _reason)


def main() -> int:
    ap = argparse.ArgumentParser(description="Semantic Evaluator runtime helper (V5.0).")
    ap.add_argument("--input", type=Path, required=True, help="Path to semantic-evaluator-input.json")
    ap.add_argument("--out", type=Path, required=True, help="Path to write results/semantic-evaluation.json")
    ap.add_argument("--pass-threshold", type=int, default=70)
    args = ap.parse_args()

    try:
        artifact = evaluate(args.input, args.pass_threshold)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"IO/parse error: {exc}", file=sys.stderr)
        return 2

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as fh:
        json.dump(artifact, fh, indent=2)
        fh.write("\n")
    print(f"=== SEMANTIC EVALUATOR: {artifact['status']} === -> {args.out}")
    if artifact["status"] == "UNAVAILABLE":
        print(f"  failure_type={artifact.get('failure_type')} (graceful; Gate applies deterministic fallback)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
