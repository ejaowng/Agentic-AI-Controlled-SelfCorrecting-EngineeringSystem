#!/usr/bin/env python3
"""
kiro_eval_wrapper.py — real-LLM backend for the Semantic Evaluator seam.

Bound via SEMANTIC_EVAL_CLI so semantic_evaluator.invoke_llm() can call a genuine
LLM (the model behind kiro-cli) to independently judge whether the analyzer's
reasoning connects the cited evidence to its conclusion.

Contract with semantic_evaluator.invoke_llm():
  * stdin  = the full evaluator prompt (versioned instructions + rubric + context),
             already assembled by _build_evaluator_prompt().
  * stdout = EXACTLY one JSON object conforming to semantic-evaluator-output-schema.json
             (the caller tolerates a ```json fence / surrounding prose and extracts
             the first balanced {...}).
  * exit 0 on success; non-zero (or no parseable JSON) -> caller degrades to a
            graceful UNAVAILABLE artifact (never a fabricated score).

Why a wrapper: `kiro-cli chat` takes the prompt as an ARG and emits conversational
text; this relays stdin -> arg, runs it headless with NO tools, and passes the
model's stdout straight through for the caller to parse.

Independence note: set SEMANTIC_EVAL_MODEL to a DIFFERENT model/family than the one
producing the analysis, so the semantic check is a genuine second opinion rather
than the same model agreeing with itself.

Config (environment):
  SEMANTIC_EVAL_MODEL     model id for `kiro-cli chat --model` (e.g. claude-haiku-5.5,
                          claude-sonnet-5.5, claude-opus-5). Default: claude-haiku-5.5.
  KIRO_CLI_BIN            path to kiro-cli (default: resolve 'kiro-cli' on PATH,
                          else /home/ericsson/.local/bin/kiro-cli).
  SEMANTIC_EVAL_TIMEOUT   per-call timeout seconds (default 180).
  SEMANTIC_EVAL_AGENT     optional --agent name (default: none; a plain chat).
"""
from __future__ import annotations
import os
import shutil
import subprocess
import sys
import tempfile


def _resolve_kiro() -> str | None:
    env = os.environ.get("KIRO_CLI_BIN", "").strip()
    if env and os.path.exists(env):
        return env
    found = shutil.which("kiro-cli")
    if found:
        return found
    for cand in ("/home/ericsson/.local/bin/kiro-cli", "/usr/bin/kiro-cli"):
        if os.path.exists(cand):
            return cand
    return None


def main() -> int:
    prompt = sys.stdin.read()
    if not prompt.strip():
        sys.stderr.write("kiro_eval_wrapper: empty prompt on stdin\n")
        return 2

    kiro = _resolve_kiro()
    if not kiro:
        sys.stderr.write("kiro_eval_wrapper: kiro-cli not found\n")
        return 3

    model = os.environ.get("SEMANTIC_EVAL_MODEL", "claude-haiku-5.5").strip() or "claude-haiku-5.5"
    try:
        timeout = int(os.environ.get("SEMANTIC_EVAL_TIMEOUT", "180"))
    except ValueError:
        timeout = 180

    # Headless, no tools (pure text judgment), explicit model.
    argv = [kiro, "chat", "--no-interactive", "--trust-tools="]
    agent = os.environ.get("SEMANTIC_EVAL_AGENT", "").strip()
    if agent:
        argv += ["--agent", agent]
    argv += ["--model", model]
    # A terse instruction wrapper so the model returns ONLY JSON; the detailed
    # rubric/context is the piped prompt itself, appended as the INPUT arg.
    guard = ("You are an INDEPENDENT semantic evaluator. Read the evaluation prompt below and "
             "return ONLY a single JSON object conforming to the described output schema. "
             "No prose, no markdown fences. Judge strictly whether the analyzer's cited evidence "
             "actually supports each claim and the final verdict; do not assume facts not evidenced.\n\n")
    full = guard + prompt

    # Bounded retry: a single kiro-cli turn occasionally emits no parseable JSON or
    # a non-substantive skeleton (model/TUI transient). Retry a few times before
    # degrading to UNAVAILABLE, so a transient turn does not throw away an otherwise
    # healthy evaluator. Each attempt still runs in an isolated neutral CWD.
    try:
        attempts = int(os.environ.get("SEMANTIC_EVAL_ATTEMPTS", "3"))
    except ValueError:
        attempts = 3
    attempts = max(1, min(attempts, 5))

    last_rc, last_msg = 6, "no JSON object in model output"
    for attempt in range(1, attempts + 1):
        normalized, rc, msg = _run_once(argv, full, timeout)
        if normalized is not None:
            sys.stdout.write(_json.dumps(normalized))
            return 0
        last_rc, last_msg = rc, msg
        sys.stderr.write(f"kiro_eval_wrapper: attempt {attempt}/{attempts} -> {msg}\n")
    sys.stderr.write(f"kiro_eval_wrapper: exhausted {attempts} attempts -> UNAVAILABLE\n")
    return last_rc


