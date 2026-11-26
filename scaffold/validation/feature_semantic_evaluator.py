#!/usr/bin/env python3
"""
Feature Author Semantic Evaluator — the INDEPENDENT second-opinion half of the
feature.md gate (the authoring analogue of semantic_evaluator.py for the analyzer).

Role
----
The deterministic feature-author gate (validate_feature_author.py) proves a quote
EXISTS in the deck (substring grounding). It cannot prove the quote was
INTERPRETED correctly — a real quote can still be misread. This evaluator asks an
INDEPENDENT model (a different family than the author) one question:

    "Is every claim in feature.md FAITHFUL to the source feature document —
     adding no requirement absent from the source, contradicting nothing in it,
     dropping no stated requirement, and misreading no quoted fact?"

FEATURE-INDEPENDENT by construction
-----------------------------------
This file contains NO feature-specific vocabulary, MO names, or expected values.
Its only inputs are (a) the extracted deck text and (b) the generated feature.md.
It judges the relationship between whatever pair it is given, so the SAME code
serves hundreds of features with no edits. The prompt likewise names no feature.

Binding + graceful failure (same contract as semantic_evaluator.py)
-------------------------------------------------------------------
  SEMANTIC_EVAL_CLI     the CLI to invoke (prompt on stdin, ONE JSON object on
                        stdout). Unset -> graceful UNAVAILABLE.
  SEMANTIC_EVAL_MODEL   independent model id (MUST differ from the author model).
  SEMANTIC_EVAL_TIMEOUT per-call timeout seconds (default 180).
On any failure (unbound / not found / timeout / non-zero exit / malformed /
schema-invalid) this emits a well-formed UNAVAILABLE artifact — it NEVER crashes
the workflow and NEVER fabricates a judgment. The gate treats UNAVAILABLE as
non-blocking; only the deterministic checks are authoritative.

Usage
-----
  python3 feature_semantic_evaluator.py --deck-file <extracted_deck.txt> \
      --feature-md <feature.md> --out <feature-semantic-evaluation.json>

(The gate normally calls evaluate_texts() in-process; the CLI is for standalone
runs / debugging.)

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
OUTPUT_SCHEMA = HERE / "feature-semantic-evaluator-output-schema.json"
PROMPT_VERSION = "feature-semantic-v1"


def text_sha256(text: str) -> str:
    """SHA-256 (hex) of the EXACT text, used for deterministic input binding.

    A single definition so the evaluator (which stamps the artifact) and any
    downstream deterministic reuse gate (the FSM FEATURE_AUTHORING transition)
    compute the hash the SAME way over the SAME bytes."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _unavailable(failure_type: str, reason: str) -> dict:
    """Well-formed UNAVAILABLE artifact — no fabricated judgment."""
    return {
        "status": "UNAVAILABLE",
        "semantic_verdict": "NOT_EVALUATED",
        "confidence": None,
        "section_findings": [],
        "unsupported_claims": [],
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
# Prompt (feature-independent — names no feature, MO, or expected value).
# --------------------------------------------------------------------------- #
def _build_prompt(deck_text: str, feature_md: str) -> str:
    return (
        "You are an INDEPENDENT reviewer. You are given a SOURCE feature document "
        "and a generated Markdown summary (feature.md) derived from it. Judge, "
        "section by section, whether feature.md is FAITHFUL to the SOURCE.\n\n"
        "A faithful feature.md:\n"
        "  - adds NO requirement, value, or step that is absent from the SOURCE;\n"
        "  - CONTRADICTS nothing stated in the SOURCE;\n"
        "  - DROPS no requirement the SOURCE states;\n"
        "  - does NOT MISINTERPRET a quoted fact (a phrase may be copied verbatim "
        "yet used to mean something the SOURCE does not support).\n\n"
        "Be strict about misinterpretation: a claim can quote the SOURCE correctly "
        "and still be UNSUPPORTED or CONTRADICTED if the surrounding meaning is wrong.\n\n"
        "Return ONLY one JSON object, no prose, no code fences, with these fields:\n"
        '{\n'
        '  \"semantic_verdict\": \"CONSISTENT\"|\"UNSUPPORTED\"|\"CONTRADICTED\",\n'
        '  \"confidence\": 0.0-1.0,\n'
        '  \"section_findings\": [ {\"section\": \"<heading>\", '
        '\"support\": \"SUPPORTED\"|\"UNSUPPORTED\"|\"CONTRADICTED\", '
        '\"rationale\": \"...\", \"deck_reference\": \"...\"} ],\n'
        '  \"unsupported_claims\": [\"...\"],\n'
        '  \"contradictions\": [\"...\"],\n'
        '  \"reasoning_summary\": \"...\"\n'
        '}\n'
        "Overall semantic_verdict rules: CONTRADICTED if ANY section is CONTRADICTED; "
        "else UNSUPPORTED if ANY section is UNSUPPORTED; else CONSISTENT.\n\n"
        "=== SOURCE FEATURE DOCUMENT (verbatim) ===\n"
        f"{deck_text}\n\n"
        "=== GENERATED feature.md ===\n"
        f"{feature_md}\n"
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
    depth = in_str = esc = 0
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
    findings = []
    for f in (m.get("section_findings") or []):
        if not isinstance(f, dict):
            continue
        findings.append({
            "section": str(f.get("section") or "unspecified"),
            "support": str(f.get("support") or "SUPPORTED").upper(),
            "rationale": str(f.get("rationale") or "")[:500] or "(none)",
            **({"deck_reference": str(f.get("deck_reference"))} if f.get("deck_reference") else {}),
        })
    # Derive overall verdict from findings if the model omitted/!matches it.
    supports = {f["support"] for f in findings}
    if "CONTRADICTED" in supports:
        derived = "CONTRADICTED"
    elif "UNSUPPORTED" in supports:
        derived = "UNSUPPORTED"
    else:
        derived = "CONSISTENT"
    verdict = str(m.get("semantic_verdict") or derived).upper()
    if verdict not in ("CONSISTENT", "UNSUPPORTED", "CONTRADICTED"):
        verdict = derived
    conf = m.get("confidence")
    conf = float(conf) if isinstance(conf, (int, float)) else None
    if conf is not None:
        conf = max(0.0, min(1.0, conf))
    return {
        "status": "EVALUATED",
        "semantic_verdict": verdict,
        "confidence": conf,
        "section_findings": findings,
        "unsupported_claims": [str(x) for x in (m.get("unsupported_claims") or []) if x],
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
        required = ["status", "semantic_verdict", "confidence", "section_findings"]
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

    # Resolve a candidate mission.env: MISSION_DIR, else CWD, else nearest
    # ancestor of this file that contains a mission.env.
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
        # Expand the few shell refs mission.env uses so the CLI path resolves.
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


def evaluate_texts(deck_text: str, feature_md: str) -> dict:
    """Evaluate a (deck, feature.md) pair. Returns an EVALUATED or graceful
    UNAVAILABLE artifact — never raises for an evaluator failure.

    The returned artifact is STAMPED with feature_md_sha256 + source_text_sha256
    computed over the EXACT texts passed here, so a downstream deterministic gate
    can reuse the verdict ONLY when it provably matches the current inputs."""
    if not (deck_text or "").strip() or not (feature_md or "").strip():
        # Empty inputs: do NOT stamp a binding (nothing valid to bind to) ->
        # downstream will treat it as unbound and fall back (never reuse).
        return _unavailable("MALFORMED_OUTPUT", "empty deck or feature.md text")
    # Hashes of the EXACT texts evaluated (constraint: correspond to what the
    # model judged, never a separately reconstructed input).
    fmd_hash = text_sha256(feature_md)
    src_hash = text_sha256(deck_text)
    try:
        artifact = _invoke(_build_prompt(deck_text, feature_md))
        _validate(artifact)
        artifact["feature_md_sha256"] = fmd_hash
        artifact["source_text_sha256"] = src_hash
        return artifact
    except subprocess.TimeoutExpired as exc:
        art = _unavailable("TIMEOUT", f"evaluator timed out: {exc}")
        art["feature_md_sha256"] = fmd_hash
        art["source_text_sha256"] = src_hash
        return art
    except Exception as exc:  # noqa: BLE001 - any failure -> graceful UNAVAILABLE
        art = _unavailable("MODEL_UNAVAILABLE", f"evaluator invocation failed: {exc}")
        art["feature_md_sha256"] = fmd_hash
        art["source_text_sha256"] = src_hash
        return art


def main() -> int:
    ap = argparse.ArgumentParser(description="Feature Author semantic evaluator (independent second opinion).")
    ap.add_argument("--deck-file", type=Path, required=True, help="Extracted deck text file.")
    ap.add_argument("--feature-md", type=Path, required=True, help="feature.md to judge.")
    ap.add_argument("--out", type=Path, required=True, help="Where to write the evaluation artifact.")
    args = ap.parse_args()
    try:
        deck = args.deck_file.read_text(encoding="utf-8", errors="replace")
        fmd = args.feature_md.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"IO error: {exc}", file=sys.stderr)
        return 2
    artifact = evaluate_texts(deck, fmd)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(artifact, indent=2) + "\n", encoding="utf-8")
    print(f"=== FEATURE SEMANTIC EVALUATOR: {artifact['status']} / {artifact['semantic_verdict']} === -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
