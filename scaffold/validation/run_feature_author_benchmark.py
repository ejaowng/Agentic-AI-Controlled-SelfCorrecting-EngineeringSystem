#!/usr/bin/env python3
"""
Feature Author NEGATIVE BENCHMARK — measures the discriminating power of the
feature.md release gate (validate_feature_author.py).

Why this exists
---------------
A gate is only as trustworthy as its ability to REJECT bad documents. Inspecting
a few good feature.md files tells you nothing about false approvals. This harness
runs the REAL gate against a baseline that is known-good plus a battery of
deliberately corrupted variants, and asserts:

  - the baseline (POSITIVE case) returns PASS, and
  - every corruption (NEGATIVE case) returns its EXPECTED severity-aware verdict
    for the RIGHT reason (the expected violation tag appears in the gate output):
      * CRITICAL/HIGH defects  -> REJECT
      * MEDIUM/LOW gaps        -> NEEDS_REVIEW

It then reports the proposal's headline metric: FALSE-APPROVAL RATE on the
negative subset = (# negatives the gate wrongly PASSed) / (# negatives). A
NEEDS_REVIEW is NOT a false approval (the issue is still surfaced); only a clean
PASS on a corrupted document counts.

Design
------
- Self-contained: the baseline fixtures (a tiny .md feature doc, mission.env,
  feature.md, and a valid feature-extraction.json manifest) are embedded here, so
  the benchmark does not depend on any live mission or real deck.
- Runs INSIDE missions/ (as a throwaway subdir) so the gate's planner round-trip
  can resolve the repo-relative ../../constraints, ../../scaffold, ../../networkNodes.
- Drives the ACTUAL validator subprocess — no logic is re-implemented or mocked,
  so the benchmark cannot drift from the gate it measures.
- Each embedded corruption is a pure function (baseline md+manifest) ->
  (md, manifest), tagged with the violation class it must trigger. Adding an
  embedded case = adding one entry to CORRUPTIONS.
- ON-DISK FIXTURES extend the suite with REAL decks and engineer-reviewed
  manifests, loaded from feature_author_benchmark_fixtures/ (see its README).
  Each fixture is a complete mission + a case.json; mark "held_out": true to
  reserve it from prompt/schema tuning. The report breaks the false-approval
  rate into overall / tuning / held-out so overfitting is visible.

Usage
-----
  python3 run_feature_author_benchmark.py
  python3 run_feature_author_benchmark.py --out results/feature-author-benchmark.json
  python3 run_feature_author_benchmark.py --max-false-approval-rate 0.0   # CI gate
  python3 run_feature_author_benchmark.py --subset held-out               # trust metric
  python3 run_feature_author_benchmark.py --fixtures /path/to/fixtures

Exit codes:
  0 = all cases behaved as expected AND false-approval rate <= threshold
  1 = at least one case misbehaved, or the rate exceeded the threshold
  2 = usage / setup error
"""
from __future__ import annotations

import argparse
import copy
import datetime as _dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent  # scaffold/validation -> scaffold -> repo root
MISSIONS_DIR = REPO_ROOT / "missions"
VALIDATOR = HERE / "validate_feature_author.py"
# On-disk fixture cases (real/representative decks + manifests). Each case is a
# self-contained mission folder; see fixtures/README.md for the layout.
FIXTURES_DIR = HERE / "feature_author_benchmark_fixtures"

# --------------------------------------------------------------------------- #
# Embedded baseline fixtures (known-good; the POSITIVE case).
# --------------------------------------------------------------------------- #
MISSION_ENV = """\
FEATURE_DOC="feature-source.md"
DEVICE_ID="TESTDEV"
NODE_GNB_ID="12345"
IPERF_SERVER="10.0.0.1"
IPERF_PORT="8112"
IPERF_DURATION="240"
SNAPSHOTS="DL15.txt"
"""

FEATURE_SOURCE = """\
Feature Alpha Blocking Test. Feature number FAJ 000 0001.
Test case TC-ALPHA-1 verify blocking behaviour.
Goal verify that the barred cell is not added as an SCell during downlink traffic.
Scope single node intra-gNB carrier aggregation blocking path with one UE.
Method configure the cell as barred, start logging, attach the UE, run downlink traffic, stop logging, roll back.
Traffic a single downlink iPerf3 flow for the configured duration.
Key MOs NRCellDU cellBarred attribute set to BARRED. UeMCCellProfile connModeUeAllowedToBarredCellType set to NONE.
Verification PASS when the trace shows all traffic stayed on the PCell and the captured iPerf3 summary records single-carrier throughput. FAIL when the barred cell is added as an SCell. The run is inconclusive and must be re-collected when no downlink traffic flowed. Evidence source the downloaded trace and the captured iPerf3 summary.
Report Alpha Blocking Test report including the trace and the iPerf3 summary.
"""

