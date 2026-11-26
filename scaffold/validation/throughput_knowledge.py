#!/usr/bin/env python3
"""
throughput_knowledge.py — central, code-owned throughput-measurement knowledge
registry access + INTENT-based auto-selection.

Single authoritative source for:
  * the set of VALID throughput-knowledge ids + versions,
  * the INTEGRITY check of each knowledge body (the throughput-measurement
    SKILL.md) against the catalog's recorded sha256,
  * the required_topics[] whose phrases the Feature Author must render into
    feature.md's '## Measurement Knowledge' section, and
  * AUTO-SELECTION: deciding, from the in-scope measurement REQUIREMENTS (not the
    feature name, not LOG_PROFILE alone), whether a mission needs throughput
    knowledge and which id applies.

Design mirrors evidence_profiles.py:
  * FEATURE-INDEPENDENT — this module and the catalog name no feature/MO/counter/
    cell/node/frequency/role/topology/lab.
  * FAIL-CLOSED — a missing/malformed catalog, an unreadable/mismatched body, or
    an unknown id raises ThroughputKnowledgeError. Callers MUST treat that as a
    hard failure, never a silent skip.

Auto-selection policy (per the approved Stage-2 requirements):
  * Detection is INTENT-based: a mission requires throughput knowledge iff an
    IN-SCOPE requirement in validation/feature-requirements.json expresses a
    throughput/PM-counter measurement intent (see _REQUIREMENT_INTENT_RE).
  * LOG_PROFILE is NEVER used on its own to impose a throughput obligation. It
    may only CORROBORATE an intent already detected from requirements.
  * An explicit override (mission.env THROUGHPUT_KNOWLEDGE) is honored for the
    knowledge ID, but it MUST NOT silently override an incompatible situation:
    if an override names knowledge but NO throughput intent is detected, that is
    an INCOMPATIBILITY the caller surfaces (not a silent imposition); if an
    override is set to a value that is not a known id, that is a hard error.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
CATALOG_PATH = HERE / "throughput-knowledge.json"


class ThroughputKnowledgeError(Exception):
    """Raised when the catalog is malformed, a body is unreadable/mismatched, or
    an id is unknown. Callers MUST treat this as fail-closed."""


# INTENT detection: feature-independent regex over an in-scope requirement's
# text. Matches the IDEA of measuring data-plane throughput from PM counters,
# WITHOUT naming any specific counter. Deliberately conservative: it looks for a
# throughput/data-rate measurement coupled with a PM/counter/pget signal, OR an
# explicit throughput+counter phrase. It never keys on a feature name.
_RATE_RE = re.compile(
    r"\b(throughput|bit[\s/_-]?rate|bitrate|data[\s_-]?rate|gbit|mbit|gbps|mbps|bit[\s_-]?per[\s_-]?s)\b",
    re.IGNORECASE,
)
_COUNTER_RE = re.compile(
    r"\b(pm[a-z0-9]*|counter|counters|pget|byte[\s_-]?volume|pdu[\s_-]?vol|vol[dku]l|mac[\s_-]?vol)\b",
    re.IGNORECASE,
)


def _load_catalog(path: Path | None = None) -> dict:
    p = path or CATALOG_PATH
    try:
        cat = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ThroughputKnowledgeError(f"cannot read throughput-knowledge catalog {p}: {exc}") from exc
    kn = cat.get("knowledge")
    if not isinstance(kn, dict) or not kn:
        raise ThroughputKnowledgeError(f"catalog {p} has no 'knowledge' object")
    for kid, entry in kn.items():
        if not isinstance(entry, dict):
            raise ThroughputKnowledgeError(f"knowledge '{kid}' is not an object")
        for field in ("version", "body_file", "body_sha256", "required_topics"):
            if field not in entry:
                raise ThroughputKnowledgeError(f"knowledge '{kid}' missing '{field}'")
        if not isinstance(entry["required_topics"], list) or not entry["required_topics"]:
            raise ThroughputKnowledgeError(
                f"knowledge '{kid}' 'required_topics' must be a non-empty list")
        for t in entry["required_topics"]:
            if not isinstance(t, dict) or "phrase" not in t or "id" not in t:
                raise ThroughputKnowledgeError(
                    f"knowledge '{kid}' has a malformed required_topics entry: {t!r}")
    return cat


def known_knowledge_ids(path: Path | None = None) -> list[str]:
    return sorted(_load_catalog(path)["knowledge"].keys())


def default_knowledge_id(path: Path | None = None) -> str:
    cat = _load_catalog(path)
    d = cat.get("default_knowledge")
    if d not in cat["knowledge"]:
        raise ThroughputKnowledgeError(f"default_knowledge '{d}' is not a defined knowledge id")
    return d


def get_knowledge(knowledge_id: str, path: Path | None = None) -> dict:
    """Return the validated knowledge entry (id/version/title/required_topics +
    resolved body path), or FAIL CLOSED on an unknown id."""
    cat = _load_catalog(path)
    kn = cat["knowledge"]
    if knowledge_id not in kn:
        raise ThroughputKnowledgeError(
            f"unknown throughput_knowledge id '{knowledge_id}' (known: {sorted(kn)})")
    entry = kn[knowledge_id]
    body_path = (HERE / entry["body_file"]).resolve()
    return {
        "id": knowledge_id,
        "version": str(entry["version"]),
        "title": entry.get("title", knowledge_id),
        "skill": entry.get("skill", knowledge_id),
        "body_file": body_path,
        "body_sha256": str(entry["body_sha256"]).strip().lower(),
        "required_topics": list(entry["required_topics"]),
        "applies_when": entry.get("applies_when", ""),
    }


def verify_integrity(knowledge_id: str, path: Path | None = None) -> dict:
    """Load the knowledge entry AND verify its body file exists and its sha256
    matches the catalog. FAIL CLOSED on any mismatch. Returns the entry dict plus
    'actual_sha256' on success."""
    entry = get_knowledge(knowledge_id, path)
    bp = entry["body_file"]
    if not bp.exists():
        raise ThroughputKnowledgeError(
            f"knowledge '{knowledge_id}' body file not found: {bp}")
    try:
        actual = hashlib.sha256(bp.read_bytes()).hexdigest()
    except OSError as exc:
        raise ThroughputKnowledgeError(
            f"knowledge '{knowledge_id}' body file unreadable ({bp}): {exc}") from exc
    if actual != entry["body_sha256"]:
        raise ThroughputKnowledgeError(
            f"knowledge '{knowledge_id}' body INTEGRITY mismatch: catalog="
            f"{entry['body_sha256'][:12]}… actual={actual[:12]}… ({bp}); the knowledge "
            "body was changed without updating the catalog sha256")
    entry["actual_sha256"] = actual
    return entry


def required_phrases(knowledge_id: str, path: Path | None = None) -> list[str]:
    """The phrases that must be present in feature.md's '## Measurement Knowledge'
    section for this knowledge id."""
    return [str(t["phrase"]) for t in get_knowledge(knowledge_id, path)["required_topics"]]


# --------------------------------------------------------------------------- #
# Auto-selection from the in-scope requirement inventory.
# --------------------------------------------------------------------------- #
def _inventory_has_throughput_intent(inventory: dict) -> tuple[bool, list[str]]:
    """Return (intent_detected, matched_requirement_ids). Intent requires an
    IN-SCOPE requirement whose statement expresses a throughput/data-rate
    measurement AND a PM/counter/pget signal. Out-of-scope requirements are
    ignored (the Goal scope limiter governs). Feature-independent."""
    matched: list[str] = []
    for req in (inventory or {}).get("requirements", []) or []:
        if not bool(req.get("in_scope", False)):
            continue
        text = " ".join([
            str(req.get("statement", "")),
            " ".join(str(x) for x in req.get("source_refs", []) or []),
            " ".join(str(o.get("statement", "")) for o in req.get("obligations", []) or []),
        ])
        if _RATE_RE.search(text) and _COUNTER_RE.search(text):
            matched.append(str(req.get("id", "?")))
    return (len(matched) > 0, matched)


def detect_requirement(
    inventory_path: Path | str,
    *,
    explicit_override: str | None = None,
    log_profile: str | None = None,
    catalog_path: Path | None = None,
) -> dict:
    """Decide whether throughput knowledge is REQUIRED for this mission and which
    id applies. INTENT-based (requirements), never feature-name based, never
    LOG_PROFILE-alone based.

    Returns a dict:
      {
        "required": bool,               # knowledge must be present + rendered
        "knowledge_id": str | None,     # the id to render (when required)
        "matched_requirements": [ids],  # in-scope reqs that triggered detection
        "source": "REQUIREMENTS" | "OVERRIDE" | "NONE",
        "log_profile_corroborates": bool,
        "incompatibility": str | None,  # set when an override conflicts; NEVER
                                        # silently applied — caller surfaces it
      }

    Raises ThroughputKnowledgeError (fail-closed) only for a structurally
    unreadable catalog or an override naming an UNKNOWN id. A missing/unreadable
    inventory yields required=False (no intent can be established -> do not
    impose), which the caller may still treat as non-blocking.
    """
    # Load inventory (missing/broken -> no detectable intent).
    inv: dict = {}
    try:
        p = Path(inventory_path)
        if p.exists() and p.stat().st_size:
            inv = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        inv = {}

    intent, matched = _inventory_has_throughput_intent(inv)
    lp = (log_profile or "").strip().upper()
    lp_corroborates = bool(intent) and lp == "THROUGHPUT_SHORT"

    ov = (explicit_override or "").strip()
    result = {
        "required": False,
        "knowledge_id": None,
        "matched_requirements": matched,
        "source": "NONE",
        "log_profile_corroborates": lp_corroborates,
        "incompatibility": None,
    }

    if ov and ov.upper() not in ("", "AUTO", "NONE"):
        # Explicit override names a specific id -> it must be a KNOWN id.
        if ov not in known_knowledge_ids(catalog_path):
            raise ThroughputKnowledgeError(
                f"mission.env THROUGHPUT_KNOWLEDGE='{ov}' is not a known knowledge id "
                f"(known: {known_knowledge_ids(catalog_path)})")
        result["knowledge_id"] = ov
        result["required"] = True
        result["source"] = "OVERRIDE"
        if not intent:
            # Do NOT silently override: the override asks for throughput knowledge
            # but no in-scope requirement expresses a throughput measurement
            # intent. Surface the incompatibility for the caller to decide.
            result["incompatibility"] = (
                f"THROUGHPUT_KNOWLEDGE='{ov}' is set but no in-scope requirement expresses a "
                "throughput/PM-counter measurement intent; refusing to silently impose "
                "throughput knowledge on an incompatible mission")
        return result

    # No specific override (or AUTO/NONE): pure intent-based auto-selection.
    if intent:
        result["required"] = True
        result["knowledge_id"] = default_knowledge_id(catalog_path)
        result["source"] = "REQUIREMENTS"
    return result


def _main(argv: list[str]) -> int:
    """CLI: validate the catalog + integrity, or run detection on a mission.

    Usage:
      throughput_knowledge.py                      # validate catalog + all bodies
      throughput_knowledge.py --knowledge ID       # resolve + integrity-check one id
      throughput_knowledge.py --detect MISSION_DIR # run auto-selection on a mission
    Exit: 0 ok, 3 fail-closed, 2 usage.
    """
    import argparse
    import sys

    ap = argparse.ArgumentParser(description="Throughput-knowledge registry + detection.")
    ap.add_argument("--knowledge", default=None, help="Resolve + integrity-check this id.")
    ap.add_argument("--detect", default=None, help="Mission dir to run auto-selection on.")
    args = ap.parse_args(argv)
    try:
        if args.detect:
            md = Path(args.detect).resolve()
            env = {}
            envp = md / "mission.env"
            if envp.exists():
                for line in envp.read_text(encoding="utf-8", errors="replace").splitlines():
                    s = line.strip()
                    if not s or s.startswith("#") or "=" not in s:
                        continue
                    k, _, v = s.partition("=")
                    env[k.strip()] = v.strip().strip('"').strip("'")
            det = detect_requirement(
                md / "validation" / "feature-requirements.json",
                explicit_override=env.get("THROUGHPUT_KNOWLEDGE"),
                log_profile=env.get("LOG_PROFILE"),
            )
            print(json.dumps(det, indent=2))
            if det.get("required"):
                verify_integrity(det["knowledge_id"])
                print(f"integrity OK for '{det['knowledge_id']}'")
            return 0

        ids = known_knowledge_ids()
        print("catalog OK; knowledge=" + ", ".join(ids) + f"; default={default_knowledge_id()}")
        targets = [args.knowledge] if args.knowledge else ids
        for kid in targets:
            entry = verify_integrity(kid)
            print(f"  {kid}@{entry['version']} integrity OK "
                  f"({len(entry['required_topics'])} topics)")
    except ThroughputKnowledgeError as exc:
        print(f"THROUGHPUT-KNOWLEDGE ERROR (fail-closed): {exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_main(sys.argv[1:]))
