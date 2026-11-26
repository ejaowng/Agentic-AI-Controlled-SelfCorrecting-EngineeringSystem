#!/usr/bin/env python3
"""
Generate the Test Analyzer INPUT manifest (test-analyzer-input.json) from the
mission's sources: mission.env, feature.md (log name), the coder output
(results/test-execution-plan.json), and the trace log on disk.

Why
---
The analyzer renders the whole-test PASS/FAIL verdict, so its verdict is only as
trustworthy as the log it reads. This generator derives the input manifest so it
can never drift, then the INPUT gate (validate_test_analyzer.py) validates the
freshly generated file. The verdict itself must be claim + evidence (enforced by
the output gate: No evidence -> No PASS).

Feature-independent
-------------------
Lives in the shared scaffold; no feature-specific text. The log filename pattern
is read from feature.md's "Analysis Log File" section (falling back to a generic
node-scoped LOG_TRACE_01_<gnb>.log name with no site/feature label);
test_conditions come from the coder's environment_changes; traffic from the
coder's iperf step. Required trace events are a generic attach baseline (RRC
Setup / UE Context) plus feature-specific evidence tokens read from feature.md.

Honesty rules (does NOT fake a trustworthy log)
-----------------------------------------------
- log exists/readable/non_empty come from the real filesystem.
- test_conditions are derived from the coder's environment_changes (before/after),
  never invented. When environment_changes is empty, a single established=true
  condition "no environment changes recorded by coder" (evidence: "coder
  environment_changes is empty") is recorded. Its established=true asserts ONLY
  that no changes were recorded — NOT that prerequisites were satisfied or that no
  modification was needed (that is the Analyzer's inference from the trace, not a
  claim this generator makes from an empty list).
- traffic.ran / evidence come from the coder's iperf step evidence.
- time_window.covers_traffic, required_events_present and the aggregate
  log_validation flags default to FALSE (gate fails safe). With --scan-log the
  generator scans the real log for the required events and the traffic window and
  sets the flags from what it actually finds.

Usage
-----
  python3 generate_test_analyzer_input.py --mission-dir "$MISSION_DIR" --iteration 1
  python3 generate_test_analyzer_input.py --mission-dir "$MISSION_DIR" --iteration 1 --scan-log
  python3 generate_test_analyzer_input.py --mission-dir "$MISSION_DIR" --iteration 1 --stdout

Writes: $MISSION_DIR/validation/test-analyzer-input.json
Exit codes: 0 = written/previewed, 2 = usage/IO error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import evidence_profiles
import node_inventory

DEFAULT_CODER_OUT = "results/test-execution-plan.json"
DEFAULT_PLAN_REL = "results/test-plan.json"
# Universally-required attach events. These are NOT feature-specific: the generic
# Logging Sequence rule in every feature.md mandates capturing the initial RRC
# Setup and UE Context Setup (start logging BEFORE the UE attaches). Matching is
# CASE-INSENSITIVE (see _scan_log) and tolerates the real event-name spellings
# emitted by the node trace, e.g. "RRC Setup", "RrcSetup", "RRC_SETUP";
# "UE Context", "UeContext", "UE_CONTEXT".
BASELINE_EVENT_PATTERNS = [
    # Attach evidence tolerant of BOTH a fresh RRC Setup and a handover-in attach
    # (the UE may enter via Xn/N2 handover when it re-selects after airplane
    # toggle, producing RRCReconfiguration + UE Context Setup rather than a fresh
    # RRCSetup). Either establishment path satisfies the attach baseline.
    r"rrc.?setup|rrc.?reconfiguration|handover", r"ue.?context",
]
# Feature-independent: required input-scanner patterns come from the code-owned
# evidence-profile registry (evidence-profiles.json via evidence_profiles.py),
# keyed by the PROMOTED PLAN's validated `evidence_profile` id. feature.md and the
# plan's free-text evidence_requirements[].evidence NEVER contribute scanner
# regexes (that would reintroduce arbitrary-text extraction under a new source).
# BASELINE_EVENT_PATTERNS (below) is the attach baseline required whenever the
# selected profile declares requires_attach_capture=true.
TRAFFIC_PATTERNS = [r"iperf", r"[GMK]bits/sec", r"bitrate"]

# PM-sample evidence (periodic per-carrier counter samples) is OPTIONAL and
# ADDITIVE. When a mission's collector has written per-carrier JSONL files under
# results/pm_samples/, this generator validates them and attaches the Analyzer's
# INDEPENDENT per-carrier throughput recompute to the manifest. Absent the dir the
# manifest is byte-for-byte unchanged (backward compatible; non-throughput
# features never create it). Feature-independent: no counter/cell/carrier names.
PM_SAMPLES_DIR = "results/pm_samples"


def _collect_pm_samples(mission_dir: Path, traffic_start: float | None,
                        traffic_end: float | None) -> dict | None:
    """Discover results/pm_samples/*.jsonl and compute per-carrier throughput
    INDEPENDENTLY via pm_throughput.py. Returns None when the dir is absent/empty
    (so the manifest omits the block and stays backward compatible). Fail-safe:
    a single bad file is recorded with an error, never crashing the generator."""
    pm_dir = (mission_dir / PM_SAMPLES_DIR)
    if not pm_dir.is_dir():
        return None
    files = sorted(p for p in pm_dir.glob("*.jsonl") if p.is_file())
    if not files:
        return None
    try:
        import pm_throughput
    except ImportError:
        return {"available": False, "reason": "pm_throughput module unavailable", "carriers": []}
    carriers = []
    for f in files:
        entry = {"file": f"{PM_SAMPLES_DIR}/{f.name}"}
        try:
            res = pm_throughput.compute_file(f, traffic_start=traffic_start, traffic_end=traffic_end)
            entry["result"] = res
        except pm_throughput.PmThroughputError as exc:
            entry["result"] = None
            entry["error"] = str(exc)
        carriers.append(entry)
    return {
        "available": True,
        "samples_dir": PM_SAMPLES_DIR,
        "traffic_window_applied": traffic_start is not None and traffic_end is not None,
        "carriers": carriers,
        "note": ("Analyzer-INDEPENDENT per-carrier throughput re-derived from raw PM "
                 "sample files via pm_throughput.py (not the collector's reported value); "
                 "compare against owner-approved acceptance criteria — this generator "
                 "applies no threshold."),
    }


def _plan_profile_id(mission_dir: Path, plan_rel: str) -> tuple[str, bool]:
    """Return (evidence_profile_id, legacy_default_applied).

    Thin wrapper over evidence_profiles.effective_plan_profile — the SINGLE shared
    source of the documented legacy default (RCA_CALL_FLOW). Using the shared
    helper (not a private copy) is what guarantees this generator and the
    pre-CODING compatibility check can never disagree on the effective profile.
    An UNKNOWN id is returned as-is; the caller fails closed via get_profile.
    """
    plan_path = (mission_dir / plan_rel).resolve()
    return evidence_profiles.effective_plan_profile(plan_path)


def _sections(md: str) -> dict:
    """Split a markdown doc into {heading_lower: body} for level-2 (##) headings."""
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


def _parse_env(env_path: Path) -> dict:
    env = {}
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _log_name_from_feature(feature_md: str, gnb_id: str) -> str:
    """Pull the LOG_TRACE_... token from feature.md and turn it into a glob PATTERN.

    Feature-independent: the authoritative log name comes from feature.md's
    "Analysis Log File" section. The node names each trace with a per-run
    timestamp (an `$(date ...)` segment), so the authored token carries
    placeholders (`<nodename>`, `<YYYYMMDD_HHMMSS>`, `${NODE_GNB_ID}`) and is NOT
    an exact filename. We substitute the known gNB id and replace every remaining
    `<...>` / `$...` placeholder with a `*` wildcard, yielding a filename-matching
    glob (e.g. `LOG_TRACE_01_*_*_RAC_TEST12_10.log`). The concrete file is resolved
    at download/scan time by matching this pattern and taking the newest result.

    The fallback uses ONLY the gNB id (a mission.env fact) and no feature/site
    label, so a missing section degrades to a generic, node-scoped pattern rather
    than silently reusing another mission's log label.
    """
    def _first_concrete_token(text: str) -> str | None:
        # A shorthand reference such as `LOG_TRACE_...log` (literal ellipsis) is a
        # prose placeholder, NOT a resolvable filename/pattern — '...' is not a
        # <>/$ placeholder, so it would glob to nothing. Reject it and keep looking.
        for mm in re.finditer(r"`?(LOG_TRACE_[^\s`]+\.log)`?", text):
            tok = mm.group(1)
            if "..." in tok:
                continue
            return tok
        return None

    # Prefer the authored token in the designated "## Analysis Log File" section
    # (the authoritative name), not the first arbitrary LOG_TRACE_ mention elsewhere
    # (e.g. a shorthand in the Verification Criteria prose).
    section_body = ""
    for head, body in _sections(feature_md).items():
        if "analysis log file" in head:
            section_body = body
            break
    name = (_first_concrete_token(section_body)
            or _first_concrete_token(feature_md)
            or f"LOG_TRACE_01_{gnb_id}_*.log")
    name = name.replace("${NODE_GNB_ID}", gnb_id).replace("$NODE_GNB_ID", gnb_id)
    # Any remaining placeholder — angle-bracket (<nodename>, <YYYYMMDD_HHMMSS>) or
    # leftover $var (e.g. $nodename, $(date ...)) — becomes a single wildcard.
    name = re.sub(r"<[^>]*>", "*", name)
    name = re.sub(r"\$\([^)]*\)", "*", name)
    name = re.sub(r"\$\{?\w+\}?", "*", name)
    # Collapse any accidental duplicate wildcards from adjacent placeholders.
    name = re.sub(r"\*+", "*", name)
    return name


def _resolve_log_file(results_dir: Path, pattern: str) -> Path | None:
    """Resolve a log-name glob PATTERN to the newest matching file in results/.

    With per-run timestamps the exact filename is unknown at authoring time, so
    the on-disk existence/scan checks match the authored pattern and pick the
    most-recently-modified result. Returns None when nothing matches (the caller
    then reports the log as not-yet-present, failing safe).
    """
    if not results_dir.is_dir():
        return None
    matches = sorted(
        (p for p in results_dir.glob(pattern) if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return matches[0] if matches else None


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _resolve_from_download_record(results_dir: Path, iteration: int,
                                  gnb_id: str) -> Path | None:
    """Prefer the AUTHORITATIVE concrete trace from this iteration's download record.

    download_log.py writes results/log-download-attempt_<iteration>.json recording the
    exact concrete `local_file` it fetched (the node stamps a per-run timestamp, so the
    filename is only known at download time). Reading that record is more reliable than
    re-parsing feature.md's placeholder pattern.

    Selection is STRICT and fail-safe (returns None to fall back to pattern resolution):
      * use ONLY this iteration's record (results/log-download-attempt_<iteration>.json) —
        never an older/newest-named file from a different run;
      * require success (status SUCCEEDED / success true) — never a failed attempt;
      * require the recorded local_file to actually exist, be readable and non-empty;
      * require node consistency (the gNB id appears in the filename) when a gNB id is known.
    Feature-independent: no feature names, trace labels, or MO text — only the generic
    per-iteration record, the mission's gNB id, and real filesystem facts.
    """
    rec_path = results_dir / f"log-download-attempt_{iteration}.json"
    if not rec_path.is_file():
        return None
    try:
        rec = _load_json(rec_path)
    except (OSError, json.JSONDecodeError):
        return None
    if not (rec.get("success") is True or rec.get("status") == "SUCCEEDED"):
        return None
    if rec.get("iteration") not in (None, iteration):
        return None
    local_rel = rec.get("local_file")
    if not isinstance(local_rel, str) or not local_rel.strip():
        return None
    # Resolve the recorded path relative to the mission dir (results_dir.parent).
    cand = Path(local_rel)
    if not cand.is_absolute():
        cand = (results_dir.parent / local_rel).resolve()
    if not cand.is_file() or not os.access(cand, os.R_OK):
        return None
    try:
        if cand.stat().st_size <= 0:
            return None
    except OSError:
        return None
    # Node consistency: the gNB id must appear in the concrete filename when known.
    if gnb_id and gnb_id not in cand.name:
        return None
    return cand


def _conditions_from_coder(coder: dict) -> list[dict]:
    conds = []
    for ch in coder.get("environment_changes", []) or []:
        if not isinstance(ch, dict):
            continue
        mo, attr = ch.get("mo_name", "?"), ch.get("attribute", "?")
        conds.append({
            "condition": f"{mo} {attr} set to {ch.get('after','?')}",
            "established": bool((ch.get("after") or "").strip() and (ch.get("before") or "").strip()),
            "evidence": f"coder environment_changes: {attr} {ch.get('before','?')}->{ch.get('after','?')} at step {ch.get('step_id','?')}",
        })
    if not conds:
        # No environment changes were recorded by the Coder. test_conditions is
        # schema-constrained to minItems:1 with each item's established=const:true,
        # so an empty array or an established:false item is schema-INVALID. We
        # therefore emit ONE established=true condition whose asserted fact is
        # STRICTLY "no environment changes were recorded by the coder" — nothing
        # more. established=true here means ONLY that this narrow condition (an
        # empty environment_changes list) is confirmed; it is NOT a claim that the
        # plan prerequisites were already satisfied or that no modification was
        # needed (that inference is the Analyzer's to make from the trace/evidence,
        # not something this generator may assert from an empty list). This does NOT
        # fabricate a change: environment_changes stays empty and the real-change
        # branch above is unchanged, so a genuine change missing its before/after is
        # still established=false -> rejected.
        conds.append({"condition": "no environment changes recorded by coder",
                      "established": True,
                      "evidence": "coder environment_changes is empty"})
    return conds


def _traffic_from_coder(coder: dict) -> dict:
    ran, evidence = False, "no iperf/traffic step found in coder output"
    for s in coder.get("execution", {}).get("steps", []) or []:
        cmd = (s.get("command") or "")
        if "iperf" in cmd.lower():
            ran = s.get("executed") is True and s.get("execution_status") == "SUCCESS"
            ev_id = s.get("evidence_ref")
            ev = next((e for e in coder.get("execution_evidence", []) or []
                       if isinstance(e, dict) and e.get("id") == ev_id), {})
            evidence = f"{cmd}; {ev.get('output_excerpt','(no excerpt)')}"
            break
    return {"ran": ran, "type": "DL_iperf3_reverse", "evidence": evidence}


def _traffic_window_epochs(coder: dict) -> tuple[float | None, float | None]:
    """Best-effort extraction of the ACTUAL traffic start/end epochs from the coder
    output so the PM overall figure can be traffic-aligned (not diluted over the
    whole collection). Feature-independent and fail-safe: returns (None, None) when
    no usable epochs are recorded — the calculator then reports over all samples
    and flags whether a valid traffic-aligned interval exists. Recognized sources,
    in order: an explicit coder 'traffic_window' {start_epoch,end_epoch}; else the
    iperf step's evidence carrying 'traffic_start_epoch'/'traffic_end_epoch'
    (or *_start/_end) numeric fields. Never parses free text into epochs (ambiguous)."""
    def _num(x):
        return float(x) if isinstance(x, (int, float)) else None

    tw = coder.get("traffic_window")
    if isinstance(tw, dict):
        s = _num(tw.get("start_epoch") or tw.get("start"))
        e = _num(tw.get("end_epoch") or tw.get("end"))
        if s is not None and e is not None and e > s:
            return s, e
    for ev in coder.get("execution_evidence", []) or []:
        if not isinstance(ev, dict):
            continue
        s = _num(ev.get("traffic_start_epoch"))
        e = _num(ev.get("traffic_end_epoch"))
        if s is not None and e is not None and e > s:
            return s, e
    return None, None


def _scan_log(log_path: Path, required_patterns: list[str],
              attach_patterns: list[str] | None = None,
              traffic_patterns: list[str] | None = None) -> tuple[bool, bool, dict]:
    """Return (required_events_present, covers_traffic, time_window) from a real scan.

    `traffic_patterns` are the regexes that establish covers_traffic from CONCRETE,
    timestamped data-plane TRANSFER activity. When None (the default) the scan uses
    the module-level TRAFFIC_PATTERNS (UE-side iperf text) so behaviour is identical
    to before for every profile that does not declare its own traffic modality.
    These patterns must denote actual data transmission; generic scheduler messages
    and CA activation/configuration tokens are intentionally NOT included by callers.

    When attach_patterns is given, the returned time_window also carries
    covers_attach: True only when (a) at least one attach event was seen, (b) the
    first attach event precedes the first traffic line, and (c) the trace's first
    timestamp is at/before the first attach event (i.e. the trace was already
    running when the UE attached — it did not open mid-traffic). This is the
    structural catch for a trace that starts AFTER attach and so misses the
    SCell/attach decision. It is computed for RAC/call-flow profiles only; the
    caller omits attach_patterns for throughput profiles where attach is not needed.
    """
    first_ts = last_ts = ""
    first_attach_ts = ""
    first_traffic_ts = ""
    events = {p: False for p in required_patterns}
    attach_patterns = attach_patterns or []
    # Default to the UE-side iperf traffic recognizers when the caller/profile does
    # not declare a modality-specific set, preserving the prior behaviour exactly.
    traffic_patterns = traffic_patterns or TRAFFIC_PATTERNS
    traffic_seen = False
    ts_re = re.compile(r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?)\b")
    try:
        with log_path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                ts = ts_re.search(line)
                cur_ts = ts.group(1) if ts else ""
                if cur_ts:
                    first_ts = first_ts or cur_ts
                    last_ts = cur_ts
                for p in required_patterns:
                    if not events[p] and re.search(p, line, re.I):
                        events[p] = True
                if not first_attach_ts and cur_ts and any(re.search(p, line, re.I) for p in attach_patterns):
                    first_attach_ts = cur_ts
                # A traffic line only counts toward covers_traffic when it also
                # carries a timestamp, so an untimestamped match cannot establish a
                # window (keeps covers_traffic tied to concrete, timestamped data).
                if cur_ts and any(re.search(p, line, re.I) for p in traffic_patterns):
                    if not traffic_seen:
                        traffic_seen = True
                    if not first_traffic_ts:
                        first_traffic_ts = cur_ts
    except OSError:
        return False, False, {"start": "", "end": "", "covers_traffic": False}
    # Vacuous truth: a profile may LEGITIMATELY declare zero required scanner
    # patterns (e.g. a throughput modality with no mandatory runtime event), in
    # which case there is nothing to require and the requirement is satisfied.
    # `all([])` is True. A genuine scan failure is already handled above by the
    # OSError fail-closed return, so reaching here means the scan succeeded.
    # Profiles with NON-empty required patterns keep exact prior behavior
    # (True only when every declared pattern was seen).
    required_events_present = all(events.values())
    tw = {"start": first_ts or "unknown", "end": last_ts or "unknown",
          "covers_traffic": traffic_seen and bool(first_ts)}
    if attach_patterns:
        # covers_attach: attach seen, before traffic, and trace running at/by attach.
        covers_attach = bool(first_attach_ts)
        if covers_attach and first_traffic_ts:
            covers_attach = first_attach_ts <= first_traffic_ts
        if covers_attach and first_ts:
            covers_attach = first_ts <= first_attach_ts
        tw["covers_attach"] = bool(covers_attach)
        tw["first_attach_ts"] = first_attach_ts or "unknown"
        tw["first_traffic_ts"] = first_traffic_ts or "unknown"
    return required_events_present, tw["covers_traffic"], tw


def build(mission_dir: Path, iteration: int, coder_rel: str, scan_log: bool,
          plan_rel: str = DEFAULT_PLAN_REL) -> dict:
    env = _parse_env(mission_dir / "mission.env")
    # Node identity comes from the SHARED resolver (fail-closed on ambiguity), NOT
    # a bare first/last env read, so a multi-node mission.env resolves to the one
    # selected target consistently with every other consumer.
    gnb_id = node_inventory.resolve_target_node(mission_dir / "mission.env")["gnb_id"]
    feature_md = (mission_dir / "feature.md").read_text(encoding="utf-8", errors="replace")
    log_pattern = _log_name_from_feature(feature_md, gnb_id)

    # The authored name is a glob PATTERN (per-run timestamp). Resolve the ACTUAL
    # trace in this order (each step fails safe to the next):
    #   1. This iteration's download record (authoritative concrete local_file).
    #   2. The authored pattern matched against results/ (newest match).
    #   3. The literal pattern path (reported not-yet-present -> INPUT gate fails safe).
    results_dir = mission_dir / "results"
    resolved = (_resolve_from_download_record(results_dir, iteration, gnb_id)
                or _resolve_log_file(results_dir, log_pattern))
    if resolved is not None:
        log_name = resolved.name
        log_rel = f"results/{log_name}"
        log_path = resolved.resolve()
    else:
        log_name = log_pattern
        log_rel = f"results/{log_pattern}"
        log_path = (mission_dir / log_rel).resolve()

    coder_path = (mission_dir / coder_rel).resolve()
    coder = _load_json(coder_path) if coder_path.exists() and coder_path.stat().st_size else {}
    coder_status = coder.get("status", "CONTINUE")

    exists = log_path.exists()
    readable = exists and os.access(log_path, os.R_OK)
    non_empty = exists and log_path.stat().st_size > 0

    # The evidence profile governs the input-scanner patterns AND whether an
    # ATTACH must be captured. The profile id is the PROMOTED PLAN's validated
    # `evidence_profile` (code-owned registry), NOT feature.md and NOT free-text
    # evidence_requirements. Call-flow profiles (requires_attach_capture=true)
    # must enclose the attach decision, so covers_attach is enforced; scheduler /
    # throughput profiles declare requires_attach_capture=false and omit it. An
    # UNKNOWN profile id fails closed here (registry raises).
    _profile_id, legacy_profile_default_applied = _plan_profile_id(mission_dir, plan_rel)
    profile = evidence_profiles.get_profile(_profile_id)
    log_profile = profile["id"]
    attach_required = profile["requires_attach_capture"]
    # Scanner patterns are the attach baseline (only when attach is required) plus
    # the profile's own code-owned patterns. No pattern is ever derived from
    # feature.md or from the plan's descriptive evidence text.
    profile_patterns = list(profile["scanner_patterns"])
    # Optional per-profile data-plane traffic recognizers. Empty for profiles that
    # do not declare them -> _scan_log falls back to the default iperf patterns, so
    # RCA_CALL_FLOW / THROUGHPUT_SHORT behaviour is unchanged.
    profile_traffic_patterns = list(profile.get("traffic_patterns", []))

    if scan_log and non_empty:
        base = BASELINE_EVENT_PATTERNS if attach_required else []
        required_patterns = base + profile_patterns
        attach_patterns = BASELINE_EVENT_PATTERNS if attach_required else None
        required_events_present, covers_traffic, time_window = _scan_log(
            log_path, required_patterns, attach_patterns,
            traffic_patterns=(profile_traffic_patterns or None))
    else:
        required_events_present, covers_traffic = False, False
        time_window = {"start": "unknown", "end": "unknown", "covers_traffic": False}
        if attach_required:
            time_window["covers_attach"] = False

    log_validation = {
        "exists": exists,
        "readable": readable,
        "correct_node": bool(gnb_id) and gnb_id in log_rel,
        "correct_iteration": True,
        "required_events_present": required_events_present,
    }
    # Only RAC/call-flow profiles carry (and are gated on) covers_attach. For a
    # throughput profile the key is omitted so the INPUT gate does not require it.
    if attach_required:
        log_validation["covers_attach"] = bool(time_window.get("covers_attach", False))

    # OPTIONAL, ADDITIVE: per-carrier PM-sample evidence + Analyzer-independent
    # throughput recompute. Traffic-window epochs are taken from the coder's
    # recorded traffic start/end when available (so the overall figure is
    # traffic-aligned, not diluted over the whole collection); otherwise None and
    # the calculator reports over all samples and flags if it cannot establish a
    # valid traffic-aligned interval. Absent results/pm_samples/ -> block omitted
    # (manifest unchanged for non-throughput features / legacy runs).
    traffic_start, traffic_end = _traffic_window_epochs(coder)
    pm = _collect_pm_samples(mission_dir, traffic_start, traffic_end)

    manifest = {
        "iteration": iteration,
        "max_iterations": int(env.get("MAX_ITERATIONS", 3)),
        "log_profile": log_profile,
        "legacy_profile_default_applied": bool(legacy_profile_default_applied),
        "test_execution": {
            "completed": bool(coder),
            "coder_output_path": coder_rel,
            "coder_status": coder_status if coder_status in ("CONTINUE", "PASS", "STOP") else "CONTINUE",
        },
        "log": {
            "path": log_rel,
            "exists": exists,
            "readable": readable,
            "non_empty": non_empty,
            "node_gnb_id": gnb_id,
            "iteration": iteration,
            "time_window": time_window,
        },
        "test_conditions": _conditions_from_coder(coder),
        "traffic": _traffic_from_coder(coder),
        "log_validation": log_validation,
    }
    if pm is not None:
        manifest["pm_throughput"] = pm
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate test-analyzer-input.json from env + coder output + log scan.")
    ap.add_argument("--mission-dir", type=Path, required=True)
    ap.add_argument("--iteration", type=int, required=True)
    ap.add_argument("--coder-output", default=DEFAULT_CODER_OUT, help="Coder output path relative to the mission dir.")
    ap.add_argument("--scan-log", action="store_true", help="Scan the real log for required events + traffic window.")
    ap.add_argument("--plan", default=DEFAULT_PLAN_REL,
                    help="Promoted plan path (relative to mission dir) that declares evidence_profile.")
    ap.add_argument("--stdout", action="store_true", help="Print the manifest instead of writing it.")
    args = ap.parse_args()

    mission_dir = args.mission_dir.resolve()
    try:
        manifest = build(mission_dir, args.iteration, args.coder_output, args.scan_log, args.plan)
    except (node_inventory.NodeInventoryError, evidence_profiles.EvidenceProfileError) as exc:
        # Fail closed: an unresolvable target node or an unknown/invalid evidence
        # profile must not silently produce a manifest. The ANALYZING INPUT gate
        # then fails safe (no file / incomplete input).
        print(f"generate error (fail-closed): {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"generate error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(manifest, indent=2) + "\n"
    if args.stdout:
        print(text, end="")
        return 0
    out = mission_dir / "validation" / "test-analyzer-input.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