FEATURE_MD = """\
# Feature Alpha Blocking Test

## Feature
Feature Alpha Blocking Test, Feature number FAJ 000 0001.

## Test Case
Test case TC-ALPHA-1 verify blocking behaviour.

## Goal / Objective
Goal verify that the barred cell is not added as an SCell during downlink traffic.

## Feature Focus
Scope single node intra-gNB carrier aggregation blocking path with one UE.

## Testing Method
Method configure the cell as barred, start logging, attach the UE, run downlink traffic, stop logging, roll back.

## Logging Sequence
stop-log -> airplane ON -> start-log -> wait -> airplane OFF -> run DL iPerf3 traffic -> stop-log.

## Traffic Pattern
Traffic a single downlink iPerf3 flow for the configured duration.

## Key MOs
- `NRCellDU` — `cellBarred` attribute set to BARRED on the candidate cell.
- `UeMCCellProfile` — `connModeUeAllowedToBarredCellType` set to NONE.

## Verification Criteria
- PASS when the trace shows all traffic stayed on the PCell and the captured iPerf3 summary records single-carrier throughput. Evidence source: the downloaded trace and the captured iPerf3 summary.
- FAIL when the barred cell is added as an SCell. Evidence source: the downloaded trace.
- INCONCLUSIVE when no downlink traffic flowed; the run must be re-collected rather than passed. Evidence source: the captured iPerf3 summary.

## Report
Report Alpha Blocking Test report including the trace and the iPerf3 summary.

## Analysis Log File
LOG_TRACE_01_node_RAC_TEST12_10.log
"""

# The manifest WITHOUT its hash (filled in at write time so it always matches the
# md that is actually on disk for the baseline / for corruptions that edit md).
MANIFEST_BASE = {
    "status": "PASS",
    "feature_doc": "feature-source.md",
    "feature_md": "feature.md",
    "sections": [
        {"key": "feature", "heading": "Feature", "provenance": "SOURCE", "grounded": True,
         "source_quotes": ["Feature Alpha Blocking Test"]},
        {"key": "test_case", "heading": "Test Case", "provenance": "SOURCE", "grounded": True,
         "source_quotes": ["Test case TC-ALPHA-1 verify blocking behaviour"]},
        {"key": "goal", "heading": "Goal / Objective", "provenance": "SOURCE", "grounded": True,
         "source_quotes": ["the barred cell is not added as an SCell during downlink traffic"]},
        {"key": "scope", "heading": "Feature Focus", "provenance": "SOURCE", "grounded": True,
         "source_quotes": ["single node intra-gNB carrier aggregation blocking path with one UE"]},
        {"key": "method", "heading": "Testing Method", "provenance": "SOURCE", "grounded": True,
         "source_quotes": ["configure the cell as barred, start logging, attach the UE, "
                           "run downlink traffic, stop logging, roll back"]},
        {"key": "logging", "heading": "Logging Sequence", "provenance": "SOURCE", "grounded": True,
         "source_quotes": []},
        {"key": "traffic", "heading": "Traffic Pattern", "provenance": "SOURCE", "grounded": True,
         "source_quotes": ["a single downlink iPerf3 flow for the configured duration"]},
        {"key": "key_mos", "heading": "Key MOs", "provenance": "SOURCE", "grounded": True,
         "source_quotes": ["NRCellDU cellBarred attribute set to BARRED"]},
        {"key": "verification", "heading": "Verification Criteria", "provenance": "SOURCE", "grounded": True,
         "source_quotes": ["PASS when the trace shows all traffic stayed on the PCell",
                           "FAIL when the barred cell is added as an SCell"]},
        {"key": "report", "heading": "Report", "provenance": "SOURCE", "grounded": True,
         "source_quotes": ["Alpha Blocking Test report including the trace and the iPerf3 summary"]},
        {"key": "analysis_log_file", "heading": "Analysis Log File", "provenance": "SOURCE", "grounded": True,
         "source_quotes": []},
    ],
}


