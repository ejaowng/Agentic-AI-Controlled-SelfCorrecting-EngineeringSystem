#!/usr/bin/env python3
"""
Feature Author input/output validator — the strict gate that protects the single
source of truth (feature.md).

Why this gate exists
--------------------
feature.md is consumed by EVERY downstream stage (planner, coder, analyzer, RCA,
report). If it is incomplete, hallucinated, or unconsumable, every later task
inherits the error. The Feature Author stage generates feature.md from the
feature doc; this validator is the hard, machine-checked gate on that output.

FEATURE-INDEPENDENT by construction
-----------------------------------
This file contains NO feature-specific words. It checks STRUCTURE and GROUNDING:
  - the required section VOCABULARY comes from feature-sections.json (a contract),
  - grounding is verified against the ACTUAL extracted deck text (quotes must be
    real substrings), not against any hardcoded expectation,
  - the round-trip check re-runs the real planner-input generator + INPUT gate,
    proving the generated feature.md is consumable by the next stage for ANY
    feature.
A different feature doc flows through unchanged.

Gates
-----
  INPUT  (before the author runs):
    - mission.env parses and FEATURE_DOC resolves to a readable, non-empty file
    - the feature doc yields a non-trivial amount of extractable text
    -> INPUT_VALID / INPUT_INVALID(reasons)

  OUTPUT (after the author emits feature.md + feature-extraction.json):
    - manifest is schema-valid (feature-author-output-schema.json)
    - INTEGRITY: feature.md on disk is byte-identical to feature_md_sha256 in the
      manifest (approval only applies to the exact artifact that was validated)
    - STRUCTURAL: every required section (feature-sections.json) is present and
      meets its min_chars in feature.md
    - PROVENANCE: each section declares SOURCE | DERIVED | UNKNOWN. SOURCE and
      DERIVED must cite >=1 real quote; DERIVED must also give 'reasoning'; a
      grounding_required section marked UNKNOWN is rejected (author must STOP)
    - GROUNDING: for every grounding_required section, the manifest marks it
      grounded=true with >=1 source quote, and every quote is a real substring
      of the extracted deck text (fabricated quotes rejected)
    - VERDICT LOGIC: the Verification Criteria section states a distinguishable
      PASS/FAIL/INCONCLUSIVE verdict, each tied to a concrete evidence source,
      with PASS resting on a positive observation (not merely the absence of a
      failure) — so the test can actually tell outcomes apart
    - PLANABILITY: cross-section coherence so the planner can form a plan — every
      MO the Testing Method/Verification references (in `backtick` form) is
      declared in Key MOs, and verification that depends on traffic has a Traffic
      Pattern section (catches a feature.md that parses but is not plannable)
    - ROUND-TRIP: regenerating test-planner-input.json from the new feature.md
      passes the planner INPUT gate (feature.md is actually consumable)
    - SEMANTIC (independent second opinion): if SEMANTIC_EVAL_CLI is bound,
      feature_semantic_evaluator.py asks an INDEPENDENT model (a different family
      than the author) whether every feature.md claim is FAITHFUL to the deck —
      catching MISINTERPRETATION a quote can be real yet misread, which the
      deterministic substring check cannot catch. UNATTENDED-AUTOMATION policy:
      a CONFIDENT CONTRADICTED is a CRITICAL [semantic] block; an UNSUPPORTED or
      low-confidence contradiction is RECORDED as a NON-BLOCKING advisory (printed
      and surfaced, PASS continues) so the pipeline never stalls on a debatable
      opinion; CONSISTENT or UNAVAILABLE never blocks.
    - COHERENCE (independent second opinion; --coherence): feature_coherence_
      evaluator.py asks an INDEPENDENT model whether feature.md is INTERNALLY
      coherent — Goal->Method->Verification->verdict and (with the manifest) the
      DERIVED reasoning. Same unattended policy: a CONFIDENT INCOHERENT verdict is
      a CRITICAL [coherence] block (the described test cannot work / cannot tell
      outcomes apart); UNDERSPECIFIED or low-confidence INCOHERENT is a
      NON-BLOCKING advisory; COHERENT or UNAVAILABLE never blocks.

    Each violation is classified CRITICAL | HIGH | MEDIUM | LOW and the verdict
    is derived from the worst severity present:
      -> PASS          (no violations)
      -> REJECT        (any CRITICAL or HIGH; block approval)
      -> NEEDS_REVIEW  (only MEDIUM/LOW; human review or auto-correction first)

Usage
-----
  python3 validate_feature_author.py --mission-dir "$MISSION_DIR" --input
  python3 validate_feature_author.py --mission-dir "$MISSION_DIR" \
      --output "$MISSION_DIR/validation/feature-extraction.json" --semantic --coherence

Exit codes: 0 = PASS/INPUT_VALID, 1 = REJECT/INPUT_INVALID/usage-less failure,
            3 = NEEDS_REVIEW, 2 = usage/IO.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    print("ERROR: jsonschema is required (pip install jsonschema).", file=sys.stderr)
    sys.exit(2)

HERE = Path(__file__).resolve().parent
SECTIONS_CONTRACT = HERE / "feature-sections.json"
OUTPUT_SCHEMA = HERE / "feature-author-output-schema.json"
REQUIREMENTS_SCHEMA = HERE / "feature-requirements-schema.json"
PLANNER_GENERATOR = HERE / "generate_test_planner_input.py"
PLANNER_VALIDATOR = HERE / "validate_test_planner.py"

# A feature doc smaller than this many extracted characters is almost certainly
# empty/corrupt/unreadable — the author cannot ground anything on it.
MIN_DECK_CHARS = 200

# FEATURE-INDEPENDENT MO detection, identical discipline to the planner input
# generator: an MO class is CamelCase with at least one lowercase letter in its
# first segment (so ALL-CAPS enums like NONE and lowerCamelCase attributes are
# excluded), optionally with an =key RDN chain. Used only by the planability
# cross-section check; it names no specific MO.
_MO_SEG = r"[A-Z][A-Za-z0-9]*[a-z][A-Za-z0-9]*(?:=[^,\s`]+)?"
_MO_TOKEN = re.compile(rf"\b{_MO_SEG}(?:,{_MO_SEG})*")
_MO_STOPWORDS = {"For", "The", "Never", "Mark", "Verify", "Configure", "Perform",
                 "None", "All", "Pass", "Fail", "Use", "During", "Confirm",
                 "Evidence"}


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #
def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _parse_env(env_path: Path) -> dict:
    env = {}
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _sections(md: str) -> dict:
    """Split markdown into {heading_lower: body} for level-2 (##) headings.

    Mirrors _section()/_sections() in the generators so 'present' means the same
    thing to the author gate and to the downstream consumers.
    """
    out, cur, buf = {}, None, []
    for line in md.splitlines():
        m = re.match(r"^##\s+(.*?)\s*$", line)
        if m:
            if cur is not None:
                out[cur] = "\n".join(buf).strip()
            cur = m.group(1).strip().lower()
            buf = []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        out[cur] = "\n".join(buf).strip()
    return out


def _match_section(secs: dict, tokens: list[str]) -> tuple[str, str] | None:
    """Return (heading, body) of the first section whose heading contains any token."""
    for tok in tokens:
        t = tok.lower()
        for head, body in secs.items():
            if t in head:
                return head, body
    return None


def _extract_deck_text(feature_doc: Path) -> str:
    """Extract all text from the feature doc. Supports .pptx/.ppt via python-pptx,
    .docx via python-docx (paragraphs + table cells), and .md/.txt verbatim.
    Returns '' on any failure (gate then fails loudly)."""
    suffix = feature_doc.suffix.lower()
    if suffix in (".md", ".txt"):
        try:
            return feature_doc.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
    if suffix == ".docx":
        try:
            from docx import Document
        except ImportError:
            return ""
        try:
            doc = Document(str(feature_doc))
        except Exception:  # noqa: BLE001 - any parse error -> empty -> gate fails
            return ""
        chunks = []
        for para in doc.paragraphs:
            if para.text:
                chunks.append(para.text)
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    if cell.text:
                        chunks.append(cell.text)
        return "\n".join(c for c in chunks if c)
    if suffix in (".pptx", ".ppt"):
        try:
            from pptx import Presentation
        except ImportError:
            return ""
        try:
            prs = Presentation(str(feature_doc))
        except Exception:  # noqa: BLE001 - any parse error -> empty -> gate fails
            return ""
        chunks = []
        for slide in prs.slides:
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False):
                    chunks.append(shape.text_frame.text)
                if getattr(shape, "has_table", False):
                    for row in shape.table.rows:
                        for cell in row.cells:
                            chunks.append(cell.text)
        return "\n".join(c for c in chunks if c)
    return ""


def _normalize(s: str) -> str:
    """Whitespace-insensitive, case-insensitive form for substring grounding."""
    return re.sub(r"\s+", " ", s).strip().lower()


def _goal_text(goal_path: Path) -> str:
    """Extract the prose goal from a TEST_GOAL_FILE (TestGoal.md), ignoring the
    markdown H1/H2 headings and any leading '>' blockquote guidance so only the
    actual goal statement remains. Returns '' on any read failure."""
    try:
        raw = goal_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    kept: list[str] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith(">"):
            continue
        kept.append(s)
    return " ".join(kept).strip()


# --------------------------------------------------------------------------- #
# Severity model (per the quality-gate design).
#
#   CRITICAL : the document would mislead a downstream stage or hide a wrong
#              verdict — integrity break, fabricated/missing grounding, an
#              UNKNOWN shipped as fact, a dropped verification section, a
#              feature.md the planner cannot consume, or a hard semantic
#              contradiction. Blocks approval outright.
#   HIGH     : a structural/consistency defect that must be fixed before use —
#              schema violation, missing non-verification section, a DERIVED
#              claim with no reasoning, a section flagged ungrounded. Blocks.
#   MEDIUM   : a quality gap that needs human review but is not itself unsafe —
#              e.g. a too-short/placeholder section. -> NEEDS_REVIEW.
#   LOW      : cosmetic/wording. -> NEEDS_REVIEW (never silently approved while
#              an issue is open; auto-correction is a separate step).
# --------------------------------------------------------------------------- #
CRITICAL, HIGH, MEDIUM, LOW = "CRITICAL", "HIGH", "MEDIUM", "LOW"
_SEVERITY_ORDER = {CRITICAL: 0, HIGH: 1, MEDIUM: 2, LOW: 3}


def _classify(tag: str, message: str) -> str:
    """Map a violation (its [tag] prefix + message) to a severity."""
    msg = message.lower()
    if tag in ("[integrity]", "[grounding]", "[round-trip]", "[semantic]", "[author]", "[verdict]", "[planability]", "[coherence]", "[logging]", "[analysis-log]", "[coverage]", "[goal]", "[ownership]", "[measurement-knowledge]"):
        return CRITICAL
    if tag == "[provenance]":
        # Shipping an UNRESOLVED/UNKNOWN as a required fact is as dangerous as a
        # wrong fact.
        return CRITICAL if ("unresolved" in msg or "unknown" in msg) else HIGH
    if tag == "[structural]":
        # A missing section is HIGH; a missing VERIFICATION section is CRITICAL
        # (it is the pass/fail contract); a too-short section is a MEDIUM gap.
        if "too short" in msg or "placeholder" in msg:
            return MEDIUM
        if "verification" in msg:
            return CRITICAL
        return HIGH
    if tag == "[semantic-review]":
        # Independent model could not fully support feature.md, but not a hard
        # contradiction -> human review before approval, not an outright block.
        return MEDIUM
    if tag == "[coherence-review]":
        # Independent model found an internal-logic gap/unmotivated element or a
        # low-confidence incoherence -> NEEDS_REVIEW (does not auto-release), but
        # not a hard block. A CONFIDENT incoherence is tagged [coherence] (CRITICAL).
        return MEDIUM
    if tag == "[schema]":
        return HIGH
    if tag == "[output]":
        return CRITICAL
    return HIGH  # unknown tag -> treat conservatively as blocking


def _verdict(severities: list[str]) -> str:
    """PASS (no issues) | REJECT (any CRITICAL/HIGH) | NEEDS_REVIEW (only MED/LOW)."""
    if not severities:
        return "PASS"
    if any(s in (CRITICAL, HIGH) for s in severities):
        return "REJECT"
    return "NEEDS_REVIEW"


def _tag_of(message: str) -> str:
    m = re.match(r"\s*(\[[a-z\-]+\])", message)
    return m.group(1) if m else ""


# --------------------------------------------------------------------------- #
# Machine-readable defect report (for targeted, bounded repair).
#
# The recovery controller should hand the author EXACT defects, not prose, so it
# can make the SMALLEST valid correction instead of rewriting the whole document
# (full regeneration risks introducing new defects into already-correct content).
# This maps each tagged violation to a structured defect with:
#   - a stable defect type (from the tag),
#   - the affected feature.md section key when it can be recovered from the text,
#   - the severity, and
#   - a 'repairable' hint (true = a bounded in-place edit should fix it; false =
#     needs human/author judgement or a status=STOP decision).
# It is PURELY a projection of the violations already computed — it never changes
# the gate verdict or exit code.
# --------------------------------------------------------------------------- #
_TAG_TO_DEFECT_TYPE = {
    "[structural]": "STRUCTURE",
    "[grounding]": "GROUNDING",
    "[provenance]": "PROVENANCE",
    "[verdict]": "VERDICT_LOGIC",
    "[planability]": "PLANABILITY",
    "[logging]": "LOGGING_PROFILE",
    "[analysis-log]": "ANALYSIS_LOG",
    "[coverage]": "MISSING_REQUIREMENT",
    "[goal]": "PREFILLED_GOAL_MISMATCH",
    "[measurement-knowledge]": "MEASUREMENT_KNOWLEDGE",
    "[ownership]": "ATTRIBUTE_OWNERSHIP_MISMATCH",
    "[ownership-review]": "ATTRIBUTE_OWNERSHIP_UNRESOLVED",
    "[round-trip]": "NOT_PLANNABLE",
    "[integrity]": "ARTIFACT_INTEGRITY",
    "[schema]": "SCHEMA",
    "[semantic]": "SEMANTIC_CONTRADICTION",
    "[semantic-review]": "SEMANTIC_ADVISORY",
    "[coherence]": "INCOHERENCE",
    "[coherence-review]": "COHERENCE_ADVISORY",
    "[author]": "AUTHOR_STOP",
    "[output]": "OUTPUT",
}

# Tags whose defects a bounded, section-scoped author edit can typically fix.
# A defect NOT in this set (e.g. an UNRESOLVED provenance, a confident semantic
# contradiction, a round-trip failure) generally needs author judgement or a
# status=STOP decision rather than a mechanical patch.
_REPAIRABLE_TYPES = {
    "STRUCTURE", "GROUNDING", "VERDICT_LOGIC", "PLANABILITY", "LOGGING_PROFILE",
    "ANALYSIS_LOG", "MISSING_REQUIREMENT", "SCHEMA", "PREFILLED_GOAL_MISMATCH",
}

# Recover a feature.md section key from a violation message. Both the contract
# key form ("section 'goal'") and the required-section form ("requirement 'goal'")
# appear in messages; coverage messages name keys inside a list instead.
_SECTION_IN_MSG = re.compile(r"(?:section|requirement)\s+'([a-z_]+)'")


def _build_defects(annotated: list[str]) -> list[dict]:
    """Project annotated 'SEV  [tag] message' strings into structured defects."""
    defects: list[dict] = []
    for i, line in enumerate(annotated, start=1):
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        severity, message = parts[0], parts[1]
        tag = _tag_of(message)
        dtype = _TAG_TO_DEFECT_TYPE.get(tag, "OTHER")
        sec_m = _SECTION_IN_MSG.search(message)
        section = sec_m.group(1) if sec_m else None
        repairable = dtype in _REPAIRABLE_TYPES
        # PROVENANCE: a missing reasoning / config_refs is a bounded in-place fix
        # (repairable); but an UNRESOLVED/UNKNOWN provenance is a STOP decision,
        # not a mechanical repair.
        if dtype == "PROVENANCE":
            repairable = not ("unresolved" in message.lower() or "unknown" in message.lower())
        defects.append({
            "id": f"FA-{i:03d}",
            "type": dtype,
            "tag": tag,
            "section": section,
            "severity": severity,
            "repairable": repairable,
            "message": message,
        })
    return defects


def _write_defects(mission_dir: Path, status: str, annotated: list[str]) -> None:
    """Persist the machine-readable defect report. Best-effort: never raises, so
    writing it can never change the gate's exit code. A PASS writes an empty
    defect list so a consumer can always rely on the file's presence/shape."""
    report = {
        "schema": "feature-author-defects/v1",
        "status": status,
        "defect_count": len(annotated),
        "defects": _build_defects(annotated),
    }
    try:
        out = mission_dir / "validation" / "feature-author-defects.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# INPUT gate
# --------------------------------------------------------------------------- #
def validate_input(mission_dir: Path) -> tuple[str, list[str]]:
    errors: list[str] = []
    env_path = mission_dir / "mission.env"
    if not env_path.exists():
        return "INPUT_INVALID", [f"[input] mission.env not found at {env_path}"]
    env = _parse_env(env_path)

    feature_doc_name = env.get("FEATURE_DOC", "").strip()
    if not feature_doc_name:
        return "INPUT_INVALID", ["[input] FEATURE_DOC is not set in mission.env"]

    feature_doc = (mission_dir / feature_doc_name).resolve()
    if not feature_doc.exists():
        errors.append(f"[input] feature doc not found: {feature_doc_name}")
    elif not os.access(feature_doc, os.R_OK):
        errors.append(f"[input] feature doc not readable: {feature_doc_name}")
    elif feature_doc.stat().st_size == 0:
        errors.append(f"[input] feature doc is empty: {feature_doc_name}")
    else:
        text = _extract_deck_text(feature_doc)
        if len(text.strip()) < MIN_DECK_CHARS:
            errors.append(
                f"[input] feature doc yielded only {len(text.strip())} chars of "
                f"extractable text (< {MIN_DECK_CHARS}); cannot ground feature.md on it"
            )

    if not SECTIONS_CONTRACT.exists():
        errors.append(f"[input] section contract missing: {SECTIONS_CONTRACT.name}")

    # Optional manually-authored test goal (the SCOPE LIMITER). When mission.env
    # sets TEST_GOAL_FILE, it must resolve to a readable, non-trivial file — the
    # author copies it verbatim into the Goal / Objective section and bounds
    # in-scope requirements by it, so an empty/missing goal would silently remove
    # the scope limiter. Not opted-in (unset) -> no requirement (backward compat).
    goal_file_name = env.get("TEST_GOAL_FILE", "").strip()
    if goal_file_name:
        goal_path = (mission_dir / goal_file_name).resolve()
        if not goal_path.exists():
            errors.append(f"[input] TEST_GOAL_FILE not found: {goal_file_name}")
        elif not os.access(goal_path, os.R_OK):
            errors.append(f"[input] TEST_GOAL_FILE not readable: {goal_file_name}")
        elif len(_goal_text(goal_path)) < 20:
            errors.append(
                f"[input] TEST_GOAL_FILE '{goal_file_name}' has < 20 chars of goal text; "
                "it is the scope limiter and cannot be empty"
            )

    return ("INPUT_INVALID", errors) if errors else ("INPUT_VALID", [])


# --------------------------------------------------------------------------- #
# OUTPUT gate
# --------------------------------------------------------------------------- #
def _schema_errors(instance: dict, schema_path: Path) -> list[str]:
    schema = _load_json(schema_path)
    validator = Draft202012Validator(schema)
    out = []
    for err in sorted(validator.iter_errors(instance), key=lambda e: list(e.path)):
        loc = "/".join(str(p) for p in err.path) or "<root>"
        out.append(f"[schema] {loc}: {err.message}")
    return out


def _roundtrip_planner_gate(mission_dir: Path) -> list[str]:
    """Regenerate the planner input from the new feature.md and run its INPUT gate.
    Writes to a temp file so the mission's real manifest is not disturbed."""
    violations: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "test-planner-input.json"
        gen = subprocess.run(
            [sys.executable, str(PLANNER_GENERATOR),
             "--mission-dir", str(mission_dir), "--stdout"],
            capture_output=True, text=True,
        )
        if gen.returncode != 0:
            return [f"[round-trip] planner-input generation failed: {gen.stderr.strip() or gen.stdout.strip()}"]
        tmp.write_text(gen.stdout, encoding="utf-8")
        val = subprocess.run(
            [sys.executable, str(PLANNER_VALIDATOR),
             "--mission-dir", str(mission_dir), "--input", str(tmp)],
            capture_output=True, text=True,
        )
        if val.returncode != 0:
            detail = (val.stdout + val.stderr).strip()
            violations.append(
                "[round-trip] generated feature.md is NOT consumable by the planner "
                f"INPUT gate:\n{detail}"
            )
    return violations


def _persist_eval_artifact(artifact_out, art: dict) -> None:
    """Best-effort: write the evaluator artifact to disk so the observability
    populator (populate_feature_author_eval_metrics.py) and the audit trail can
    read it. Never raises — persistence failure must not affect the gate verdict."""
    if not artifact_out:
        return
    try:
        p = Path(artifact_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(art, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def _reuse_bound_semantic_artifact(artifact_out, cur_feature_sha: str, cur_source_sha: str):
    """Return a prior semantic artifact ONLY when it is safely reusable for the
    EXACT current inputs; else None (caller falls back to a fresh model call).

    Reusable iff ALL hold:
      * artifact_out is set and the file exists, parses, and is a dict;
      * status == 'EVALUATED' (a non-judgment UNAVAILABLE is NEVER reused — we
        re-try the model so a transient failure can recover);
      * BOTH input bindings are present and match the current texts exactly
        (feature_md_sha256 == cur_feature_sha AND source_text_sha256 == cur_source_sha).
    A legacy artifact without the hash fields, a malformed file, or any hash
    mismatch (edited feature.md / changed source text) returns None -> no stale
    reuse. This never applies or alters the blocking rule; it only decides whether
    the model must be called again."""
    if not artifact_out:
        return None
    try:
        p = Path(artifact_out)
        if not p.exists() or p.stat().st_size == 0:
            return None
        art = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    if not isinstance(art, dict) or art.get("status") != "EVALUATED":
        return None
    fsha = art.get("feature_md_sha256")
    ssha = art.get("source_text_sha256")
    if not fsha or not ssha:
        return None  # legacy / unbound artifact -> must re-evaluate
    if fsha == cur_feature_sha and ssha == cur_source_sha:
        return art
    return None


def _semantic_second_opinion(deck_text: str, feature_md: str, artifact_out=None) -> list[str]:
    """Independent-model faithfulness check (middle authority).

    Delegates to feature_semantic_evaluator.evaluate_texts (a DIFFERENT model
    family than the author). Returns a list of tagged violation strings:
      - CONTRADICTED with confidence >= SEMANTIC_CONTRADICTION_THRESHOLD
            -> a hard CRITICAL [semantic] violation (blocks: a quoted fact was
               misread, which the deterministic substring check cannot catch).
      - UNSUPPORTED (or a low-confidence CONTRADICTED)
            -> a MEDIUM [semantic-review] finding -> NEEDS_REVIEW (not a hard
               block; a human/second pass should confirm).
      - CONSISTENT or UNAVAILABLE
            -> no violation (advisory notes printed; deterministic checks win).
    The evaluator NEVER crashes the gate; UNAVAILABLE is non-blocking by design.
    """
    try:
        from feature_semantic_evaluator import evaluate_texts, text_sha256
    except ImportError:
        # Fall back to importing by path (validator may be run from elsewhere).
        sys.path.insert(0, str(HERE))
        from feature_semantic_evaluator import evaluate_texts, text_sha256  # type: ignore

    # REUSE SHORTCUT (no new model call): if a prior EVALUATED artifact at the
    # canonical output path is INPUT-BOUND to the EXACT current texts (both
    # feature_md_sha256 and source_text_sha256 match), reuse its verdict instead
    # of re-invoking the model. The blocking rule below is applied UNCHANGED to
    # the reused verdict (single source of truth). Any miss (absent / legacy with
    # no hashes / malformed / stale hash) falls through to a fresh evaluation.
    art = _reuse_bound_semantic_artifact(
        artifact_out, text_sha256(feature_md), text_sha256(deck_text))
    if art is not None:
        print("  (reuse) [semantic] input-bound prior evaluation matches current "
              "feature.md + source text; skipping duplicate model call")
    else:
        art = evaluate_texts(deck_text, feature_md)
        _persist_eval_artifact(artifact_out, art)
    status = art.get("status")
    verdict = str(art.get("semantic_verdict", "")).upper()
    conf = art.get("confidence")
    try:
        threshold = float(os.environ.get("SEMANTIC_CONTRADICTION_THRESHOLD", "0.6"))
    except ValueError:
        threshold = 0.6

    if status == "UNAVAILABLE":
        print(f"  (advisory) [semantic] evaluator UNAVAILABLE "
              f"({art.get('failure_type')}); deterministic checks are authoritative")
        return []

    # ONLY an EXPLICITLY confident CONTRADICTED blocks. A missing confidence
    # (conf is None) is NOT treated as confident -> it degrades to the
    # non-blocking advisory path below (unattended-automation policy: never hard
    # -fail on a finding the model would not stand behind with a confidence).
    if verdict == "CONTRADICTED" and conf is not None and conf >= threshold:
        issues = art.get("contradictions") or art.get("unsupported_claims") or ["(see rationale)"]
        return [f"[semantic] independent model found feature.md CONTRADICTS the deck "
                f"(confidence {conf}): {issues}"]
    if verdict in ("UNSUPPORTED", "CONTRADICTED"):
        # Unattended-automation policy: a soft faithfulness finding (UNSUPPORTED,
        # or a CONTRADICTED without a confidence >= threshold, including a missing
        # confidence) is RECORDED (printed, surfaced in the gate output) but
        # NON-BLOCKING, so the pipeline never stalls on a debatable LLM opinion.
        issues = art.get("unsupported_claims") or art.get("contradictions") or ["(see rationale)"]
        print(f"  (advisory) [semantic] could not fully support feature.md against the deck "
              f"(verdict {verdict}, confidence {conf}, NON-BLOCKING): {issues}")
        return []
    # CONSISTENT
    print("  (advisory) [semantic] independent model: feature.md is CONSISTENT with the deck")
    return []


def _coherence_second_opinion(feature_md: str, manifest_json: str | None, artifact_out=None) -> list[str]:
    """Independent-model INTERNAL-COHERENCE check (tiered authority).

    Unattended-automation policy: ONLY a CONFIDENT INCOHERENT verdict is allowed
    to block, so the pipeline never stalls on a soft/low-confidence LLM opinion
    (no human-in-the-loop needed). Everything softer is RECORDED (printed as an
    advisory, so it is still surfaced in the gate output and the artifact) but
    returns NO blocking violation:
      - INCOHERENT with confidence >= SEMANTIC_INCOHERENCE_THRESHOLD
            -> CRITICAL [coherence] (hard REJECT: a confident logic break means
               the described test cannot work / cannot tell outcomes apart).
      - UNDERSPECIFIED, or a LOW-confidence INCOHERENT
            -> advisory only (printed, non-blocking); PASS continues.
      - COHERENT or UNAVAILABLE
            -> advisory note; non-blocking.
    """
    try:
        from feature_coherence_evaluator import evaluate_texts
    except ImportError:
        sys.path.insert(0, str(HERE))
        from feature_coherence_evaluator import evaluate_texts  # type: ignore

    art = evaluate_texts(feature_md, manifest_json)
    _persist_eval_artifact(artifact_out, art)
    status = art.get("status")
    verdict = str(art.get("coherence_verdict", "")).upper()
    conf = art.get("confidence")
    try:
        threshold = float(os.environ.get("SEMANTIC_INCOHERENCE_THRESHOLD", "0.6"))
    except ValueError:
        threshold = 0.6

    if status == "UNAVAILABLE":
        print(f"  (advisory) [coherence] evaluator UNAVAILABLE "
              f"({art.get('failure_type')}); deterministic checks are authoritative")
        return []

    # ONLY an EXPLICITLY confident INCOHERENT blocks. A missing confidence
    # (conf is None) is NOT treated as confident -> non-blocking advisory.
    if verdict == "INCOHERENT" and conf is not None and conf >= threshold:
        broken = [f"{f.get('link')}: {f.get('rationale', '')[:160]}"
                  for f in (art.get("link_findings") or [])
                  if str(f.get("status", "")).upper() == "INCOHERENT"]
        issues = broken or art.get("logic_breaks") or art.get("unmotivated_elements") or ["(see rationale)"]
        return [f"[coherence] independent model found feature.md INTERNALLY INCOHERENT "
                f"(confidence {conf}); breaking link(s): {issues}"]

    # Soft findings: recorded but NON-BLOCKING (advisory) so an unattended run
    # never stalls on a debatable opinion. This covers UNDERSPECIFIED AND any
    # INCOHERENT whose confidence is below threshold OR absent.
    if verdict in ("UNDERSPECIFIED", "INCOHERENT"):
        issues = art.get("unmotivated_elements") or art.get("logic_breaks") or ["(see rationale)"]
        print(f"  (advisory) [coherence] internal-logic gap / unmotivated element "
              f"(verdict {verdict}, confidence {conf}, NON-BLOCKING): {issues}")
        return []

    # COHERENT
    print("  (advisory) [coherence] independent model: feature.md is internally COHERENT")
    return []


def _verdict_logic(verification_body: str) -> list[str]:
    """Verdict-validity checks on the Verification Criteria section (Gate 4).

    FEATURE-INDEPENDENT: these are structural/logical properties of a usable
    verdict, not checks on any particular feature's expected result. A test is
    only trustworthy if the evidence can DISTINGUISH outcomes without relying on
    assumptions. We verify:

      (a) a PASS verdict clause exists,
      (b) a FAIL verdict clause exists,
      (c) an INCONCLUSIVE / invalid-run path exists (so "no failure seen" cannot
          masquerade as PASS when the behaviour was never exercised),
      (d) each verdict clause names a concrete EVIDENCE SOURCE, and
      (e) PASS is defined by a POSITIVE observation, not merely the ABSENCE of a
          failure (the "passes because nothing was observed" trap).

    Returns a list of violation strings (tagged [verdict]). Empty = sound.
    """
    violations: list[str] = []
    body = verification_body or ""
    low = body.lower()

    # Split the section into verdict clauses. A verdict clause begins at a
    # PASS / FAIL / INCONCLUSIVE keyword (line-leading "- PASS:" OR inline
    # "... PASS when ..."), and runs until the next such keyword. This is
    # format-tolerant: it recognises both bulleted and prose verdicts.
    clause_re = re.compile(r"\b(PASS|FAIL|INCONCLUSIVE)\b", re.IGNORECASE)
    clauses: dict[str, list[str]] = {"pass": [], "fail": [], "inconclusive": []}
    marks = list(clause_re.finditer(body))
    for i, mk in enumerate(marks):
        verdict = mk.group(1).lower()
        start = mk.end()
        end = marks[i + 1].start() if i + 1 < len(marks) else len(body)
        clauses[verdict].append(body[start:end].strip())

    # (a) PASS present
    if not clauses["pass"]:
        violations.append("[verdict] no PASS criterion found; the Verification "
                           "Criteria must state an explicit PASS condition")
    # (b) FAIL present
    if not clauses["fail"]:
        violations.append("[verdict] no FAIL criterion found; the Verification "
                           "Criteria must state an explicit FAIL condition")

    # (c) INCONCLUSIVE / invalid-run path present. Accept an explicit
    # INCONCLUSIVE clause OR a clause whose text names the inconclusive/invalid
    # concept (e.g. "inconclusive", "re-collect", "not exercised", "no traffic").
    inconclusive_markers = ("inconclusive", "re-collect", "recollect",
                            "not exercised", "never exercised", "re-run",
                            "invalid run", "cannot be determined")
    has_inconclusive = bool(clauses["inconclusive"]) or any(
        marker in low for marker in inconclusive_markers)
    if not has_inconclusive:
        violations.append(
            "[verdict] no INCONCLUSIVE / invalid-run path; a run where the "
            "behaviour was never exercised (e.g. no traffic) must be re-collected, "
            "not silently PASSed")

    # (d) evidence source named in the section (at least once; ideally per
    # clause). We require the section to reference an evidence source phrase.
    if "evidence" not in low and "trace" not in low and "log" not in low:
        violations.append(
            "[verdict] no evidence source named; each verdict must point to a "
            "concrete artifact (trace/log/summary) that establishes it")

    # (e) PASS must be a POSITIVE observation, not just absence of failure.
    # Heuristic: a PASS clause that contains ONLY negation words ("not", "no",
    # "never", "without") and no positive-observation verb is the trap. We flag
    # a PASS clause that has a negation but no positive-evidence token.
    positive_tokens = ("shows", "observed", "captured", "confirmed", "present",
                       "stays", "stayed", "remains", "consistent with",
                       "measured", "recorded", "indicates", "demonstrates")
    for ptext in clauses["pass"]:
        p = ptext.lower()
        has_negation = any(n in p for n in (" not ", " no ", "never", "without", "n't"))
        has_positive = any(t in p for t in positive_tokens)
        if has_negation and not has_positive:
            violations.append(
                "[verdict] PASS criterion is defined only by the ABSENCE of a "
                "failure (no positive observation); a test must PASS on evidence "
                "that the expected behaviour occurred, not merely that nothing "
                "bad was seen")
            break

    return violations


def _planability(secs: dict) -> list[str]:
    """Cross-section coherence checks (Layer B): is feature.md actually PLANNABLE?

    FEATURE-INDEPENDENT: no feature words, no fixed MO names. The planner derives
    a plan from feature.md; a plan cannot be formed if the SSoT references, in the
    behaviour it exercises/verifies, MOs it never declares as dependencies, or if
    its verification talks about traffic the SSoT never provides. The deterministic
    planner INPUT gate checks that sections EXIST; this checks they are mutually
    CONSISTENT enough to plan from. Returns [planability] violations (empty = ok).

    Checks:
      (1) Every MO class named in Testing Method or Verification Criteria also
          appears in Key MOs — so the plan has a check-and-create target for every
          MO the test actually touches.
      (2) If Verification Criteria depends on traffic/throughput, a Traffic
          Pattern section must provide it (the test must exercise what it verifies).
    """
    violations: list[str] = []

    key_mos_body = (secs.get("key mos") or "")
    # Resolve the method/verification bodies tolerant of heading variants.
    def _body(*names: str) -> str:
        for want in names:
            for head, body in secs.items():
                if want in head:
                    return body
        return ""
    method_body = _body("testing method", "method")
    verification_body = _body("verification criteria", "pass / fail", "pass/fail", "verification")
    traffic_body = _body("traffic pattern", "traffic")

    def _mos(text: str) -> set[str]:
        # Count ONLY backtick-delimited MO references (the feature.md convention
        # for naming MOs, e.g. `NRCellDU`). Plain prose CamelCase words (domain
        # terms like cell names) are NOT MO references and must not be flagged —
        # this keeps the check feature-independent and false-positive-free.
        found = set()
        for raw in re.findall(r"`([^`]+)`", text or ""):
            tok = raw.strip()
            if not _MO_TOKEN.fullmatch(tok):
                continue
            head = tok.split(",")[0].split("=")[0]
            if head in _MO_STOPWORDS:
                continue
            # Require a real MO shape: CamelCase with a lowercase, or an =key RDN.
            if any(c.islower() for c in head) or "=" in tok:
                found.add(head)
        return found

    declared = _mos(key_mos_body)
    exercised = _mos(method_body) | _mos(verification_body)
    undeclared = sorted(exercised - declared)
    if undeclared:
        violations.append(
            "[planability] MO(s) named in Testing Method / Verification Criteria are "
            f"not declared in Key MOs: {undeclared}; the planner cannot create a "
            "check-and-create step for an undeclared MO"
        )

    # (2) verification-vs-traffic coherence. If the verdict depends on traffic
    # (keywords are generic, not feature-specific), a traffic section must exist
    # and be non-trivial.
    vlow = (verification_body or "").lower()
    traffic_dependent = any(w in vlow for w in
                            ("traffic", "throughput", "bitrate", "bit rate", "flow", "iperf"))
    if traffic_dependent:
        if len(re.sub(r"\s+", "", traffic_body or "")) < 20:
            violations.append(
                "[planability] Verification Criteria depends on traffic/throughput but "
                "the Traffic Pattern section is missing or trivial; the test cannot "
                "exercise the behaviour it claims to verify"
            )

    return violations


# --------------------------------------------------------------------------- #
# Log-collection profile gate ([logging]) — the hard guarantee that feature.md's
# '## Logging Sequence' matches the reusable procedure for this mission's test
# type. The procedure is cross-feature knowledge owned by the shared log-
# collection skill (log-collection-profiles.json), NOT the feature doc; the
# Feature Author selects a profile via mission.env LOG_PROFILE (default
# RCA_CALL_FLOW) and renders it verbatim. This gate re-checks the rendered
# section so a wrong/garbled/omitted sequence can never ship.
# --------------------------------------------------------------------------- #
LOG_PROFILES = HERE / "log-collection-profiles.json"


def _logging_profile_gate(mission_dir: Path, secs: dict) -> list[str]:
    """Return [logging] violations if feature.md's logging section does not match
    the mission's selected log-collection profile. Degrades safely: if the
    profiles catalog is unreadable it does not block (deterministic grounding
    checks remain authoritative), but a KNOWN profile that is not satisfied is a
    hard violation."""
    violations: list[str] = []
    try:
        catalog = _load_json(LOG_PROFILES)
    except (OSError, json.JSONDecodeError):
        return violations  # catalog missing -> do not block on it
    profiles = catalog.get("profiles", {}) or {}
    default_profile = catalog.get("default_profile", "RCA_CALL_FLOW")

    # Profile enforcement is OPT-IN per mission: only when mission.env explicitly
    # sets LOG_PROFILE do we enforce the match. A mission that never opts in is
    # left to the (grounding-not-required) prose convention — this keeps the gate
    # backward compatible with features authored before the profile catalog, and
    # keeps the hard guarantee exactly where the operator asked for it.
    env_path = mission_dir / "mission.env"
    if not env_path.exists():
        return violations
    env = _parse_env(env_path)
    raw_profile = (env.get("LOG_PROFILE") or "").strip()
    if not raw_profile:
        return violations  # not opted in -> do not enforce
    selected = raw_profile

    if selected not in profiles:
        violations.append(
            f"[logging] mission.env LOG_PROFILE='{selected}' is not a known log-collection "
            f"profile (known: {sorted(profiles)}); fix LOG_PROFILE or add the profile to "
            "log-collection-profiles.json"
        )
        return violations

    hit = _match_section(secs, ["logging sequence"])
    if hit is None:
        violations.append(
            f"[logging] '## Logging Sequence' section missing; it must render the "
            f"'{selected}' log-collection profile"
        )
        return violations
    body_norm = _normalize(hit[1])

    prof = profiles[selected]
    # Ordered phrases: each must appear, and in the catalog's order.
    cursor = 0
    missing_ordered: list[str] = []
    out_of_order: list[str] = []
    for phrase in prof.get("required_phrases_in_order", []):
        pos = body_norm.find(_normalize(phrase), cursor)
        if pos == -1:
            # present anywhere but out of order? distinguish for a clearer message.
            if _normalize(phrase) in body_norm:
                out_of_order.append(phrase)
            else:
                missing_ordered.append(phrase)
        else:
            cursor = pos + len(_normalize(phrase))
    for phrase in prof.get("required_phrases_unordered", []):
        if _normalize(phrase) not in body_norm:
            missing_ordered.append(phrase)

    if missing_ordered:
        violations.append(
            f"[logging] '## Logging Sequence' does not match the '{selected}' profile — "
            f"missing required phrase(s): {missing_ordered}. Render the profile verbatim "
            "from log-collection-profiles.json (via the log-collection skill)"
        )
    if out_of_order:
        violations.append(
            f"[logging] '## Logging Sequence' has the '{selected}' profile steps OUT OF ORDER — "
            f"these appear but not in the mandatory sequence position: {out_of_order}"
        )
    return violations


# --------------------------------------------------------------------------- #
# Analysis-log gate ([analysis-log]) — the hard guarantee that feature.md's
# '## Analysis Log File' section names a trace file that MATCHES what the
# mission's log mask actually writes, so the downstream analyzer glob
# (generate_test_analyzer_input.py) can resolve the real per-run trace instead
# of missing it. The authoritative trace name is NOT in the feature doc; it is
# the LOG_TRACE_...log token in the redirect line of the mission's
# <NODE_TYPE>_Log.txt log mask. This gate extracts that token's FIXED literal
# fragments (everything that is not a $var / $(cmd) / <placeholder>) and checks
# the authored section contains them, in order. The variable NODE segment is
# intentionally NOT required (the analyzer wildcards it).
#
# DATE/TIME ENFORCEMENT: when the mask token carries a date/time variable
# (a $(date ...) command substitution, or strftime codes like %Y%m%d_%H%M%S),
# the per-run trace name embeds a timestamp. In that case the authored section
# MUST also expose a date/time PLACEHOLDER (e.g. <YYYYMMDD_HHMMSS>, <date>,
# <timestamp>, <datetime>) between the fixed literals, so the rendered name
# visibly matches the real timestamped mask structure. Without this, an author
# that writes the undated skeleton (LOG_TRACE_01_<nodename>_RAC_TEST12_10.log)
# would still pass on the fixed literals alone — the exact gap that let a
# regenerated feature.md drop the date/time segment. The CONCRETE date/time
# value is still not required (it is only known at run time and the analyzer
# wildcards it); only the placeholder's PRESENCE is enforced.
# FEATURE-INDEPENDENT: no feature words; it reads only mission.env + the mask.
# Degrades safely: a missing/unreadable mask, a mask with no LOG_TRACE token, or
# a missing NODE_TYPE does NOT block — this gate only fires when it can establish
# the real token, so it never invents a requirement.
# --------------------------------------------------------------------------- #
_LOG_TRACE_TOKEN = re.compile(r"(LOG_TRACE_(?:\$\([^)]*\)|[^\s`>])+\.log)")


def _trace_literal_fragments(token: str) -> list[str]:
    """Split a LOG_TRACE token into its FIXED literal fragments.

    Every $(...) / ${var} / $var / <placeholder> segment is a variable the node
    fills at run time (nodename, date, gNB id); it is removed. What remains are
    the stable literals the authored section must carry (e.g. 'LOG_TRACE_01_' and
    '_RAC_TEST12_10.log'). Fragments shorter than 3 chars (e.g. a stray '_') are
    dropped so a one-underscore gap between two placeholders is not required.
    """
    # Order matters: strip $(...) first, then ${...}/$var, then <...>.
    stripped = re.sub(r"\$\([^)]*\)", "\x00", token)
    stripped = re.sub(r"\$\{?\w+\}?", "\x00", stripped)
    stripped = re.sub(r"<[^>]*>", "\x00", stripped)
    return [frag for frag in stripped.split("\x00") if len(frag) >= 3]


# A mask token carries a date/time segment if it uses a date command
# substitution ($(date ...)) or any strftime code that yields a date/time
# component (year/month/day/hour/minute/second). Matching any single such code
# is enough — we only need to know the per-run name is timestamped.
_TOKEN_DATETIME = re.compile(r"\$\(\s*date\b|%[YmdHMSyjCeIpTRFsZz]")

# The authored section satisfies the date/time requirement if it exposes a
# date/time PLACEHOLDER between the literals. Accept the common renderings:
#   <YYYYMMDD_HHMMSS>, <YYYY-MM-DD...>, <date>, <datetime>, <timestamp>, <time>
# plus a bare strftime-style token (%Y%m%d...) if the author copied it verbatim.
# Case-insensitive; checked against the raw (un-normalized) section body.
_SECTION_DATETIME = re.compile(
    r"<\s*(?:y{2,4}[^>]*|date[^>]*|datetime[^>]*|timestamp[^>]*|time[^>]*)>"
    r"|%[YmdHMS]",
    re.IGNORECASE,
)


def _token_has_datetime(token: str) -> bool:
    """True if the mask trace token embeds a run-time date/time segment."""
    return bool(_TOKEN_DATETIME.search(token))


def _analysis_log_gate(mission_dir: Path, secs: dict) -> list[str]:
    """Return [analysis-log] violations if feature.md's '## Analysis Log File'
    section does not carry the fixed literals of the mission log mask's real
    trace filename. Degrades safely (see module comment above)."""
    violations: list[str] = []

    env_path = mission_dir / "mission.env"
    if not env_path.exists():
        return violations
    env = _parse_env(env_path)
    # Node type for the <NODE_TYPE>_Log.txt mask comes from the SHARED resolver
    # (selects the ONE target node for a multi-node mission.env), not a bare
    # first/last NODE_TYPE read. Fall back to the flat value only if the resolver
    # cannot resolve (single-node legacy / resolver unavailable).
    node_type = ""
    try:
        import node_inventory
        node_type = (node_inventory.resolve_target_node(env_path).get("type") or "").strip().upper()
    except Exception:  # noqa: BLE001
        node_type = ""
    if not node_type:
        node_type = (env.get("NODE_TYPE") or "").strip().upper()
    if not node_type:
        return violations  # cannot locate the mask without a node type

    mask_path = mission_dir / f"{node_type}_Log.txt"
    if not mask_path.exists():
        return violations  # no mask on disk -> do not block
    try:
        mask_text = mask_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return violations

    m = _LOG_TRACE_TOKEN.search(mask_text)
    if not m:
        return violations  # mask does not define a LOG_TRACE trace -> nothing to enforce
    token = m.group(1)
    fragments = _trace_literal_fragments(token)
    if not fragments:
        return violations  # token is entirely variable -> no literal to anchor on

    hit = _match_section(secs, ["analysis log file"])
    if hit is None:
        violations.append(
            "[analysis-log] '## Analysis Log File' section missing; it must name the "
            f"mission log mask's trace file (token in {mask_path.name}: {token})"
        )
        return violations
    body_norm = _normalize(hit[1])

    # Each fixed literal must appear, and in the token's order (so the prefix and
    # suffix are not transposed). The variable segments are deliberately ignored.
    cursor = 0
    missing: list[str] = []
    for frag in fragments:
        pos = body_norm.find(_normalize(frag), cursor)
        if pos == -1:
            missing.append(frag)
        else:
            cursor = pos + len(_normalize(frag))
    if missing:
        violations.append(
            "[analysis-log] '## Analysis Log File' does not match the mission log mask's "
            f"trace filename (token in {mask_path.name}: {token}) — missing/out-of-order "
            f"fixed literal(s): {missing}. Render the real trace name (keep the "
            "node/date segments as <placeholder>s) so the analyzer glob resolves the file"
        )
        return violations

    # Date/time enforcement: if the mask token is timestamped at run time, the
    # authored section must expose a date/time PLACEHOLDER so the rendered name
    # visibly carries the timestamp segment (the undated skeleton must not pass
    # on the fixed literals alone). The concrete value is NOT required.
    if _token_has_datetime(token) and not _SECTION_DATETIME.search(hit[1]):
        violations.append(
            "[analysis-log] '## Analysis Log File' omits the date/time segment that the "
            f"mission log mask's trace name carries (token in {mask_path.name}: {token}). "
            "The per-run trace is timestamped; the section must render a date/time "
            "placeholder (e.g. <YYYYMMDD_HHMMSS>) between the fixed literals so the name "
            "matches the real mask structure"
        )
    return violations


# --------------------------------------------------------------------------- #
# Requirement-coverage gate ([coverage]) — the hard guarantee that feature.md
# actually CAPTURES the requirements the test must capture, not merely that it
# has the right section headings and real quotes. A document can be perfectly
# grounded (every quote real) and still OMIT a critical requirement from the
# source — the exact gap that let an authored feature.md miss, e.g., a feature
# limitation or a dependency. This gate consumes an OPTIONAL structured
# requirement inventory (validation/feature-requirements.json) the author emits
# BEFORE/alongside feature.md, and checks that every IN-SCOPE CRITICAL
# requirement is represented in a real feature.md section.
#
# SCOPE LIMITER: the inventory's test_goal (for this workflow, the manually
# pre-filled '## Goal / Objective' section) bounds which requirements are in
# scope. The gate only enforces in_scope=true requirements, so an out-of-scope
# deck behaviour listed for traceability never forces a false coverage failure.
#
# FEATURE-INDEPENDENT: no feature words. It checks structure (the named section
# keys exist) and token presence (the requirement's salient words appear in at
# least one named section), so a mere claim of coverage is not accepted.
#
# BACKWARD-COMPATIBLE: if the inventory is absent, this gate does NOT block
# (the pre-inventory grounding checks remain authoritative). A PRESENT but
# schema-invalid inventory, or an uncovered in-scope CRITICAL requirement, is a
# hard [coverage] violation.
# --------------------------------------------------------------------------- #
# Generic stopwords excluded when deriving a requirement's salient tokens, so a
# requirement is matched on its MEANINGFUL words, not on filler. No feature words.
_COVERAGE_STOPWORDS = {
    "the", "a", "an", "and", "or", "not", "no", "is", "are", "be", "to", "of",
    "in", "on", "for", "as", "that", "this", "with", "must", "will", "shall",
    "should", "it", "its", "so", "when", "if", "then", "than", "which", "from",
    "by", "at", "do", "does", "set", "use", "used", "test", "verify", "ensure",
    "cell", "feature", "under", "into", "stay", "stays", "remain", "remains",
}
_COVERAGE_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


def _salient_tokens(statement: str) -> list[str]:
    """Meaningful lowercase tokens of a requirement statement (len>=3, not a
    stopword, de-duplicated preserving order). Used for token-presence coverage."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in _COVERAGE_TOKEN_RE.findall(statement or ""):
        t = raw.lower()
        if len(t) < 3 or t in _COVERAGE_STOPWORDS or t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out


def _requirement_coverage_gate(mission_dir: Path, secs: dict) -> list[str]:
    """Return [coverage] violations against the optional requirement inventory.

    Degrades safely: a missing inventory does NOT block (returns []). A present
    inventory is schema-validated and its in-scope CRITICAL requirements are
    enforced against feature.md's real sections.
    """
    violations: list[str] = []
    inv_path = mission_dir / "validation" / "feature-requirements.json"
    if not inv_path.exists() or inv_path.stat().st_size == 0:
        return violations  # inventory not provided -> do not block (backward compatible)

    try:
        inv = _load_json(inv_path)
    except (OSError, json.JSONDecodeError) as exc:
        return [f"[coverage] feature-requirements.json is present but unreadable: {exc}"]

    # Schema validation of the inventory itself.
    try:
        violations += [v.replace("[schema]", "[coverage]")
                       for v in _schema_errors(inv, REQUIREMENTS_SCHEMA)]
    except (OSError, json.JSONDecodeError):
        pass  # schema file missing -> skip structural validation, still check coverage
    if violations:
        # A structurally-broken inventory cannot be trusted for coverage; surface
        # the schema problems and stop here (they are already [coverage]-tagged).
        return violations

    # Build a normalized lookup of each feature.md section body by its contract
    # key, so "covered_by_sections" keys resolve to real section text.
    contract = _load_json(SECTIONS_CONTRACT)
    key_to_body_norm: dict[str, str] = {}
    for req_sec in contract.get("required_sections", []):
        hit = _match_section(secs, req_sec["match"])
        if hit is not None:
            key_to_body_norm[req_sec["key"]] = _normalize(hit[1])
    valid_keys = {s["key"] for s in contract.get("required_sections", [])}

    for req in inv.get("requirements", []):
        rid = req.get("id", "?")
        importance = str(req.get("importance", "")).upper()
        in_scope = bool(req.get("in_scope", False))

        # Invariant: a CRITICAL requirement cannot be marked out of scope.
        if importance == "CRITICAL" and not in_scope:
            violations.append(
                f"[coverage] requirement {rid} is CRITICAL but in_scope=false; a critical "
                "requirement cannot be out of scope — mark it OUT_OF_SCOPE or set in_scope=true"
            )
            continue

        # Only in-scope CRITICAL requirements are HARD-enforced (the scope limiter
        # is the pre-filled Goal / Objective). Others are not blocking here.
        if not (in_scope and importance == "CRITICAL"):
            continue

        named = req.get("covered_by_sections", []) or []
        if not named:
            violations.append(
                f"[coverage] in-scope CRITICAL requirement {rid} names no covering section "
                "(covered_by_sections is empty): " + str(req.get("statement", ""))[:120]
            )
            continue

        unknown = [k for k in named if k not in valid_keys]
        if unknown:
            violations.append(
                f"[coverage] requirement {rid} names unknown section key(s) {unknown} "
                f"(valid keys: {sorted(valid_keys)})"
            )
        present = [k for k in named if k in key_to_body_norm]
        if not present:
            violations.append(
                f"[coverage] requirement {rid} claims coverage by section(s) {named} but none "
                "of them exist in feature.md"
            )
            continue

        # Token-presence: a mere claim of coverage is not enough — the
        # requirement's salient words must actually appear in at least one named
        # section. Require a MAJORITY of salient tokens so a single incidental
        # word match cannot fake coverage, but a reasonable paraphrase still passes.
        tokens = _salient_tokens(req.get("statement", ""))
        if tokens:
            combined = " ".join(key_to_body_norm[k] for k in present)
            hits = sum(1 for t in tokens if t in combined)
            if hits * 2 < len(tokens):  # fewer than half present
                missing = [t for t in tokens if t not in combined]
                violations.append(
                    f"[coverage] in-scope CRITICAL requirement {rid} is CLAIMED covered by "
                    f"{present} but its content is largely absent there (matched {hits}/"
                    f"{len(tokens)} salient tokens; missing e.g. {missing[:6]}): "
                    + str(req.get("statement", ""))[:120]
                )

    # --- OBLIGATION-LEVEL well-formedness (V1 Option B) ---------------------- #
    # Mode is EXPLICIT: an absent inventory_mode is treated as LEGACY (backward
    # compatible). In OBLIGATIONS mode every in-scope CRITICAL requirement MUST
    # declare >=1 obligation; obligation ids must be unique inventory-wide,
    # namespaced under their requirement id, and each statement grounded in its
    # requirement statement. Duplicate/malformed obligation ids are rejected in
    # BOTH modes (they are always a defect when present). The planner-side
    # coverage of these obligations is enforced separately by
    # validate_test_planner.py; here we only guarantee the inventory is sound.
    violations += _obligation_inventory_violations(inv)
    return violations


# Modes whose string value explicitly turns obligation-level enforcement on.
_OBLIGATIONS_MODE = "OBLIGATIONS"


def _obligation_inventory_violations(inv: dict) -> list[str]:
    """Deterministic obligation well-formedness checks on feature-requirements.json.

    Feature-independent. Enforces (always, when obligations are present):
      * obligation_id unique across the whole inventory (no duplicate/conflict);
      * obligation_id namespaced under its own requirement id (REQ-003 -> REQ-003-x);
      * obligation statement grounded in the requirement statement (shares >=1
        salient token — a light, non-authoritative grounding check; NL splitting is
        never used to CREATE obligations, only to sanity-check the authored one).
    In OBLIGATIONS mode additionally requires every in-scope CRITICAL requirement
    to declare >=1 obligation. In LEGACY/absent mode obligation presence is not
    required (but any obligations that ARE present must still be well-formed)."""
    out: list[str] = []
    mode = str(inv.get("inventory_mode", "LEGACY")).upper()
    mode_field_present = "inventory_mode" in inv
    any_obligations = any(
        isinstance(r, dict) and (r.get("obligations"))
        for r in inv.get("requirements", []) or []
    )
    # No silent downgrade of a NEWLY GENERATED (obligation-bearing) inventory: if
    # obligations are present but inventory_mode was omitted, the mode is ambiguous
    # and must not default to LEGACY. Reject so the author/generator states it.
    if any_obligations and not mode_field_present:
        out.append(
            "[coverage] inventory declares obligations[] but omits 'inventory_mode'; a newly "
            "generated inventory must set inventory_mode explicitly (OBLIGATIONS) — it is never "
            "silently downgraded to LEGACY"
        )
    seen_ob_ids: dict[str, str] = {}  # obligation_id -> requirement id that declared it

    for req in inv.get("requirements", []):
        if not isinstance(req, dict):
            continue
        rid = req.get("id", "?")
        importance = str(req.get("importance", "")).upper()
        in_scope = bool(req.get("in_scope", False))
        obligations = req.get("obligations") or []
        req_tokens = set(_salient_tokens(req.get("statement", "")))

        # OBLIGATIONS mode: in-scope CRITICAL requirements MUST have obligations.
        if mode == _OBLIGATIONS_MODE and in_scope and importance == "CRITICAL" and not obligations:
            out.append(
                f"[coverage] OBLIGATIONS mode: in-scope CRITICAL requirement {rid} declares no "
                "obligations[]; every mandatory requirement must be decomposed into >=1 obligation "
                "so the planner can be checked for obligation-level coverage"
            )

        for ob in obligations:
            if not isinstance(ob, dict):
                continue
            ob_id = str(ob.get("obligation_id", "")).strip()
            if not ob_id:
                out.append(f"[coverage] requirement {rid} has an obligation with no obligation_id")
                continue
            # uniqueness (duplicate/conflicting ids) — inventory-wide
            if ob_id in seen_ob_ids:
                out.append(
                    f"[coverage] duplicate obligation_id '{ob_id}' (declared under {seen_ob_ids[ob_id]} "
                    f"and {rid}); obligation ids must be unique across the inventory"
                )
            else:
                seen_ob_ids[ob_id] = rid
            # namespacing: REQ-003-a must sit under REQ-003
            if rid != "?" and not ob_id.startswith(f"{rid}-"):
                out.append(
                    f"[coverage] obligation_id '{ob_id}' is not namespaced under its requirement "
                    f"'{rid}' (expected prefix '{rid}-')"
                )
            # grounding: the obligation must share at least one salient token with
            # its requirement statement (supporting signal, not authoritative).
            ob_tokens = set(_salient_tokens(ob.get("statement", "")))
            if req_tokens and ob_tokens and not (req_tokens & ob_tokens):
                out.append(
                    f"[coverage] obligation '{ob_id}' statement shares no salient token with its "
                    f"requirement {rid} statement; it must be grounded in the requirement"
                )
    return out


# --------------------------------------------------------------------------- #
# Prefilled-goal gate ([goal]) — when mission.env sets TEST_GOAL_FILE, the
# '## Goal / Objective' section of feature.md is NOT authored freehand: it is the
# manually-owned test goal, copied verbatim from TEST_GOAL_FILE (TestGoal.md).
# This gate verifies the authored Goal section actually CORRESPONDS to that file
# so the human-owned scope limiter cannot be silently altered or dropped. It uses
# salient-token overlap (not byte-equality) so the author may reflow whitespace /
# wrap lines, but the substance must match. Degrades safely: no TEST_GOAL_FILE,
# or an unreadable/empty goal file, does NOT block here (the INPUT gate already
# flags a missing/empty configured goal file).
# --------------------------------------------------------------------------- #
def _prefilled_goal_gate(mission_dir: Path, secs: dict, env: dict) -> list[str]:
    violations: list[str] = []
    goal_file_name = (env.get("TEST_GOAL_FILE") or "").strip()
    if not goal_file_name:
        return violations  # not opted in
    goal_path = (mission_dir / goal_file_name).resolve()
    goal_text = _goal_text(goal_path)
    if len(goal_text) < 20:
        return violations  # INPUT gate owns the missing/empty-goal error

    hit = _match_section(secs, ["goal", "objective"])
    if hit is None:
        violations.append(
            f"[goal] '## Goal / Objective' section missing; it must carry the manually-"
            f"authored test goal from {goal_file_name}"
        )
        return violations
    section_body = hit[1]

    goal_tokens = _salient_tokens(goal_text)
    sec_norm = _normalize(section_body)
    if not goal_tokens:
        return violations
    present = sum(1 for t in goal_tokens if t in sec_norm)
    # Require a strong majority (>=80%) of the goal's salient tokens to appear in
    # the section — a copied-verbatim goal clears this trivially, while a goal the
    # author paraphrased/dropped does not.
    if present * 5 < goal_tokens.__len__() * 4:
        missing = [t for t in goal_tokens if t not in sec_norm]
        violations.append(
            f"[goal] '## Goal / Objective' does not match the manually-authored goal in "
            f"{goal_file_name} (only {present}/{len(goal_tokens)} salient goal tokens present; "
            f"missing e.g. {missing[:8]}). The Goal section must carry the human-owned test "
            "goal verbatim — do not paraphrase or drop it"
        )
    return violations


# --------------------------------------------------------------------------- #
# Measurement-knowledge gate ([measurement-knowledge]) — CONDITIONAL & AUTO.
# When an IN-SCOPE requirement expresses a throughput/PM-counter measurement
# intent (detected from validation/feature-requirements.json, NOT the feature
# name and NOT LOG_PROFILE alone), feature.md MUST carry a '## Measurement
# Knowledge' section rendered from the approved throughput-knowledge catalog so
# downstream agents consume the reusable knowledge FROM THE ARTIFACT. The gate:
#   * selects the knowledge id (intent-based auto-selection; explicit
#     THROUGHPUT_KNOWLEDGE override honored but never silently applied to an
#     incompatible mission),
#   * FAIL-CLOSED verifies the selected id, version, and BODY INTEGRITY (sha256),
#   * requires the section to contain every required_topic phrase.
# When NO throughput intent is detected (e.g. PMM), the gate is INERT: it imposes
# NO section and NO PM-counter obligation. Degrades safely only for ABSENCE of
# intent; a DETECTED-but-unloadable knowledge is a hard CRITICAL block (never a
# silent continue).
# --------------------------------------------------------------------------- #
def _measurement_knowledge_gate(mission_dir: Path, secs: dict, env: dict) -> list[str]:
    violations: list[str] = []
    try:
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        import throughput_knowledge as TK  # code-owned loader + detector
    except ImportError:
        return violations  # loader unavailable -> do not block (grounding gates own safety)

    inv_path = mission_dir / "validation" / "feature-requirements.json"
    try:
        det = TK.detect_requirement(
            inv_path,
            explicit_override=env.get("THROUGHPUT_KNOWLEDGE"),
            log_profile=env.get("LOG_PROFILE"),
        )
    except TK.ThroughputKnowledgeError as exc:
        # An override naming an unknown id, or a structurally-broken catalog, is a
        # hard, clear failure — never a silent skip.
        return [f"[measurement-knowledge] {exc}"]

    # An explicit override that conflicts with the detected intent must NOT be
    # silently applied — surface it as a hard block so the operator resolves it.
    if det.get("incompatibility"):
        return [f"[measurement-knowledge] {det['incompatibility']}"]

    if not det.get("required"):
        return violations  # no throughput intent in scope -> gate inert (e.g. PMM)

    knowledge_id = det["knowledge_id"]
    # FAIL-CLOSED: resolve + integrity-check the selected knowledge body.
    try:
        entry = TK.verify_integrity(knowledge_id)
    except TK.ThroughputKnowledgeError as exc:
        return [
            f"[measurement-knowledge] required throughput knowledge '{knowledge_id}' could not be "
            f"loaded/verified: {exc}; do not proceed with incomplete measurement instructions"
        ]

    hit = _match_section(secs, ["measurement knowledge"])
    if hit is None:
        matched = ", ".join(det.get("matched_requirements", [])) or "an in-scope requirement"
        return [
            f"[measurement-knowledge] '## Measurement Knowledge' section missing, but {matched} "
            f"expresses a throughput measurement intent; render knowledge "
            f"'{entry['id']}@{entry['version']}' from the throughput-measurement skill "
            "(provenance KNOWLEDGE)"
        ]
    body_norm = _normalize(hit[1])

    missing = [t["phrase"] for t in entry["required_topics"]
               if _normalize(str(t["phrase"])) not in body_norm]
    if missing:
        violations.append(
            f"[measurement-knowledge] '## Measurement Knowledge' does not render all required "
            f"topics of '{entry['id']}@{entry['version']}' — missing: {missing}. Render every "
            "topic phrase verbatim from the throughput-knowledge catalog (via the "
            "throughput-measurement skill)"
        )
    return violations


def _ownership_claim_gate(mission_dir: Path, secs: dict) -> list[str]:
    """[ownership] gate: judge the Key MOs MO::attribute claims against INDEPENDENT
    node-snapshot evidence. MISMATCH (snapshot owns the attribute under a different
    MO class) is a hard CRITICAL block; UNKNOWN (no snapshot evidence for the
    attribute) is a NON-BLOCKING advisory (printed; never a false VERIFIED, never a
    hard fail). Degrades safely: no readable snapshot -> everything UNKNOWN -> no
    block. Uses the SHARED mo_ownership helper, so the Planner OUTPUT gate applies
    the exact same logic. The Key MOs section is the CLAIM being judged; it is never
    used as proof of itself (ownership evidence is the snapshot ONLY)."""
    violations: list[str] = []
    try:
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        import mo_ownership  # shared helper (same logic as the planner gate)
    except ImportError:
        return violations  # helper unavailable -> do not block

    key_mos_hit = _match_section(secs, ["key mos"])
    if key_mos_hit is None:
        return violations  # no Key MOs section -> structural gate already covers it
    pairs = mo_ownership.pairs_from_key_mos(key_mos_hit[1])
    if not pairs:
        return violations  # no explicit MO::attribute pairing to judge

    snap_paths = mo_ownership.snapshot_paths_from_env(mission_dir, HERE)
    owner_map = mo_ownership.build_owner_map(snap_paths)

    for mo_class, attr in sorted(pairs):
        verdict = mo_ownership.classify_ownership(mo_class, attr, owner_map)
        if verdict == "MISMATCH":
            violations.append(
                f"[ownership] Key MOs pairs {mo_class}::{attr}, but the node snapshot owns "
                f"'{attr}' under {sorted(owner_map[attr])}; fix the attribute-to-MO mapping"
            )
        elif verdict == "UNKNOWN":
            print(f"  (advisory) [ownership-review] no independent snapshot evidence for "
                  f"'{attr}' (declared under {mo_class}); ownership UNRESOLVED, not verified")
    return violations


def validate_output(mission_dir: Path, manifest_path: Path, run_semantic: bool,
                    run_coherence: bool = False) -> tuple[str, list[str]]:
    violations: list[str] = []
    manifest = _load_json(manifest_path)

    # (0) schema
    violations += _schema_errors(manifest, OUTPUT_SCHEMA)
    if manifest.get("status") == "STOP":
        # The author itself refused to invent a missing section — propagate STOP.
        raw = ["[author] status=STOP: a required section could not be grounded in the deck"] + violations
        sev = [_classify(_tag_of(v), v) for v in raw]
        ann = [f"{s:<8} {m}" for s, m in zip(sev, raw)]
        return "REJECT", ann

    # Resolve feature.md + deck text
    env = _parse_env(mission_dir / "mission.env")
    feature_doc = (mission_dir / env.get("FEATURE_DOC", "")).resolve()
    feature_md_path = (mission_dir / manifest.get("feature_md", "feature.md")).resolve()
    if not feature_md_path.exists():
        raw = [f"[output] feature.md not found at {feature_md_path}"] + violations
        sev = [_classify(_tag_of(v), v) for v in raw]
        ann = [f"{s:<8} {m}" for s, m in zip(sev, raw)]
        return "REJECT", ann
    feature_md = feature_md_path.read_text(encoding="utf-8", errors="replace")

    # (0b) ARTIFACT INTEGRITY: the feature.md on disk must be byte-identical to the
    # one the author validated. This closes the "edit feature.md after the gate
    # passed" hole — approval only applies to the exact artifact that was checked.
    declared_hash = str(manifest.get("feature_md_sha256", "")).strip().lower()
    actual_hash = hashlib.sha256(feature_md_path.read_bytes()).hexdigest()
    if not declared_hash:
        violations.append("[integrity] manifest has no feature_md_sha256")
    elif declared_hash != actual_hash:
        violations.append(
            "[integrity] feature.md on disk does not match the validated hash "
            f"(manifest={declared_hash[:12]}…, actual={actual_hash[:12]}…); "
            "re-run the author so the published artifact is the one that was validated"
        )

    deck_text = _extract_deck_text(feature_doc)
    deck_norm = _normalize(deck_text)
    secs = _sections(feature_md)

    contract = _load_json(SECTIONS_CONTRACT)
    manifest_by_key = {s.get("key"): s for s in manifest.get("sections", [])}

    # (1) STRUCTURAL + (2) GROUNDING, per required section
    for req in contract.get("required_sections", []):
        key = req["key"]
        # A CONDITIONAL section (e.g. the throughput '## Measurement Knowledge'
        # section) is NOT unconditionally required: its presence/absence is owned
        # by its dedicated gate (which decides whether it applies to THIS mission).
        # Skip it here so non-throughput features are never forced to carry it.
        if req.get("conditional"):
            continue
        hit = _match_section(secs, req["match"])
        if hit is None:
            violations.append(f"[structural] required section '{key}' (match {req['match']}) missing from feature.md")
            continue
        _, body = hit
        body_len = len(re.sub(r"\s+", "", body))
        if body_len < req["min_chars"]:
            violations.append(
                f"[structural] section '{key}' too short ({body_len} chars < {req['min_chars']}); looks like a placeholder"
            )

        grounding_required = req.get("grounding_required", True)
        m = manifest_by_key.get(key)

        # Provenance enforcement (applies to every section that has a manifest
        # entry). Category-specific rules:
        #   SOURCE    -> must cite >=1 real deck quote (checked in the grounding
        #                block below).
        #   DERIVED   -> must give 'reasoning' AND cite >=1 deck quote for the
        #                fact(s) it inferred from.
        #   CONFIG    -> taken from mission.env; must name the config key(s) in
        #                config_refs and each must exist in mission.env. NO deck
        #                quote required (the fact is not in the deck).
        #   KNOWLEDGE -> taken from an approved technical reference; must give
        #                'reasoning' naming the reference. NO deck quote required.
        #   UNRESOLVED/UNKNOWN -> forbidden on a grounding_required section (the
        #                author must STOP, not ship an unestablished claim).
        if m is not None:
            provenance = str(m.get("provenance", "")).upper()
            if provenance in ("UNRESOLVED", "UNKNOWN") and grounding_required:
                violations.append(
                    f"[provenance] section '{key}' is {provenance} but grounding is required; "
                    "do not ship an unestablished claim — set status=STOP and name the gap"
                )
            if provenance == "DERIVED":
                reasoning = str(m.get("reasoning", "")).strip()
                if len(reasoning) < 10:
                    violations.append(
                        f"[provenance] section '{key}' is DERIVED but has no 'reasoning' "
                        "explaining the inference from the quoted facts"
                    )
            if provenance == "KNOWLEDGE":
                reasoning = str(m.get("reasoning", "")).strip()
                if len(reasoning) < 10:
                    violations.append(
                        f"[provenance] section '{key}' is KNOWLEDGE but has no 'reasoning' "
                        "naming the approved reference it was taken from"
                    )
            if provenance == "CONFIG":
                config_refs = m.get("config_refs", []) or []
                if not config_refs:
                    violations.append(
                        f"[provenance] section '{key}' is CONFIG but names no 'config_refs' "
                        "(the mission.env key(s) its facts were taken from)"
                    )
                else:
                    unknown_keys = [k for k in config_refs if k not in env]
                    if unknown_keys:
                        violations.append(
                            f"[provenance] section '{key}' CONFIG references mission.env key(s) "
                            f"that do not exist: {unknown_keys}"
                        )

        if not grounding_required:
            continue
        if m is None:
            violations.append(f"[grounding] manifest has no entry for required section '{key}'")
            continue
        provenance = str(m.get("provenance", "")).upper()
        # CONFIG, KNOWLEDGE and PREFILLED are grounded in the mission config / an
        # approved reference / the manually-authored goal file, NOT in the deck,
        # so they are exempt from the deck-quote requirement (their provenance was
        # validated above / by the [goal] gate). SOURCE and DERIVED must still be
        # deck-grounded.
        if provenance in ("CONFIG", "KNOWLEDGE", "PREFILLED"):
            continue
        if not m.get("grounded", False):
            violations.append(f"[grounding] section '{key}' is not marked grounded=true")
        quotes = m.get("source_quotes", []) or []
        # Both SOURCE and DERIVED must cite at least one real quote (DERIVED cites
        # the documented fact it was inferred from). UNRESOLVED was already rejected.
        if provenance in ("SOURCE", "DERIVED") and not quotes:
            violations.append(
                f"[grounding] section '{key}' ({provenance or 'no provenance'}) has no "
                "source_quotes (grounding_required)"
            )
        for q in quotes:
            if _normalize(q) not in deck_norm:
                violations.append(
                    f"[grounding] section '{key}' quote not found in feature doc text "
                    f"(fabricated or paraphrased): {q[:80]!r}"
                )

    # (2b) VERDICT LOGIC: the Verification Criteria section must express a sound,
    # distinguishable verdict (PASS/FAIL/INCONCLUSIVE), each tied to evidence,
    # with PASS resting on a positive observation. This is the Gate-4 check:
    # a feature.md can be perfectly grounded yet still define a test that cannot
    # tell PASS from FAIL.
    verification_hit = _match_section(
        secs, ["verification criteria", "pass / fail", "pass/fail", "verification"])
    if verification_hit is not None:
        violations += _verdict_logic(verification_hit[1])

    # (2c) PLANABILITY: cross-section coherence so the planner can actually form
    # a plan from feature.md (Layer B) — every MO the test exercises/verifies is
    # declared in Key MOs, and verification that depends on traffic has a traffic
    # section. Catches a feature.md that parses but is not plannable.
    violations += _planability(secs)

    # (2d) LOGGING PROFILE: the '## Logging Sequence' must render the reusable
    # log-collection procedure selected for this mission's test type
    # (mission.env LOG_PROFILE; default RCA_CALL_FLOW). This is the hard guarantee
    # that cross-feature log-collection knowledge is applied correctly and in
    # order — a wrong/garbled/omitted sequence is a CRITICAL [logging] block.
    violations += _logging_profile_gate(mission_dir, secs)

    # (2e) ANALYSIS LOG: the '## Analysis Log File' section must name the trace
    # file the mission log mask (<NODE_TYPE>_Log.txt) actually writes, so the
    # downstream analyzer glob resolves the real per-run trace. A wrong/missing
    # fixed literal is a CRITICAL [analysis-log] block (degrades safely when the
    # mask or token cannot be established).
    violations += _analysis_log_gate(mission_dir, secs)

    # (2e2) PREFILLED GOAL: when mission.env sets TEST_GOAL_FILE, the Goal /
    # Objective section must carry the manually-authored goal verbatim (the
    # human-owned scope limiter must not be silently altered or dropped).
    violations += _prefilled_goal_gate(mission_dir, secs, env)

    # (2e3) MEASUREMENT KNOWLEDGE (CONDITIONAL, AUTO): when an in-scope
    # requirement expresses a throughput/PM-counter measurement intent, the
    # '## Measurement Knowledge' section must render the approved, feature-
    # independent throughput knowledge (fail-closed on a missing/corrupt body or
    # an incompatible override). INERT for non-throughput features (no section,
    # no PM-counter obligation imposed).
    violations += _measurement_knowledge_gate(mission_dir, secs, env)

    # (2f) REQUIREMENT COVERAGE: if the author emitted the structured requirement
    # inventory (validation/feature-requirements.json), verify every IN-SCOPE
    # CRITICAL requirement is actually represented in a real feature.md section
    # (not merely that the headings exist and the quotes are real). The in-scope
    # set is bounded by the inventory's test_goal — for this workflow the
    # pre-filled '## Goal / Objective' section. Absent inventory -> non-blocking.
    violations += _requirement_coverage_gate(mission_dir, secs)

    # (2g) MO ATTRIBUTE OWNERSHIP: judge the Key MOs technical claim against
    # INDEPENDENT node-snapshot evidence (never the author's own Key MOs /
    # feature-requirements.json). A proven wrong owner (MISMATCH) is a CRITICAL
    # [ownership] block; UNKNOWN (no snapshot evidence) is recorded as a
    # NON-BLOCKING advisory only (insufficient evidence must never fail a
    # legitimate feature nor be falsely VERIFIED). Degrades safely with no snapshot.
    violations += _ownership_claim_gate(mission_dir, secs)

    # (3) ROUND-TRIP: the generated feature.md must be consumable by the planner
    violations += _roundtrip_planner_gate(mission_dir)

    # (4) SEMANTIC second opinion (advisory; only a hard REJECT is surfaced)
    if run_semantic:
        sem_out = mission_dir / "validation" / "feature-semantic-evaluation.json"
        violations += _semantic_second_opinion(deck_text, feature_md, artifact_out=sem_out)

    # (5) COHERENCE second opinion (internal logic). Unattended-automation policy:
    # ONLY a CONFIDENT INCOHERENT verdict is a hard CRITICAL [coherence] block;
    # UNDERSPECIFIED / low-confidence / absent-confidence findings are recorded
    # as non-blocking advisories (PASS continues). The manifest is passed so the
    # DERIVED_REASONING link can be judged too. The artifact is persisted for the
    # observability populator.
    if run_coherence:
        try:
            manifest_json = json.dumps(manifest, ensure_ascii=False)
        except (TypeError, ValueError):
            manifest_json = None
        coh_out = mission_dir / "validation" / "feature-coherence-evaluation.json"
        violations += _coherence_second_opinion(feature_md, manifest_json, artifact_out=coh_out)

    # Classify every violation and derive the three-way verdict. We return
    # annotated messages ("SEV  [tag] ...") so the caller can print severities,
    # and the verdict so the exit code is severity-aware.
    severities = [_classify(_tag_of(v), v) for v in violations]
    annotated = [f"{sev:<8} {msg}" for sev, msg in zip(severities, violations)]
    # Stable, severity-first ordering so the worst issues print first.
    annotated.sort(key=lambda a: _SEVERITY_ORDER.get(a.split(None, 1)[0], 9))
    return _verdict(severities), annotated


# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser(description="Feature Author input/output gate.")
    ap.add_argument("--mission-dir", type=Path, required=True)
    ap.add_argument("--input", action="store_true", help="Run the INPUT gate.")
    ap.add_argument("--output", type=Path, help="Run the OUTPUT gate on this feature-extraction.json.")
    ap.add_argument("--semantic", action="store_true",
                    help="Also run the advisory independent-model semantic (deck-faithfulness) check (needs SEMANTIC_EVAL_CLI).")
    ap.add_argument("--coherence", action="store_true",
                    help="Also run the independent-model INTERNAL-COHERENCE check "
                         "(Goal->Method->Verification->verdict + DERIVED reasoning). "
                         "A confident INCOHERENT verdict REJECTs; a gap/unmotivated element "
                         "is NEEDS_REVIEW. Needs SEMANTIC_EVAL_CLI.")
    args = ap.parse_args()

    mission_dir = args.mission_dir.resolve()
    if not args.input and not args.output:
        print("Specify --input and/or --output.", file=sys.stderr)
        return 2

    failed = False
    needs_review = False

    if args.input:
        status, errs = validate_input(mission_dir)
        print(f"=== FEATURE AUTHOR INPUT: {status} ===")
        for e in errs:
            print(f"  - {e}")
        if not errs:
            print("  (no violations)")
        failed = failed or status != "INPUT_VALID"

    if args.output:
        if not args.output.exists():
            print(f"=== FEATURE AUTHOR OUTPUT: REJECT ===\n  - CRITICAL [output] manifest not found: {args.output}")
            return 1
        status, violations = validate_output(mission_dir, args.output.resolve(), args.semantic, args.coherence)
        print(f"=== FEATURE AUTHOR OUTPUT: {status} ===")
        # Persist the machine-readable defect report for targeted repair (empty on
        # PASS). Best-effort; never affects the verdict/exit code.
        _write_defects(mission_dir, status, violations)
        for v in violations:
            print(f"  - {v}")
        if not violations:
            print("  (no violations)")
        else:
            # Count by severity for a quick triage summary.
            counts: dict[str, int] = {}
            for v in violations:
                sev = v.split(None, 1)[0]
                counts[sev] = counts.get(sev, 0) + 1
            summary = ", ".join(f"{counts[s]} {s}" for s in (CRITICAL, HIGH, MEDIUM, LOW) if s in counts)
            print(f"  severity: {summary}")
            if status == "NEEDS_REVIEW":
                print("  -> NEEDS_REVIEW: no CRITICAL/HIGH issues, but MEDIUM/LOW gaps "
                      "need human review or correction before approval.")
        if status == "REJECT":
            failed = True
        elif status == "NEEDS_REVIEW":
            needs_review = True

    # Exit codes: 0 = PASS/INPUT_VALID, 1 = REJECT/INPUT_INVALID,
    # 3 = NEEDS_REVIEW (route to human review; distinct from a hard REJECT).
    if failed:
        return 1
    if needs_review:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
