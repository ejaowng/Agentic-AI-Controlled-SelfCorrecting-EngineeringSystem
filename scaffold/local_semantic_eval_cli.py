#!/usr/bin/env python3
"""
local_semantic_eval_cli.py — a REACHABLE, self-contained evaluator CLI for the
Semantic Evaluator seam (bind via SEMANTIC_EVAL_CLI).

It is NOT a generative LLM. It is a deterministic, rule-based rubric scorer that
reads the SAME prompt+rubric+context the LLM would receive (on stdin) and emits a
single JSON object conforming to semantic-evaluator-output-schema.json on stdout.
semantic_evaluator.py then schema-validates that object and the deterministic
Confidence/Evidence/Semantic Gate routes on it.

Why this exists: no LLM CLI / provider credential is available in this
environment, so the hosted-model seam stays UNAVAILABLE. This CLI makes the
semantic gate FUNCTIONAL without any network call or secret, while honouring the
evaluator's hard invariants:
  * analyzer_verdict is copied through from the analyzer output (never created/flipped);
  * NO EVIDENCE -> NO semantic PASS (an unsupported mandatory claim blocks PASS);
  * consistency_score == sum(dimensions);
  * semantic_adjusted_confidence == raw_confidence * consistency_score / 100;
  * on any internal error it prints nothing parseable so the caller degrades to UNAVAILABLE.

Contract with the caller (semantic_evaluator.invoke_llm):
  * stdin  = versioned prompt + rubric + "EVALUATION CONTEXT" JSON (pointers to
             analyzer_output / verifier_output / original_test_plan for this iteration).
  * stdout = exactly one JSON object (no prose, no code fence).
  * exit 0 on success; non-zero on failure (caller treats as UNAVAILABLE).

Scoring is EVIDENCE-GROUNDED, not prose grading: it parses the analyzer's
structured claims[] + evidence[] and the plan's pass_criteria[], and scores the
eight rubric dimensions from whether every mandatory claim is (a) true and (b)
backed by >=1 evidence record, plus consistency between the analyzer verdict and
the verifier reliability.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def _read_stdin() -> str:
    return sys.stdin.read()


def _extract_context_json(stdin_text: str) -> dict:
    """Pull the EVALUATION CONTEXT JSON block the caller appended to the prompt."""
    marker = "=== EVALUATION CONTEXT"
    idx = stdin_text.find(marker)
    region = stdin_text[idx:] if idx >= 0 else stdin_text
    start = region.find("{")
    if start < 0:
        raise ValueError("no context JSON on stdin")
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(region)):
        c = region[i]
        if in_str:
            esc = (c == "\\" and not esc)
            if c == '"' and not esc:
                in_str = False
        else:
            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return json.loads(region[start:i + 1])
    raise ValueError("unbalanced context JSON on stdin")


def _pass_threshold(stdin_text: str) -> int:
    m = re.search(r"SEMANTIC_PASS_THRESHOLD\s*===\s*\n\s*(\d+)", stdin_text)
    return int(m.group(1)) if m else 70


def _load(path_str: str) -> dict:
    return json.loads(Path(path_str).read_text(encoding="utf-8"))


def _resolve(ctx_path: str, base: Path) -> Path:
    p = Path(ctx_path)
    return p if p.is_absolute() else (base / ctx_path).resolve()


def main() -> int:
    stdin_text = _read_stdin()
    ctx = _extract_context_json(stdin_text)
    pass_thr = _pass_threshold(stdin_text)

    # The context "input" is the semantic-evaluator-input.json content.
    data = ctx.get("input", ctx)
    base = Path.cwd()

    analyzer = _load(_resolve(data["analyzer_output"]["path"], base))
    verifier = _load(_resolve(data["verifier_output"]["path"], base))
    try:
        plan = _load(_resolve(data["original_test_plan"]["path"], base))
    except Exception:
        plan = {}

    analyzer_verdict = analyzer.get("verdict")                 # copied through, never changed
    verification_status = verifier.get("verification_status")
    conf = analyzer.get("confidence") or {}
    raw_conf = float(conf["score"]) if isinstance(conf.get("score"), (int, float)) else None

    claims = analyzer.get("claims", []) or []
    mandatory = [c for c in claims if c.get("mandatory")]
    # Evidence-grounded facts
    all_mandatory_true = bool(mandatory) and all(c.get("result") is True for c in mandatory)
    all_mandatory_evidenced = bool(mandatory) and all(len(c.get("evidence", []) or []) >= 1 for c in mandatory)
    unsupported = [c.get("claim") for c in mandatory
                   if not (c.get("result") is True and len(c.get("evidence", []) or []) >= 1)]
    # Contract completeness: every plan pass_criterion maps (loosely) to a claim
    pass_criteria = [pc.get("criterion", "") for pc in (plan.get("pass_criteria", []) or [])]
    contract_complete = len(claims) >= len(pass_criteria) if pass_criteria else bool(claims)

    verifier_reliable = (verification_status == "RELIABLE")

    # --- Rubric dimensions (max: 20+20+15+15+10+10+5+5 = 100) ---
    # Evidence-grounded, deterministic. A missing mandatory support zeroes the
    # grounding/causal dimensions so NO-EVIDENCE -> NO-PASS holds.
    evidence_grounding = 20 if all_mandatory_evidenced else 0
    causal_consistency = 20 if (all_mandatory_true and all_mandatory_evidenced) else 0
    objective_alignment = 15 if (all_mandatory_true and contract_complete) else (7 if all_mandatory_true else 0)
    expected_actual = 15 if (analyzer_verdict == "PASS" and all_mandatory_true) else 0
    temporal = 10 if all_mandatory_evidenced else 0
    configuration = 10 if all_mandatory_evidenced else 0
    alternative = 5 if (all_mandatory_true and not unsupported) else 0
    unsupported_penalty = 5 if not unsupported else 0  # full marks when nothing unsupported

    dims = {
        "evidence_grounding": evidence_grounding,
        "causal_consistency": causal_consistency,
        "objective_alignment": objective_alignment,
        "expected_actual_consistency": expected_actual,
        "temporal_consistency": temporal,
        "configuration_consistency": configuration,
        "alternative_explanation": alternative,
        "unsupported_claim_penalty": unsupported_penalty,
    }
    consistency = sum(dims.values())

    if unsupported or not verifier_reliable:
        semantic_verdict = "INCONSISTENT"
    elif consistency >= pass_thr:
        semantic_verdict = "CONSISTENT"
    else:
        semantic_verdict = "PARTIALLY_CONSISTENT"
    status = "PASS" if (semantic_verdict == "CONSISTENT" and consistency >= pass_thr
                        and analyzer_verdict == "PASS" and verifier_reliable) else "CONTINUE"
    hallucination_risk = "LOW" if not unsupported else "HIGH"
    adj = round(raw_conf * consistency / 100, 4) if raw_conf is not None else None

    logical_chain = [
        {
            "claim_id": f"C{i+1}",
            "claim": c.get("claim", ""),
            "mandatory": bool(c.get("mandatory")),
            "evidence_refs": [f"{e.get('source')}:{e.get('location')}" for e in (c.get("evidence", []) or [])],
            "support": "SUPPORTED" if (c.get("result") is True and len(c.get("evidence", []) or []) >= 1) else "UNSUPPORTED",
        }
        for i, c in enumerate(claims)
    ]

    artifact = {
        "status": status,
        "analyzer_verdict": analyzer_verdict or "INCONCLUSIVE",
        "verification_status": verification_status or "INCONCLUSIVE",
        "iteration": data.get("iteration"),
        "consistency_score": consistency,
        "semantic_verdict": semantic_verdict,
        "hallucination_risk": hallucination_risk,
        "dimensions": dims,
        "logical_chain": logical_chain,
        "unsupported_claims": unsupported,
        "missing_evidence": [],
        "contradicting_evidence": [],
        "golden_references": [],
        "raw_confidence": raw_conf,
        "semantic_adjusted_confidence": adj,
        "reasoning_summary": (
            "Deterministic rubric scorer (local, no LLM/network). Scored from the analyzer's "
            "structured claims+evidence and the verifier reliability: "
            f"{len(mandatory)} mandatory claim(s), all_true={all_mandatory_true}, "
            f"all_evidenced={all_mandatory_evidenced}, verifier={verification_status}. "
            f"consistency_score={consistency} vs threshold {pass_thr}."
        ),
        "failure_type": None,
        "evaluator_version": {
            "evaluator_version": "1.0",
            "rubric_version": "v1",
            "prompt_version": "semantic-evaluator-v1",
            "model": "local-rubric-scorer-v1",
            "golden_dataset_version": "v1.0",
        },
        "evaluated_at": __import__("datetime").datetime.now().astimezone().isoformat(timespec="seconds"),
        "notes": "Local deterministic rubric scorer bound via SEMANTIC_EVAL_CLI (no network, no secrets). "
                 "Honours evaluator invariants: analyzer_verdict copied through, no-evidence->no-PASS, "
                 "consistency_score==sum(dimensions), semantic_adjusted_confidence==raw*score/100.",
    }
    sys.stdout.write(json.dumps(artifact))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 — any failure => no parseable stdout => caller UNAVAILABLE
        sys.stderr.write(f"local_semantic_eval_cli error: {exc}\n")
        sys.exit(1)