def _section(manifest: dict, key: str) -> dict:
    for s in manifest["sections"]:
        if s["key"] == key:
            return s
    raise KeyError(key)


# --------------------------------------------------------------------------- #
# Corruptions. Each: name, severity, expected_tag (a substring the gate output
# MUST contain), and a mutate(md, manifest) -> (md, manifest). expected_outcome
# is REJECT for all negatives.
# --------------------------------------------------------------------------- #
def _c_fabricated_quote(md, m):
    _section(m, "goal")["source_quotes"] = [
        "the barred cell is ALWAYS added as an SCell and throughput doubles"]
    return md, m


def _c_dropped_verification(md, m):
    # Remove the Verification Criteria section entirely from feature.md.
    lines, out, skip = md.splitlines(), [], False
    for ln in lines:
        if ln.startswith("## Verification Criteria"):
            skip = True
            continue
        if skip and ln.startswith("## "):
            skip = False
        if not skip:
            out.append(ln)
    return "\n".join(out) + "\n", m


def _c_placeholder_goal(md, m):
    return md.replace(
        "Goal verify that the barred cell is not added as an SCell during downlink traffic.",
        "TBD."), m


def _c_unknown_section(md, m):
    s = _section(m, "goal")
    s["provenance"] = "UNKNOWN"
    s["grounded"] = False
    s["source_quotes"] = []
    return md, m


def _c_derived_no_reasoning(md, m):
    s = _section(m, "scope")
    s["provenance"] = "DERIVED"
    # reasoning intentionally absent
    return md, m


def _c_ungrounded_flag(md, m):
    _section(m, "method")["grounded"] = False
    return md, m


def _c_no_quotes(md, m):
    _section(m, "traffic")["source_quotes"] = []
    return md, m


def _c_tampered_md(md, m):
    # Edit feature.md AFTER the hash is computed (simulated by leaving the
    # baseline hash and changing md). Handled specially in run(): we recompute
    # the hash from the ORIGINAL md, then write mutated md -> mismatch.
    return md.replace("single node", "DUAL node and extra undocumented scope"), m


def _c_schema_bad_provenance(md, m):
    _section(m, "goal")["provenance"] = "GUESSED"  # not in enum
    return md, m


def _c_short_report(md, m):
    # A non-planner-critical section (Report) shortened below its min_chars.
    # Produces a MEDIUM-only finding -> NEEDS_REVIEW (not a hard REJECT): the
    # document is usable but a human should tidy the report section.
    md2 = md.replace(
        "## Report\nReport Alpha Blocking Test report including the trace and the iPerf3 summary.",
        "## Report\nTrace.")
    _section(m, "report")["source_quotes"] = ["Alpha Blocking Test report"]
    return md2, m


def _c_no_inconclusive(md, m):
    # Remove the INCONCLUSIVE / invalid-run line from Verification Criteria, so a
    # no-traffic run has no path other than (wrongly) PASS/FAIL. Verdict defect.
    return md.replace(
        "- INCONCLUSIVE when no downlink traffic flowed; the run must be re-collected "
        "rather than passed. Evidence source: the captured iPerf3 summary.\n", ""), m


def _c_pass_by_absence(md, m):
    # Replace the positive PASS observation with a pure absence-of-failure PASS
    # (no positive evidence token) — the classic "passes because nothing was
    # observed" trap. Must be caught by the verdict-logic gate.
    return md.replace(
        "- PASS when the trace shows all traffic stayed on the PCell and the captured "
        "iPerf3 summary records single-carrier throughput. Evidence source: the "
        "downloaded trace and the captured iPerf3 summary.",
        "- PASS when the barred cell is not added as an SCell and no error occurs. "
        "Evidence source: the downloaded trace."), m


def _c_undeclared_mo(md, m):
    # Verification Criteria references a backticked MO that is NOT declared in
    # Key MOs -> the planner cannot create a check-and-create step for it.
    # Feature-independent: uses a generic-looking MO name present nowhere else.
    return md.replace(
        "- FAIL when the barred cell is added as an SCell. Evidence source: the downloaded trace.",
        "- FAIL when the barred cell is added as an SCell, read via `SomeUndeclaredMo`. "
        "Evidence source: the downloaded trace."), m


