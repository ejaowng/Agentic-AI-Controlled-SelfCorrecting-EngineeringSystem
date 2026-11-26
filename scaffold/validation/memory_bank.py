#!/usr/bin/env python3
"""
Episodic Memory Bank (workflow §1.2 / §1.4 / §RCA.-1 / §(6)).

Role in the architecture
-------------------------
A local, advisory episodic-memory store that wraps AROUND the existing workflow. It is NEVER an
authority: it serves candidates and stores validated episodes; the orchestrator (deterministic)
owns filtering, reranking, applicability, contradiction, and what an agent finally sees. This module
provides the mechanics only — bootstrap/health, store, and Top-K -> deterministic rerank -> Top-20.

Graceful degradation (MANDATORY — memory is never a single point of failure)
---------------------------------------------------------------------------
- Preferred backend: ChromaDB + sentence-transformers embeddings (if installed).
- Fallback backend: a dependency-free local JSON store with a deterministic lexical similarity
  (token Jaccard). This keeps the workflow EXECUTABLE with no external packages.
- Any store/embedding failure => available=false, and the caller skips retrieval and proceeds.

Deterministic rerank (orchestrator-owned; the LLM computes none of this)
------------------------------------------------------------------------
    rerank = 0.40*similarity + 0.20*feature_match + 0.15*failure_type_match
           + 0.15*mo_match    + 0.10*resolution_validated
CONTRADICTED / NOT_APPLICABLE candidates are excluded from the Top-20 regardless of similarity.

Live-state contradiction detection (workflow §RCA.-1)
-----------------------------------------------------
When the orchestrator supplies current MO/attribute readings via --live-state, each candidate whose
historical VALIDATED fix targets a parameter that is ALREADY at its resolved value now is labelled
CONTRADICTED (with a reason) and excluded. `live_state > episodic_memory` always: memory never
overrides a current reading. The same check backs the standalone `applicability` record.

CLI
---
  python3 memory_bank.py health   --store results/memory [--out results/memory/health.json] \
        [--sync-metrics results/metrics.json]
  python3 memory_bank.py store     --store results/memory --episode results/memory/episode-candidate.json
  python3 memory_bank.py retrieve  --store results/memory --consumer rca \
        --query-file results/memory/rca-query.json [--top-k 10] \
        [--live-state results/memory/live-state.json] [--out results/memory/rca-retrieved.json]
  python3 memory_bank.py applicability --store results/memory --consumer rca \
        [--memory-ids EP-1 EP-2] [--live-state results/memory/live-state.json] \
        [--out results/memory/rca-applicability.json]
  python3 memory_bank.py build-query --consumer planner --mission results/mission.json \
        --planner-input results/test-planner-input.json [--out results/memory/planner-query.json]
  python3 memory_bank.py build-query --consumer rca --mission results/mission.json \
        --analyzer-output results/test-analyzer-output.json \
        --rca-input results/test-rca-analyzer-input.json [--out results/memory/rca-query.json]

Exit codes: 0 always (PASSIVE — this layer never blocks the workflow).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
from pathlib import Path

RERANK_WEIGHTS = {
    "similarity": 0.40,
    "feature_match": 0.20,
    "failure_type_match": 0.15,
    "mo_match": 0.15,
    "resolution_validated": 0.10,
}
TOP_N_SELECT = 20

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall((text or "").lower()))


def _jaccard(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    return round(inter / union, 6) if union else 0.0


# ---------------------------------------------------------------------------
# Backend: dependency-free local JSON store (always works).
# A ChromaDB backend can be layered on later without changing the CLI contract.
# ---------------------------------------------------------------------------
class LocalJsonStore:
    backend = "local_json"

    def __init__(self, store_dir: Path):
        self.store_dir = store_dir
        self.episodes_path = store_dir / "episodes.jsonl"

    def bootstrap(self) -> tuple[bool, str | None]:
        try:
            self.store_dir.mkdir(parents=True, exist_ok=True)
            if not self.episodes_path.exists():
                self.episodes_path.touch()
            return True, None
        except OSError as exc:
            return False, f"local_json bootstrap failed: {exc}"

    def count(self) -> int:
        if not self.episodes_path.exists():
            return 0
        with self.episodes_path.open(encoding="utf-8") as fh:
            return sum(1 for line in fh if line.strip())

    def all_episodes(self) -> list[dict]:
        out: list[dict] = []
        if not self.episodes_path.exists():
            return out
        with self.episodes_path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return out

    def add(self, episode: dict) -> None:
        with self.episodes_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(episode) + "\n")


def _episode_text(ep: dict) -> str:
    """Flatten the retrieval-relevant fields into one searchable string."""
    parts: list[str] = []
    m = ep.get("mission", {}) or {}
    parts.append(m.get("feature", ""))
    parts.extend(m.get("relevant_mos", []) or [])
    f = ep.get("failure", {}) or {}
    parts.append(f.get("classification", ""))
    parts.extend(f.get("symptoms", []) or [])
    for o in ep.get("observed_evidence", []) or []:
        parts.append(o.get("observation", ""))
    parts.append((ep.get("root_cause", {}) or {}).get("description", ""))
    parts.append(ep.get("lesson", ""))
    return " ".join(p for p in parts if p)


def bootstrap(store_dir: Path) -> dict:
    store = LocalJsonStore(store_dir)
    store_ok, err = store.bootstrap()
    # Embeddings: the fallback lexical scorer is always available, so embedding_ok mirrors store_ok
    # in the dependency-free path. A future ChromaDB path would probe the embedding service here.
    embedding_ok = store_ok
    return {
        "available": bool(store_ok and embedding_ok),
        "backend": store.backend,
        "store_ok": store_ok,
        "embedding_ok": embedding_ok,
        "store_path": str(store_dir),
        "episode_count": store.count() if store_ok else None,
        "bootstrap_error": err,
        "checked_at": _now(),
    }


def _match_bool(qval, evals) -> bool:
    if not qval:
        return False
    if isinstance(evals, (list, set, tuple)):
        return qval in evals
    return qval == evals


# ---------------------------------------------------------------------------
# Live-state contradiction detection (workflow §RCA.-1 "Memory Contradiction
# Detection"). DETERMINISTIC + orchestrator-owned — the LLM computes nothing here.
#
# Governing rule: episodic memory is advisory historical evidence, NOT authoritative
# system state. `live_state` always overrides episodic memory. A historical validated
# fix that targets a parameter which is ALREADY at its resolved value now teaches us
# nothing actionable — reusing it would be a no-op or, worse, mask the real cause. Such
# a memory is CONTRADICTED and MUST be excluded from selection regardless of similarity.
#
# `live_state` is a flat mapping of current MO/attribute readings the orchestrator has
# already read from the node, e.g.:
#   { "NRCellRelation.isRemoveAllowed": "true",
#     "connModeUeAllowedToBarredCellType": "NONE",
#     "NRSectorCarrier=26.configuredMaxTxPower": 400 }
# Keys are matched case-insensitively; either "MO.attr" or a bare attribute name works.
# ---------------------------------------------------------------------------
def _norm_key(key: str) -> str:
    return (key or "").strip().lower()


def _norm_val(val) -> str:
    return str(val).strip().lower()


def _live_lookup(live_state: dict, target: str):
    """Find a live reading for `target`, matching on full 'MO.attr', a bare attribute
    suffix, or a bare-MO prefix. Returns the reading (as-is) or a sentinel when absent.

    Matching (case-insensitive):
      * exact key match ('connModeUeAllowedToBarredCellType' or 'MO.attr');
      * suffix match, so an episode naming a bare attribute matches a live 'MO.attr' key;
      * MO-prefix match, so an episode naming a bare MO (e.g. 'NRCellRelation') matches ANY
        live key for that MO (e.g. 'NRCellRelation.isRemoveAllowed') — the MO is present now.
    """
    if not live_state:
        return _MISSING
    nt = _norm_key(target)
    norm = {_norm_key(k): v for k, v in live_state.items()}
    if nt in norm:
        return norm[nt]
    for k, v in norm.items():
        # bare-attr episode vs 'MO.attr' live key, or vice-versa
        if k.endswith("." + nt) or nt.endswith("." + k):
            return v
        # bare-MO episode vs 'MO.attr' live key (MO present in current state)
        if "." not in nt and k.split(".", 1)[0] == nt:
            return v
    return _MISSING


_MISSING = object()


def _assess_applicability(ep: dict, live_state: dict) -> tuple[str, str | None, str | None]:
    """Return (applicability, contradiction_reason, action) for one episode vs live state.

    Precedence:
      1. A stored trust status of CONTRADICTED/DEPRECATED is honoured first.
      2. If live_state is provided AND the episode's validated fix targets a parameter
         whose live value already equals the historical resolved value, the memory is
         CONTRADICTED (the fix is already in place — do not reuse it).
      3. Otherwise APPLICABLE.
    """
    trust = (ep.get("trust", {}) or {}).get("status", "CANDIDATE")
    if trust in ("CONTRADICTED", "DEPRECATED"):
        return "NOT_APPLICABLE", None, "Do not reuse: episode trust status is %s." % trust

    if not live_state:
        return "APPLICABLE", None, None

    resolution = ep.get("resolution", {}) or {}
    # Only a VALIDATED resolution carries a reusable "target state". Compare each affected
    # MO/param against live state; a match means the fix is already applied.
    if resolution.get("validation_status") == "PASS":
        for target in resolution.get("affected_mos", []) or []:
            live_val = _live_lookup(live_state, target)
            if live_val is _MISSING:
                continue
            # Historical resolved values may be recorded as {mo: value} pairs; when only a
            # target name is stored we treat the mere presence of that MO in live_state as
            # evidence the environment already differs from the failing state.
            resolved_map = resolution.get("resolved_values", {}) or {}
            expected = _live_lookup(resolved_map, target)
            if expected is _MISSING:
                reason = (
                    "Historical validated fix targeted '%s', which is present/configured in the "
                    "current live state — the failing precondition no longer holds." % target
                )
                return "CONTRADICTED", reason, "Do not reuse historical fix."
            if _norm_val(live_val) == _norm_val(expected):
                reason = (
                    "Historical fix set '%s' to '%s', but current live state already shows '%s' "
                    "— parameter is already correct." % (target, expected, live_val)
                )
                return "CONTRADICTED", reason, "Do not reuse historical fix."

    return "APPLICABLE", None, None


def retrieve(store_dir: Path, consumer: str, query: dict, top_k: int,
             live_state: dict | None = None) -> dict:
    started = _dt.datetime.now()
    store = LocalJsonStore(store_dir)
    q_text = query.get("text", "")
    q_feature = query.get("feature")
    q_ftype = query.get("failure_type")
    q_mos = set(query.get("mos", []) or [])

    scored: list[dict] = []
    ep_by_id: dict[str, dict] = {}
    for ep in store.all_episodes():
        ep_by_id[ep.get("memory_id")] = ep
        m = ep.get("mission", {}) or {}
        sim = _jaccard(q_text, _episode_text(ep))
        feature_match = _match_bool(q_feature, m.get("feature"))
        failure_type_match = _match_bool(q_ftype, (ep.get("failure", {}) or {}).get("classification"))
        ep_mos = set(m.get("relevant_mos", []) or [])
        mo_match = bool(q_mos & ep_mos)
        resolution_validated = bool((ep.get("resolution", {}) or {}).get("validation_status") == "PASS")
        rerank = round(
            RERANK_WEIGHTS["similarity"] * sim
            + RERANK_WEIGHTS["feature_match"] * (1.0 if feature_match else 0.0)
            + RERANK_WEIGHTS["failure_type_match"] * (1.0 if failure_type_match else 0.0)
            + RERANK_WEIGHTS["mo_match"] * (1.0 if mo_match else 0.0)
            + RERANK_WEIGHTS["resolution_validated"] * (1.0 if resolution_validated else 0.0),
            6,
        )
        # Deterministic applicability: stored-trust exclusion PLUS a live-state
        # contradiction check when the orchestrator supplied current MO readings.
        applicability, contradiction_reason, _action = _assess_applicability(ep, live_state or {})
        scored.append({
            "memory_id": ep.get("memory_id"),
            "similarity": sim,
            "feature_match": feature_match,
            "failure_type_match": failure_type_match,
            "mo_match": mo_match,
            "resolution_validated": resolution_validated,
            "evidence_quality": (ep.get("trust", {}) or {}).get("evidence_quality"),
            "applicability": applicability,
            "contradiction_reason": contradiction_reason,
            "rerank_score": rerank,
        })

    # Top-K by similarity first (semantic candidate stage), then deterministic rerank + filter -> Top-20.
    scored.sort(key=lambda c: c["similarity"], reverse=True)
    candidates = scored[: max(top_k, TOP_N_SELECT)]
    applicable = [c for c in candidates if c["applicability"] == "APPLICABLE"]
    applicable.sort(key=lambda c: c["rerank_score"], reverse=True)
    selected = [c["memory_id"] for c in applicable[:TOP_N_SELECT]]

    # selected_details: carry each selected memory's type + lesson so the input
    # generators can inject the lessons into the agent's working context (#4) and
    # the attention gate can detect constraint-type / REJECTED_FIX lessons — without
    # re-reading the store. Feature-independent (no feature-specific content).
    selected_details = []
    for mid in selected:
        ep = ep_by_id.get(mid, {}) or {}
        selected_details.append({
            "memory_id": mid,
            "memory_type": ep.get("memory_type"),
            "lesson": ep.get("lesson", ""),
        })

    latency_ms = round((_dt.datetime.now() - started).total_seconds() * 1000, 3)
    return {
        "consumer": consumer,
        "query": {
            "text": q_text,
            "feature": q_feature,
            "release": query.get("release"),
            "failure_type": q_ftype,
            "mos": sorted(q_mos),
        },
        "candidates": candidates,
        "selected": selected,
        "selected_details": selected_details,
        "retrieval_latency_ms": latency_ms,
        "computed_at": _now(),
    }


def applicability_record(store_dir: Path, consumer: str, memory_ids: list[str],
                         live_state: dict | None) -> dict:
    """Emit a standalone applicability/contradiction record (memory-applicability-schema.json)
    for the given memory ids vs current live state (§RCA.-1)."""
    store = LocalJsonStore(store_dir)
    by_id = {ep.get("memory_id"): ep for ep in store.all_episodes()}
    wanted = memory_ids or list(by_id.keys())
    assessments: list[dict] = []
    for mid in wanted:
        ep = by_id.get(mid)
        if ep is None:
            assessments.append({
                "memory_id": mid,
                "applicability": "NOT_APPLICABLE",
                "reason": "Memory id not found in the store.",
                "action": "Do not reuse (unknown episode).",
            })
            continue
        applic, reason, action = _assess_applicability(ep, live_state or {})
        if reason is None:
            reason = ("No live-state contradiction detected; still validate against current "
                      "live state before acting." if applic == "APPLICABLE"
                      else "Excluded per stored trust status.")
        assessments.append({
            "memory_id": mid,
            "applicability": applic,
            "reason": reason,
            "action": action,
        })
    return {"consumer": consumer, "assessments": assessments, "computed_at": _now()}


# ---------------------------------------------------------------------------
# Query builders (workflow §1.4 Planner / §RCA.-1 RCA). DETERMINISTIC assembly of a
# retrieval query from real run artifacts — the two consumers ask DIFFERENT questions:
#   * Planner : "what should I avoid / verify before executing this test?"
#   * RCA     : a failure-signature — "given these observed symptoms, what happened before?"
# Output conforms to memory-retrieval-schema.json -> query. Missing artifacts degrade
# gracefully (fields become null / empty); the builder never raises.
# ---------------------------------------------------------------------------
def _safe_load(path: Path | None) -> dict:
    if not path:
        return {}
    try:
        return _load_json(path)
    except (OSError, json.JSONDecodeError):
        return {}


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _first(*vals):
    for v in vals:
        if v:
            return v
    return None


# Feature-independent MO / attribute token extraction from free text. Matches
# 3GPP/Ericsson MO-class shapes (mixed-case class, optionally with =<id>, e.g.
# NRCellDU=1517115_3001_0001_11, NRSectorCarrier=27, UeMCCellProfile=Default) and
# lowerCamelCase attribute names (e.g. connModeUeAllowedToBarredCellType,
# cellBarred, configuredMaxTxPower). No feature-specific names are hardcoded.
# Deliberately MIXED-case only, so ALL-CAPS English words (WAS, AND, NOT, EMPTY,
# F1AP) and acronyms are NOT mistaken for MO tokens.
_MO_CLASS_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9]{2,}(?:=[^\s,;)\"']+)?)\b")
_ATTR_RE = re.compile(r"\b([a-z][a-zA-Z]{2,}[A-Z][a-zA-Z]{2,})\b")  # lowerCamelCase, >=1 hump


def _parse_mo_tokens(text) -> list[str]:
    """Extract MO-class and attribute tokens from free text (feature-independent).

    A candidate qualifies as an MO-class token only if it is MIXED-case — has at
    least one lowercase AND at least two uppercase letters (e.g. NRCellDU,
    UeMCCellProfile, NRSectorCarrier), optionally with an =<id> suffix. This keeps
    genuine MO classes while excluding ALL-CAPS words/acronyms (WAS, AND, NOT,
    EMPTY, F1AP) and plain words. Attribute names are lowerCamelCase."""
    s = str(text or "")
    out: list[str] = []
    for tok in _MO_CLASS_RE.findall(s):
        head = tok.split("=", 1)[0]
        uppers = sum(ch.isupper() for ch in head)
        lowers = sum(ch.islower() for ch in head)
        if uppers >= 2 and lowers >= 1:
            out.append(tok)
    out += _ATTR_RE.findall(s)
    # de-dup, preserve order, cap to keep the query focused
    seen, uniq = set(), []
    for t in out:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq[:12]


def build_planner_query(mission: dict, planner_input: dict) -> dict:
    """'What should I avoid/verify?' — feature + objective + relevant MOs + constraints.

    Robust to the REAL test-planner-input.json shape: objective lives under
    feature_definition.test_objective; MOs under mo_dependencies[].mo_name; it also
    still accepts the older flat keys. Degenerate empty queries (mos=[]) were caused
    by reading only the flat keys, which the generated manifest does not use."""
    feature = _first(mission.get("feature"), planner_input.get("feature"))
    release = _first(mission.get("release"), planner_input.get("release"))
    fdef = planner_input.get("feature_definition") or {}
    objective = _first(
        planner_input.get("objective"),
        planner_input.get("test_objective"),
        fdef.get("test_objective"),
        (planner_input.get("mission") or {}).get("objective"),
    )
    expected = fdef.get("expected_behavior")
    # MOs: flat keys + mo_dependencies[].mo_name + any MO tokens in the dependency chain
    mo_dep_names = [m.get("mo_name") for m in (planner_input.get("mo_dependencies") or []) if isinstance(m, dict)]
    mos = list(dict.fromkeys(
        x for x in (
            (mission.get("relevant_mos") or [])
            + (planner_input.get("relevant_mos") or [])
            + (planner_input.get("mos") or [])
            + mo_dep_names
        ) if x
    ))
    constraints = planner_input.get("constraints") or planner_input.get("current_constraints") or []
    if isinstance(constraints, dict):
        constraints = ["%s=%s" % (k, v) for k, v in constraints.items()]
    text_parts = [
        feature and ("Feature: %s" % feature),
        objective and ("Objective: %s" % objective),
        expected and ("Expected: %s" % expected),
        mos and ("Relevant MOs: %s" % ", ".join(mos)),
        constraints and ("Constraints: %s" % "; ".join(map(str, constraints))),
        "What should I avoid or verify before executing this test?",
    ]
    return {
        "text": " | ".join(p for p in text_parts if p) or "test planning",
        "feature": feature,
        "release": release,
        "failure_type": None,
        "mos": mos,
    }


def build_rca_query(mission: dict, analyzer_output: dict, rca_input: dict) -> dict:
    """A failure-signature: symptoms + observed evidence + failed commands + MO state.

    Robust to the REAL test-analyzer output (results.json) shape: the signature is
    built from the analyzer verdict, claims[].claim, and claims[].evidence[].observation
    (plus any legacy symptoms/observed_evidence keys). Affected MOs are parsed out of
    the claim/evidence text when no explicit affected_mos list exists. This replaces
    the degenerate 'failure signature' / mos=[] query that only matched the feature name."""
    feature = _first(mission.get("feature"), rca_input.get("feature"))
    release = _first(mission.get("release"), rca_input.get("release"))
    failure_type = _first(
        (rca_input.get("failure") or {}).get("classification"),
        analyzer_output.get("failure_type"),
        analyzer_output.get("verdict"),          # FAIL / INCONCLUSIVE — the coarse signature
        rca_input.get("failure_type"),
    )

    # Symptoms: real analyzer claims + their evidence observations, plus legacy keys.
    claims = [c for c in (analyzer_output.get("claims") or []) if isinstance(c, dict)]
    claim_texts = [c.get("claim") for c in claims if c.get("claim")]
    evidence_obs = [
        e.get("observation")
        for c in claims for e in (c.get("evidence") or []) if isinstance(e, dict) and e.get("observation")
    ]
    symptoms = (
        (analyzer_output.get("symptoms") or [])
        + claim_texts
        + evidence_obs
        + [o.get("observation") for o in (analyzer_output.get("observed_evidence") or []) if isinstance(o, dict)]
        + (rca_input.get("symptoms") or [])
    )
    if analyzer_output.get("notes"):
        symptoms.append(analyzer_output["notes"])

    failed_cmds = [
        c.get("command") if isinstance(c, dict) else c
        for c in (rca_input.get("failed_commands") or analyzer_output.get("failed_commands") or [])
    ]

    # Affected MOs: explicit lists + MO tokens parsed from the claim/evidence text.
    parsed_mos: list[str] = []
    for t in claim_texts + evidence_obs:
        parsed_mos += _parse_mo_tokens(t)
    mos = list(dict.fromkeys(
        x for x in (
            (mission.get("relevant_mos") or [])
            + (analyzer_output.get("affected_mos") or [])
            + (rca_input.get("mos") or [])
            + parsed_mos
        ) if x
    ))

    # Keep the signature focused: cap symptom bits so the query text is a signature,
    # not the whole analysis.
    sig_syms = [s.strip() for s in symptoms if s and s.strip()][:6]
    signature_bits = (
        ([("verdict: %s" % analyzer_output.get("verdict"))] if analyzer_output.get("verdict") else [])
        + sig_syms
        + [("failed: %s" % c) for c in failed_cmds if c][:4]
    )
    return {
        "text": " + ".join(signature_bits) or "failure signature",
        "feature": feature,
        "release": release,
        "failure_type": failure_type,
        "mos": mos,
    }


def build_coder_query(mission: dict, planner_output: dict) -> dict:
    """ADVISORY execution query for the Test Coder: 'what execution pitfalls should I
    avoid when running this plan?' Built from the feature + the plan's MOs, traffic
    and logging steps. Advisory only — there is NO blocking attention gate for the
    Coder (the command sub-loop is speed-critical)."""
    feature = _first(mission.get("feature"), planner_output.get("feature"))
    release = _first(mission.get("release"), planner_output.get("release"))
    objective = _first(planner_output.get("objective"), (mission or {}).get("objective"))
    mo_dep_names = [m.get("mo_name") for m in (planner_output.get("mo_dependencies") or []) if isinstance(m, dict)]
    step_refs = [
        s.get("mo_ref") for s in (planner_output.get("test_steps") or [])
        if isinstance(s, dict) and s.get("mo_ref")
    ]
    mos = list(dict.fromkeys(x for x in (
        (mission.get("relevant_mos") or []) + mo_dep_names
        + [t for r in step_refs for t in _parse_mo_tokens(r)]
    ) if x))
    # Execution-flavoured hints: pull traffic/logging-ish actions from the steps.
    actions = [
        _norm(s.get("action"))[:80]
        for s in (planner_output.get("test_steps") or []) if isinstance(s, dict)
        and re.search(r"iperf|traffic|airplane|attach|log|termux|rdt|lock|set ", _norm(s.get("action")), re.I)
    ]
    text_parts = [
        feature and ("Feature: %s" % feature),
        objective and ("Objective: %s" % objective),
        mos and ("MOs to configure: %s" % ", ".join(mos[:12])),
        actions and ("Execution steps: %s" % " | ".join(actions[:6])),
        "What execution pitfalls (MO set/encoding, RDT/Termux focus, logging order, traffic) should I avoid?",
    ]
    return {
        "text": " | ".join(p for p in text_parts if p) or "test execution",
        "feature": feature,
        "release": release,
        "failure_type": None,
        "mos": mos,
    }


def build_author_query(mission: dict, author_input: dict) -> dict:
    """ADVISORY authoring query for the Feature Author: 'how were similar features
    authored, and what Evidence Authority / verification layers did they declare?'
    Advisory only — NO attention gate, and memory NEVER satisfies grounding (the
    Feature Author gate still requires verbatim deck quotes)."""
    feature = _first(mission.get("feature"), author_input.get("feature"), (author_input or {}).get("feature_name"))
    release = _first(mission.get("release"), author_input.get("release"))
    text_parts = [
        feature and ("Feature: %s" % feature),
        "How were similar features' sections authored — especially the Evidence Authority "
        "layers, verification criteria, and logging profile — and what authoring pitfalls to avoid?",
    ]
    return {
        "text": " | ".join(p for p in text_parts if p) or "feature authoring",
        "feature": feature,
        "release": release,
        "failure_type": None,
        "mos": [],
    }


def _write(out: Path | None, doc: dict) -> None:
    txt = json.dumps(doc, indent=2)
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(txt + "\n", encoding="utf-8")
    print(txt)


def _write_lessons_md(record_out: Path, consumer: str, rec: dict) -> None:
    """Write a prominent, agent-facing '<consumer>-lessons.md' next to the retrieval
    record (#4). Lists the selected Top-20 lessons the agent must address/consider.
    Consumer-aware: planner/rca have a blocking attention gate ("Lessons you MUST
    address"); coder/author are advisory ("Lessons to consider"). Empty selection
    => a short 'no applicable memory' note (never an error)."""
    details = rec.get("selected_details") or []
    selected = rec.get("selected") or []
    gated = consumer in ("planner", "rca")  # these have a blocking attention gate
    title = "Lessons you MUST address" if gated else "Lessons to consider (advisory)"
    md = ["# Episodic Memory — %s (%s)" % (title, consumer), ""]
    if not selected:
        md.append("No applicable episodic memory was selected for this run "
                  "(empty bank or none passed relevance/applicability). Proceed normally.")
    else:
        if gated:
            md.append("For EACH lesson below, the output must carry a `memory_considerations[]` "
                      "entry: apply it (applicable=true + application + reflected_in) or dismiss it "
                      "(applicable=false + reason). This is enforced by the memory-attention gate.")
        else:
            md.append("These are ADVISORY lessons from similar past runs — consider them while "
                      "working. There is no attention gate for this agent, and memory NEVER "
                      "replaces this run's own grounding/evidence.")
        md.append("")
        by_id = {d.get("memory_id"): d for d in details if isinstance(d, dict)}
        for mid in selected:
            d = by_id.get(mid, {})
            md.append("## %s  (%s)" % (mid, d.get("memory_type") or "?"))
            md.append((d.get("lesson") or "(no lesson text stored)").strip())
            md.append("")
    out_md = record_out.with_name("%s-lessons.md" % consumer)
    try:
        out_md.write_text("\n".join(md) + "\n", encoding="utf-8")
    except OSError:
        pass  # best-effort; never fatal


def _sync_metrics_memory(metrics_path: Path, health: dict) -> None:
    """Seed metrics.json's `memory` block from a health record (§1.2).

    PASSIVE / non-fatal: the whole point of this sync is that downstream
    consumers (planner §1.6, rca §RCA.6) gate retrieval on
    `metrics.memory.available`, which must reflect the LIVE health probe
    rather than the stale default shipped in metrics.example.json. If the
    metrics file is missing or unreadable we degrade quietly — memory stays
    advisory and never blocks the run.
    """
    try:
        if not metrics_path.exists():
            print(f"memory_bank health: metrics sync skipped (no metrics file at {metrics_path})",
                  file=sys.stderr)
            return
        metrics = _load_json(metrics_path)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"memory_bank health: metrics sync skipped ({exc})", file=sys.stderr)
        return

    mem = metrics.get("memory")
    if not isinstance(mem, dict):
        mem = {}
    # Only touch the bootstrap-owned fields; leave retrieval/storage fields intact.
    mem["available"] = bool(health.get("available"))
    mem["bootstrap_error"] = health.get("bootstrap_error")
    mem["computed_at"] = health.get("checked_at")
    metrics["memory"] = mem

    try:
        metrics_path.parent.mkdir(parents=True, exist_ok=True)
        metrics_path.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
        print(f"memory_bank health: synced metrics.memory.available={mem['available']} "
              f"-> {metrics_path}", file=sys.stderr)
    except OSError as exc:
        print(f"memory_bank health: metrics sync write failed ({exc})", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser(description="Episodic memory bank (PASSIVE, advisory).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    ap_h = sub.add_parser("health", help="Bootstrap + health check (§1.2).")
    ap_h.add_argument("--store", type=Path, required=True)
    ap_h.add_argument("--out", type=Path)
    ap_h.add_argument("--sync-metrics", type=Path,
                      help="Seed metrics.json.memory from the health record "
                           "(available/bootstrap_error/computed_at) so downstream "
                           "consumers do not read a stale availability flag (§1.2).")

    ap_s = sub.add_parser("store", help="Append a validated episode (§(6)).")
    ap_s.add_argument("--store", type=Path, required=True)
    ap_s.add_argument("--episode", type=Path, required=True)

    ap_r = sub.add_parser("retrieve", help="Top-K -> rerank -> Top-20 (§1.4 / §RCA.-1).")
    ap_r.add_argument("--store", type=Path, required=True)
    ap_r.add_argument("--consumer", choices=["planner", "rca", "coder", "author"], required=True)
    ap_r.add_argument("--query-file", type=Path, required=True)
    ap_r.add_argument("--top-k", type=int, default=20)
    ap_r.add_argument("--live-state", type=Path,
                      help="JSON of current MO/attr readings; enables live-state contradiction detection.")
    ap_r.add_argument("--out", type=Path)

    ap_a = sub.add_parser("applicability",
                          help="Emit an applicability/contradiction record vs live state (§RCA.-1).")
    ap_a.add_argument("--store", type=Path, required=True)
    ap_a.add_argument("--consumer", choices=["planner", "rca"], required=True)
    ap_a.add_argument("--memory-ids", nargs="*", default=[],
                      help="Memory ids to assess (default: all stored episodes).")
    ap_a.add_argument("--live-state", type=Path,
                      help="JSON of current MO/attr readings.")
    ap_a.add_argument("--out", type=Path)

    ap_q = sub.add_parser("build-query",
                          help="Assemble a Planner/RCA/Coder/Author retrieval query from run artifacts (§1.4 / §RCA.-1).")
    ap_q.add_argument("--consumer", choices=["planner", "rca", "coder", "author"], required=True)
    ap_q.add_argument("--mission", type=Path, help="mission.json / mission block (feature, release, relevant_mos).")
    ap_q.add_argument("--planner-input", type=Path, help="test-planner-input.json (planner query).")
    ap_q.add_argument("--analyzer-output", type=Path, help="test-analyzer-output.json (rca query).")
    ap_q.add_argument("--rca-input", type=Path, help="test-rca-analyzer-input.json (rca query).")
    ap_q.add_argument("--planner-output", type=Path, help="results/test-plan.json (coder query).")
    ap_q.add_argument("--author-input", type=Path, help="feature author input / mission block (author query).")
    ap_q.add_argument("--out", type=Path)

    args = ap.parse_args()

    try:
        if args.cmd == "health":
            health = bootstrap(args.store)
            _write(args.out, health)
            if getattr(args, "sync_metrics", None):
                _sync_metrics_memory(args.sync_metrics, health)
        elif args.cmd == "store":
            health = bootstrap(args.store)
            if not health["available"]:
                _write(None, {"memory_stored": False, "reason": health["bootstrap_error"] or "memory unavailable"})
                return 0
            episode = _load_json(args.episode)
            LocalJsonStore(args.store).add(episode)
            _write(None, {"memory_stored": True, "memory_store_id": episode.get("memory_id")})
        elif args.cmd == "retrieve":
            health = bootstrap(args.store)
            if not health["available"]:
                _write(args.out, {"consumer": args.consumer, "query": {"text": ""}, "candidates": [], "selected": [], "computed_at": _now()})
                return 0
            query = _load_json(args.query_file)
            live_state = _safe_load(args.live_state) if args.live_state else None
            rec = retrieve(args.store, args.consumer, query, args.top_k, live_state)
            _write(args.out, rec)
            # #4 — surface the selected lessons as a prominent, agent-facing block so
            # the consumer sees the lessons front-and-center (not just a JSON file it
            # may not open). Written next to the retrieval record.
            if args.out:
                _write_lessons_md(args.out, args.consumer, rec)
        elif args.cmd == "applicability":
            health = bootstrap(args.store)
            if not health["available"]:
                _write(args.out, {"consumer": args.consumer, "assessments": [], "computed_at": _now()})
                return 0
            live_state = _safe_load(args.live_state) if args.live_state else None
            _write(args.out, applicability_record(args.store, args.consumer, args.memory_ids, live_state))
        elif args.cmd == "build-query":
            mission = _safe_load(args.mission)
            if isinstance(mission.get("mission"), dict):
                mission = mission["mission"]
            if args.consumer == "planner":
                query = build_planner_query(mission, _safe_load(args.planner_input))
            elif args.consumer == "rca":
                query = build_rca_query(mission, _safe_load(args.analyzer_output), _safe_load(args.rca_input))
            elif args.consumer == "coder":
                query = build_coder_query(mission, _safe_load(args.planner_output))
            else:  # author
                query = build_author_query(mission, _safe_load(args.author_input))
            _write(args.out, query)
    except (OSError, json.JSONDecodeError) as exc:
        # PASSIVE: any failure is non-fatal; report and continue without memory.
        print(f"memory_bank {args.cmd} degraded: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