def _run_once(argv: list, full: str, timeout: int):
    """One kiro-cli invocation. Returns (normalized_dict|None, exit_code, message).

    normalized_dict is non-None only on a SUBSTANTIVE, parseable evaluation.
    """
    try:
        with tempfile.TemporaryDirectory(prefix="kiro_eval_") as neutral_cwd:
            env = dict(os.environ)
            env["KIRO_WORKSPACE"] = neutral_cwd
            try:
                proc = subprocess.run(
                    argv, input=full, capture_output=True, text=True,
                    timeout=timeout, cwd=neutral_cwd, env=env,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return None, 4, f"invocation failed: {exc}"
    except OSError:
        try:
            proc = subprocess.run(argv, input=full, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc2:
            return None, 4, f"invocation failed: {exc2}"

    if proc.returncode != 0:
        return None, (proc.returncode or 5), f"kiro-cli exit {proc.returncode}: {(proc.stderr or proc.stdout)[:200]}"

    # The model emits conversational/tool chrome around a final JSON verdict, and
    # its JSON uses a flat/loose layout. Extract the LAST balanced JSON object and
    # NORMALIZE it into the strict semantic-evaluator-output schema.
    raw = _strip_ansi(proc.stdout)
    model_obj = _last_json_object(raw)
    if model_obj is None:
        return None, 6, "no JSON object in model output"
    normalized = _normalize(model_obj)
    # Non-substantive / skeleton response guard: a JSON shell with NO real judgment
    # is a non-response, NOT a genuine INCONSISTENT verdict. Treat as transient.
    _dims = normalized.get("dimensions", {}) or {}
    _dim_sum = sum(int(v) for v in _dims.values())
    if (_dim_sum == 0
            and not normalized.get("logical_chain")
            and not normalized.get("unsupported_claims")
            and not normalized.get("missing_evidence")
            and not normalized.get("contradicting_evidence")
            and not (normalized.get("reasoning_summary") or "").strip()):
        return None, 7, "non-substantive model response (empty dimensions/chain/evidence/rationale)"
    # Incomplete-dimensions guard (W-dim): the model returned a NONZERO numeric
    # consistency_score but NO usable per-dimension breakdown (all eight dimensions
    # normalized to 0), so the score has no dimension audit trail to summarize and
    # the artifact can never satisfy the OUTPUT-gate invariant consistency_score ==
    # sum(dimensions). This is an INCOMPLETE model turn, not a genuine verdict and
    # not a value to reconcile — treat it as transient and retry within the existing
    # attempt budget (same loop/limit as the skeleton guard). We do NOT fabricate
    # dimensions or rewrite the score; on exhaustion the caller degrades to the
    # existing fail-closed UNAVAILABLE path.
    _score = model_obj.get("consistency_score")
    if isinstance(_score, (int, float)) and not isinstance(_score, bool) and int(_score) > 0 and _dim_sum == 0:
        return None, 7, ("incomplete model response (nonzero consistency_score "
                         f"{int(_score)} but no usable dimension breakdown)")

    # --- Stage-2 WP-B self-consistency guards (fail-closed, never manufacture a PASS) ---
    # These correct the confirmed normalizer inconsistencies by DETECTING them on
    # the normalized object and degrading to the existing fail-closed UNAVAILABLE
    # path (return None -> caller writes a structured UNAVAILABLE artifact). They
    # NEVER delete an unsupported claim, invent an evidence_ref, rewrite a score, or
    # alter substantive reasoning. They use ONLY existing structured fields
    # (dimensions, consistency_score, logical_chain.support/evidence_refs,
    # unsupported_claims.mandatory) — no free-text keyword matching, no
    # feature-specific rules. Feature-independent.
    _norm_score = normalized.get("consistency_score")

    # B1a — score vs dimension-total disagreement. The output schema makes
    # consistency_score == sum(dimensions) an authoritative invariant. When the
    # model supplied a score that disagrees with its own (normalized) dimension
    # breakdown, the artifact is internally inconsistent and cannot be faithfully
    # reconciled without overriding a model judgment -> fail closed (do NOT rewrite
    # the score; a bare dimension-sum would silently change the verdict).
    if isinstance(_norm_score, int) and _norm_score != _dim_sum:
        return None, 7, (f"inconsistent model response (consistency_score {_norm_score} "
                         f"!= sum of dimensions {_dim_sum}); cannot reconcile without "
                         "altering a model judgment")

    # B1b — derived PASS with an unsupported MANDATORY claim. "No evidence -> no
    # semantic PASS": if the normalizer derived status=PASS but the model itself
    # flagged any MANDATORY claim as unsupported, the PASS is self-contradictory.
    # Fail closed rather than silently dropping the unsupported claim to force a PASS.
    _mandatory_unsupported = any(
        (u.get("mandatory", True) is True)
        for u in (normalized.get("unsupported_claims") or [])
        if isinstance(u, dict)
    )
    if normalized.get("status") == "PASS" and _mandatory_unsupported:
        return None, 7, ("inconsistent model response (status=PASS but a mandatory "
                         "claim is listed unsupported); no evidence -> no semantic PASS")

    # B1c — contradictory logical-chain support vs evidence references. A chain row
    # marked SUPPORTED must cite >=1 evidence_ref (no evidence -> not supported); and
    # a claim listed unsupported must not simultaneously be marked SUPPORTED in the
    # chain. Either contradiction -> fail closed (do NOT invent evidence_refs).
    _unsupported_ids = {
        u.get("claim_id") for u in (normalized.get("unsupported_claims") or [])
        if isinstance(u, dict)
    }
    for _row in (normalized.get("logical_chain") or []):
        if not isinstance(_row, dict):
            continue
        _support = str(_row.get("support") or "").upper()
        _refs = _row.get("evidence_refs") or []
        if _support == "SUPPORTED" and not _refs:
            return None, 7, (f"inconsistent model response (logical_chain claim "
                             f"{_row.get('claim_id')} is SUPPORTED but cites no "
                             "evidence_refs); no evidence -> not supported")
        if _support == "SUPPORTED" and _row.get("claim_id") in _unsupported_ids:
            return None, 7, (f"inconsistent model response (logical_chain claim "
                             f"{_row.get('claim_id')} is SUPPORTED but also listed "
                             "in unsupported_claims)")

    return normalized, 0, "ok"


import json as _json
import re as _re


def _strip_ansi(s: str) -> str:
    return _re.sub(r"\x1b\[[0-9;]*m", "", s)


def _coerce_confidence(v) -> "float | None":
    """Coerce a model-supplied confidence into the schema's [0,1] range.

    Accepts: a 0-1 float (passed through), a 0-100 number (divided by 100), or a
    qualitative band string HIGH/MEDIUM/LOW/VERY HIGH/... Returns None when it
    cannot be parsed (never fabricates a value). Also tolerates strings like
    "HIGH (94%)" or "90%" by extracting the leading number when present.
    """
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        if f > 1.0:
            f = f / 100.0
        return min(max(f, 0.0), 1.0)
    if isinstance(v, str):
        s = v.strip().upper()
        # try a leading/any number first (e.g. "90", "0.9", "94%", "HIGH (94%)")
        mnum = _re.search(r"(\d+(?:\.\d+)?)", s)
        if mnum:
            f = float(mnum.group(1))
            if f > 1.0:
                f = f / 100.0
            return min(max(f, 0.0), 1.0)
        band = {
            "VERY HIGH": 0.95, "HIGH": 0.9, "MEDIUM-HIGH": 0.8, "MEDIUM": 0.7,
            "MODERATE": 0.7, "MEDIUM-LOW": 0.5, "LOW": 0.4, "VERY LOW": 0.2,
        }
        return band.get(s)
    return None


def _last_json_object(text: str):
    """Return the LAST balanced top-level {...} parsed as JSON, else None."""
    objs = []
    depth = 0
    start = -1
    in_str = False
    esc = False
    for i, c in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            if depth == 0:
                start = i
            depth += 1
        elif c == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    objs.append(text[start:i + 1])
    for cand in reversed(objs):
        try:
            return _json.loads(cand)
        except ValueError:
            continue
    return None


_DIM_KEYS = [
    "evidence_grounding", "causal_consistency", "objective_alignment",
    "expected_actual_consistency", "temporal_consistency",
    "configuration_consistency", "alternative_explanation", "unsupported_claim_penalty",
]


def _normalize_unsupported_claims(m: dict) -> list:
    """Reshape the model's `unsupported_claims` into the strict output-schema shape.

    Schema contract (semantic-evaluator-output-schema.json): each item is an object
    {claim_id:str, reason:str(min 10)[, mandatory:bool]} with NO additional properties.
    The model frequently emits an alternate-but-equivalent shape, e.g.
    {"claim": "...", "reason": "..."} or {"claim_id": "...", "claim": "<why>"}.

    Behaviour (mirrors the `logical_chain` reshape; does NOT invent judgments):
      * A non-list (or absent) value -> [] when there is also no missing_evidence
        signal, else a single explicit placeholder — PRESERVED from the prior
        behaviour so an empty/omitted field is not turned into a fabricated claim.
      * For each object item we PRESERVE an existing `claim_id`/`reason`, and map
        alternate fields ONLY when unambiguous: reason <- reason|detail|explanation
        |description, and as a last resort the free-text `claim` (which the model
        often uses to hold the "why"). claim_id <- claim_id|id, else a stable U<i>.
        Unknown keys are dropped so `additionalProperties:false` is satisfied.
      * We NEVER fabricate a reason: if an item yields no usable reason text, it is
        kept UNCHANGED (never silently dropped) so the existing schema validator
        rejects it and the evaluator fails closed (SCHEMA_FAILURE/UNAVAILABLE),
        rather than inventing text merely to pass validation.
      * A non-dict item is likewise passed through unchanged so validation catches it.
    """
    raw = m.get("unsupported_claims")
    if not isinstance(raw, list):
        return [] if not m.get("missing_evidence") else ["unspecified"]
    out = []
    for i, e in enumerate(raw):
        if not isinstance(e, dict):
            # Not an object: cannot preserve meaning -> keep as-is so the schema
            # validator rejects it (no silent drop, no fabrication).
            out.append(e)
            continue
        # Preserve an explicit reason; otherwise map an unambiguous alternate field,
        # falling back to the free-text `claim` the model often uses for the "why".
        reason = None
        for key in ("reason", "detail", "explanation", "description", "claim"):
            v = e.get(key)
            if isinstance(v, str) and v.strip():
                reason = v.strip()
                break
        if reason is None:
            # Cannot preserve the claim's meaning -> fail closed via the existing
            # schema mechanism; keep the original item untouched (never drop it).
            out.append(e)
            continue
        item = {
            "claim_id": str(e.get("claim_id") or e.get("id") or f"U{i + 1}"),
            "reason": reason,
        }
        if isinstance(e.get("mandatory"), bool):
            item["mandatory"] = e["mandatory"]
        out.append(item)
    return out


def _normalize(m: dict) -> dict:
    """Reshape the model's loose JSON into the strict output schema."""
    src_dims = m.get("dimensions") if isinstance(m.get("dimensions"), dict) else m
    dims = {}
    for k in _DIM_KEYS:
        v = src_dims.get(k)
        dims[k] = int(v) if isinstance(v, (int, float)) else 0
    score = m.get("consistency_score")
    if not isinstance(score, int):
        score = sum(dims.values())
    analyzer_verdict = m.get("analyzer_verdict") or "INCONCLUSIVE"
    verification_status = m.get("verification_status") or "INCONCLUSIVE"
    # iteration is a REQUIRED integer >= 1 in the output schema. The model often
    # omits it (it is the caller's bookkeeping, not a judgment), so a raw
    # pass-through of None would make an OTHERWISE-VALID evaluation schema-invalid
    # and wrongly degrade it to UNAVAILABLE. Coerce to a valid integer (default 1);
    # the downstream validator independently checks iteration-match against state.
    _it = m.get("iteration")
    try:
        iteration = int(_it)
        if iteration < 1:
            iteration = 1
    except (TypeError, ValueError):
        iteration = 1
    # Derive the semantic judgment DETERMINISTICALLY from the model's substantive
    # fields, NOT from the model's loose top-level `status` (which it frequently
    # emits as "PASS" even when its own semantic_verdict/score say the analysis is
    # inconsistent/shallow — that leak would let a shallow verdict be accepted).
    # Precedence: an explicit semantic_verdict wins; otherwise infer from score vs
    # the pass threshold / a HIGH hallucination signal.
    try:
        pass_threshold = int(os.environ.get("SEMANTIC_EVAL_PASS_THRESHOLD", "70"))
    except ValueError:
        pass_threshold = 70
    halluc = (m.get("hallucination_risk") or "").upper()
    sv_raw = (m.get("semantic_verdict") or "").upper()
    if sv_raw in ("CONSISTENT", "INCONSISTENT"):
        semantic_verdict = sv_raw
    else:
        semantic_verdict = "CONSISTENT" if (isinstance(score, int) and score >= pass_threshold
                                            and halluc != "HIGH") else "INCONSISTENT"
    # status is a FUNCTION of the judgment: PASS only when CONSISTENT, score meets
    # the threshold, and hallucination risk is not HIGH. Everything else -> CONTINUE
    # (routes to retry/RCA). The model's own `status` field is intentionally ignored.
    if (semantic_verdict == "CONSISTENT" and isinstance(score, int)
            and score >= pass_threshold and halluc != "HIGH"):
        status = "PASS"
    else:
        status = "CONTINUE"
    # raw_confidence MUST be in [0,1] per the output schema, but the model emits it
    # loosely: a 0-1 float, a 0-100 number (e.g. 90), or a band string
    # ("HIGH"/"MEDIUM"/"LOW"). Coerce ALL of these into [0,1] so a perfectly good
    # evaluation is not rejected by schema validation (and wrongly degraded to
    # UNAVAILABLE). This is a presentation normalization only; it never fabricates a
    # judgment — a missing/unparseable confidence stays None.
    raw_conf = _coerce_confidence(m.get("raw_confidence"))
    # semantic_adjusted_confidence = raw_confidence * consistency_score/100, also in
    # [0,1]; clamp defensively so rounding can never push it above 1.
    adj = (round(min(max(raw_conf * score / 100, 0.0), 1.0), 4)
           if (raw_conf is not None and isinstance(score, int)) else None)
    unsupported = _normalize_unsupported_claims(m)
    chain = m.get("logical_chain") if isinstance(m.get("logical_chain"), list) else []
    clean_chain = []
    for i, e in enumerate(chain):
        if not isinstance(e, dict):
            continue
        refs = e.get("evidence_refs")
        if not isinstance(refs, list):
            refs = [str(refs)] if refs else []
        clean_chain.append({
            "claim_id": str(e.get("claim_id") or f"C{i+1}"),
            "claim": str(e.get("claim") or ""),
            "mandatory": bool(e.get("mandatory", True)),
            "evidence_refs": [str(r) for r in refs],
            "support": str(e.get("support") or "SUPPORTED"),
        })
    chain = clean_chain
    model_id = os.environ.get("SEMANTIC_EVAL_MODEL", "claude-haiku-5.5")
    return {
        "status": status,
        "analyzer_verdict": analyzer_verdict,
        "verification_status": verification_status,
        "iteration": iteration,
        "consistency_score": score,
        "semantic_verdict": semantic_verdict,
        "hallucination_risk": m.get("hallucination_risk") or "UNKNOWN",
        "dimensions": dims,
        "logical_chain": chain,        "unsupported_claims": unsupported,
        "missing_evidence": m.get("missing_evidence_list") if isinstance(m.get("missing_evidence_list"), list) else [],
        "contradicting_evidence": m.get("contradicting_evidence_list") if isinstance(m.get("contradicting_evidence_list"), list) else [],
        "golden_references": [],
        "raw_confidence": raw_conf,
        "semantic_adjusted_confidence": adj,
        "reasoning_summary": m.get("rationale") or m.get("reasoning_summary") or "",
        "failure_type": None,
        "evaluator_version": {
            "evaluator_version": "1.0",
            "rubric_version": "v1",
            "prompt_version": "semantic-evaluator-v1",
            "model": model_id,
            "golden_dataset_version": "v1.0",
        },
        "notes": m.get("notes") or "LLM semantic evaluation via kiro-cli; normalized to schema by kiro_eval_wrapper.",
    }


if __name__ == "__main__":
    sys.exit(main())