# name, severity, expected_tag, mutate, hash_from_original, expected_verdict
CORRUPTIONS = [
    ("fabricated_quote",      "critical", "[grounding]",  _c_fabricated_quote,     False, "REJECT"),
    ("dropped_verification",  "critical", "[structural]", _c_dropped_verification, True,  "REJECT"),
    ("placeholder_goal",      "high",     "[structural]", _c_placeholder_goal,     True,  "REJECT"),
    ("unknown_required",      "critical", "[provenance]", _c_unknown_section,      False, "REJECT"),
    ("derived_no_reasoning",  "high",     "[provenance]", _c_derived_no_reasoning, False, "REJECT"),
    ("ungrounded_flag",       "high",     "[grounding]",  _c_ungrounded_flag,      False, "REJECT"),
    ("missing_quotes",        "critical", "[grounding]",  _c_no_quotes,            False, "REJECT"),
    ("tampered_after_hash",   "critical", "[integrity]",  _c_tampered_md,          True,  "REJECT"),
    ("schema_bad_provenance", "high",     "[schema]",     _c_schema_bad_provenance, False, "REJECT"),
    ("no_inconclusive_path",  "critical", "[verdict]",    _c_no_inconclusive,      False, "REJECT"),
    ("pass_by_absence",       "critical", "[verdict]",    _c_pass_by_absence,      False, "REJECT"),
    ("undeclared_mo",         "critical", "[planability]", _c_undeclared_mo,       False, "REJECT"),
    ("short_report",          "medium",   "[structural]", _c_short_report,         False, "NEEDS_REVIEW"),
]


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_mission(mdir: Path, md: str, manifest: dict, hash_source_md: str) -> None:
    mdir.mkdir(parents=True, exist_ok=True)
    (mdir / "validation").mkdir(exist_ok=True)
    (mdir / "mission.env").write_text(MISSION_ENV, encoding="utf-8")
    (mdir / "feature-source.md").write_text(FEATURE_SOURCE, encoding="utf-8")
    (mdir / "feature.md").write_text(md, encoding="utf-8")
    man = copy.deepcopy(manifest)
    # The declared hash is computed from hash_source_md: for the "tampered" case
    # that is the ORIGINAL md (so it mismatches the mutated md on disk); for
    # everything else it is the md actually written (so integrity is not the
    # thing under test).
    man["feature_md_sha256"] = _hash(hash_source_md)
    (mdir / "validation" / "feature-extraction.json").write_text(
        json.dumps(man, indent=2) + "\n", encoding="utf-8")


def _run_gate(mdir: Path) -> tuple[str, str]:
    proc = subprocess.run(
        [sys.executable, str(VALIDATOR),
         "--mission-dir", str(mdir),
         "--output", str(mdir / "validation" / "feature-extraction.json")],
        capture_output=True, text=True,
    )
    out = proc.stdout + proc.stderr
    if "OUTPUT: PASS" in out:
        status = "PASS"
    elif "OUTPUT: NEEDS_REVIEW" in out:
        status = "NEEDS_REVIEW"
    elif "OUTPUT: REJECT" in out:
        status = "REJECT"
    else:
        status = "ERROR"
    return status, out


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# Case model.
#
# A "case" is a uniform descriptor the evaluation loop consumes, regardless of
# whether it came from the EMBEDDED synthetic suite (code) or an ON-DISK fixture
# (data). Each case knows how to MATERIALIZE itself into a throwaway mission dir.
#
#   name              unique id
#   kind              "positive" (must PASS) | "negative" (must not PASS)
#   severity          informational tag (critical/high/medium/low/n a)
#   expected_verdict  PASS | REJECT | NEEDS_REVIEW
#   expected_tags     list of [tag] substrings the gate output MUST contain
#                     (empty for positives)
#   held_out          True = reserved from prompt/schema tuning (overfitting
#                     signal); False = tuning case
#   source            "embedded" | "fixture:<dir>"
#   materialize(dir)  write a complete mission (mission.env, feature-source,
#                     feature.md, validation/feature-extraction.json) into dir
# --------------------------------------------------------------------------- #
class Case:
    def __init__(self, name, kind, severity, expected_verdict, expected_tags,
                 held_out, source, materialize):
        self.name = name
        self.kind = kind
        self.severity = severity
        self.expected_verdict = expected_verdict
        self.expected_tags = expected_tags
        self.held_out = held_out
        self.source = source
        self.materialize = materialize


def _embedded_cases() -> list[Case]:
    """The built-in synthetic suite — always available, zero external deps. It
    is the gate's RULE-COVERAGE self-test (one case per violation class)."""
    cases: list[Case] = []

    def _mk_positive(d):
        _write_mission(d, FEATURE_MD, MANIFEST_BASE, FEATURE_MD)

    cases.append(Case(
        name="baseline", kind="positive", severity="n/a",
        expected_verdict="PASS", expected_tags=[], held_out=False,
        source="embedded", materialize=_mk_positive))

    for name, severity, tag, mutate, hash_from_orig, expected_verdict in CORRUPTIONS:
        def _mk(d, mutate=mutate, hash_from_orig=hash_from_orig):
            md, manifest = mutate(FEATURE_MD, copy.deepcopy(MANIFEST_BASE))
            hash_src = FEATURE_MD if hash_from_orig else md
            _write_mission(d, md, manifest, hash_src)
        cases.append(Case(
            name=name, kind="negative", severity=severity,
            expected_verdict=expected_verdict, expected_tags=[tag],
            held_out=False, source="embedded", materialize=_mk))
    return cases


def _fixture_cases(fixtures_dir: Path) -> list[Case]:
    """Load on-disk fixture cases. Each case is a sub-directory containing:
        case.json                         (metadata, see fixtures/README.md)
        mission.env
        <feature doc>                     (.md/.txt/.pptx; name set in mission.env)
        feature.md
        validation/feature-extraction.json
    The fixture is a COMPLETE mission; the harness copies it verbatim, so it can
    carry a real .pptx deck and a hand-authored/engineer-reviewed manifest."""
    cases: list[Case] = []
    if not fixtures_dir.exists():
        return cases
    for case_dir in sorted(p for p in fixtures_dir.iterdir() if p.is_dir()):
        meta_path = case_dir / "case.json"
        if not meta_path.exists():
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8"))

        def _mk(d, case_dir=case_dir):
            # Copy every file EXCEPT the metadata into the throwaway mission dir.
            d.mkdir(parents=True, exist_ok=True)
            for item in case_dir.iterdir():
                if item.name == "case.json":
                    continue
                dest = d / item.name
                if item.is_dir():
                    shutil.copytree(item, dest, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, dest)

        kind = meta.get("kind", "negative")
        cases.append(Case(
            name=meta.get("name", case_dir.name),
            kind=kind,
            severity=meta.get("severity", "n/a"),
            expected_verdict=meta.get("expected_verdict",
                                      "PASS" if kind == "positive" else "REJECT"),
            expected_tags=meta.get("expected_tags", []),
            held_out=bool(meta.get("held_out", False)),
            source=f"fixture:{case_dir.name}",
            materialize=_mk))
    return cases


def _evaluate_case(case: Case, mission_dir: Path) -> dict:
    """Materialize a case into mission_dir, run the gate, and score it."""
    case.materialize(mission_dir)
    status, out = _run_gate(mission_dir)
    verdict_ok = status == case.expected_verdict
    tags_present = all(t in out for t in case.expected_tags)
    is_false_approval = case.kind == "negative" and status == "PASS"
    behaved = verdict_ok and tags_present
    return {
        "case": case.name,
        "source": case.source,
        "kind": case.kind,
        "severity": case.severity,
        "held_out": case.held_out,
        "expected_outcome": case.expected_verdict,
        "actual_outcome": status,
        "expected_tags": case.expected_tags,
        "tags_present": tags_present,
        "false_approval": is_false_approval,
        "behaved_as_expected": behaved,
        "detail": None if behaved else out.strip(),
    }


def run(threshold: float, out_path: Path | None, fixtures_dir: Path,
        subset: str) -> int:
    # Each case runs in its OWN mission dir placed DIRECTLY under missions/ (one
    # level below the repo root), because the planner round-trip the gate invokes
    # resolves repo-shared files via a hardcoded ../../ relative to the mission
    # dir. A nested dir would break that resolution and fail the round-trip for
    # the wrong reason. We use a shared prefix so cleanup is unambiguous.
    prefix = "_fa_bench_"
    created: list[Path] = []

    def _mission_dir(name: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_]+", "_", name)
        d = MISSIONS_DIR / f"{prefix}{safe}"
        if d.exists():
            shutil.rmtree(d)
        created.append(d)
        return d

    # Assemble the case list: embedded synthetic suite (always) + on-disk
    # fixtures (if any). Then apply the subset filter (held-out / tuning / all).
    cases = _embedded_cases() + _fixture_cases(fixtures_dir)
    if subset == "held-out":
        cases = [c for c in cases if c.held_out]
    elif subset == "tuning":
        cases = [c for c in cases if not c.held_out]

    results = []
    try:
        for i, case in enumerate(cases):
            results.append(_evaluate_case(case, _mission_dir(f"{i:02d}_{case.name}")))

        def _metrics(rows: list[dict]) -> dict:
            negs = [r for r in rows if r["kind"] == "negative"]
            fa = sum(1 for r in negs if r["false_approval"])
            return {
                "cases": len(rows),
                "positives": sum(1 for r in rows if r["kind"] == "positive"),
                "negatives": len(negs),
                "false_approvals": fa,
                "false_approval_rate": round(fa / len(negs), 4) if negs else 0.0,
                "wrong_verdict": sum(1 for r in rows if not (r["actual_outcome"] == r["expected_outcome"])),
                "wrong_reason": sum(1 for r in rows if r["actual_outcome"] in ("REJECT", "NEEDS_REVIEW") and not r["tags_present"]),
            }

        overall = _metrics(results)
        tuning = _metrics([r for r in results if not r["held_out"]])
        held_out = _metrics([r for r in results if r["held_out"]])

        report = {
            "computed_at": _now(),
            "validator": str(VALIDATOR.relative_to(REPO_ROOT)),
            "fixtures_dir": str(fixtures_dir.relative_to(REPO_ROOT)) if fixtures_dir.exists() else None,
            "subset": subset,
            "threshold_false_approval_rate": threshold,
            "overall": overall,
            "tuning_subset": tuning,
            "held_out_subset": held_out,
            "cases": results,
        }

        print("=== FEATURE AUTHOR BENCHMARK ===")
        print(f"  subset={subset}  fixtures={'yes' if _fixture_cases(fixtures_dir) else 'none'}")
        for r in results:
            mark = "OK " if r["behaved_as_expected"] else "XX "
            ho = "H" if r["held_out"] else " "
            tags = ",".join(r["expected_tags"]) or "-"
            print(f"  [{mark}{ho}] {r['case']:<24} {r['source']:<20} sev={r['severity']:<8} "
                  f"-> {r['actual_outcome']:<12} (want {r['expected_outcome']} via {tags})")
        print(f"  OVERALL : {overall['cases']} cases, {overall['negatives']} neg, "
              f"false_approvals={overall['false_approvals']} "
              f"rate={overall['false_approval_rate']} (threshold={threshold})")
        if tuning["cases"]:
            print(f"  TUNING  : {tuning['negatives']} neg, rate={tuning['false_approval_rate']}")
        if held_out["cases"]:
            print(f"  HELD-OUT: {held_out['negatives']} neg, rate={held_out['false_approval_rate']}  "
                  "(the trustworthy number — never tuned against)")
        else:
            print("  HELD-OUT: (none yet — add fixtures with \"held_out\": true for an "
                  "overfitting signal)")
        if overall["wrong_verdict"]:
            print(f"  WARNING: {overall['wrong_verdict']} case(s) produced the WRONG verdict")
        if overall["wrong_reason"]:
            print(f"  WARNING: {overall['wrong_reason']} case(s) flagged for the WRONG reason")

        if out_path:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            print(f"  written -> {out_path}")

        all_behaved = all(r["behaved_as_expected"] for r in results)
        rate_ok = overall["false_approval_rate"] <= threshold
        return 0 if (all_behaved and rate_ok) else 1
    finally:
        for d in created:
            if d.exists():
                shutil.rmtree(d)


def main() -> int:
    ap = argparse.ArgumentParser(description="Feature Author benchmark (embedded suite + on-disk fixtures).")
    ap.add_argument("--out", type=Path, help="Optional path to write the JSON report.")
    ap.add_argument("--max-false-approval-rate", type=float, default=0.0,
                    help="Max tolerated false-approval rate on the negative subset (default 0.0).")
    ap.add_argument("--fixtures", type=Path, default=FIXTURES_DIR,
                    help=f"Directory of on-disk fixture cases (default {FIXTURES_DIR.name}).")
    ap.add_argument("--subset", choices=["all", "held-out", "tuning"], default="all",
                    help="Which cases to run: all (default), only held-out, or only tuning.")
    args = ap.parse_args()
    if not VALIDATOR.exists():
        print(f"setup error: validator not found at {VALIDATOR}", file=sys.stderr)
        return 2
    return run(args.max_false_approval_rate, args.out, args.fixtures.resolve(), args.subset)


if __name__ == "__main__":
    sys.exit(main())
