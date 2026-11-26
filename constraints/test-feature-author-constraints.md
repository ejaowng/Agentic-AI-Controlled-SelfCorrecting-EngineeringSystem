# Test Feature Author Constraints

## Purpose
`feature.md` is the single source of truth for the whole pipeline. These rules
make its authoring strict and feature-independent, so a new feature document can
be dropped in and produce a correct `feature.md` with no code edits.

## Grounding Rules (MANDATORY)
- Every factual claim in `feature.md` must trace to a verbatim quote from the
  feature document, recorded in `feature-extraction.json`.
- Quotes must be real substrings of the extracted document text. Do NOT
  paraphrase a quote and present it as a source quote — the gate re-checks it.
- Sections marked `grounding_required=false` in `feature-sections.json` (the
  generic logging sequence, the analysis log filename) restate repo convention
  and may be written without a document quote.

## Provenance Rules (MANDATORY)
- Every manifest section must declare `provenance`: `SOURCE`, `DERIVED`, or
  `UNKNOWN`.
- `SOURCE` = stated in the document; cite >=1 verbatim quote.
- `DERIVED` = inferred from documented facts; cite the fact quote(s) AND provide a
  `reasoning` note. A guess dressed up as DERIVED is a violation.
- `UNKNOWN` on a grounding-required section is forbidden — set `status = STOP` and
  name the gap. Never silently convert an unknown into a fact.

## Planability Rules (MANDATORY)
`feature.md` must be consumable by the planner, not just well-formed. The gate
(`[planability]` checks, plus the planner round-trip) requires:
- Every MO referenced (in `backtick` form) in the Testing Method or Verification
  Criteria is also declared in Key MOs — so the planner can create a
  check-and-create step for it.
- If the verdict depends on traffic/throughput, the Traffic Pattern section
  provides that traffic — the test must exercise what it verifies.
A feature.md that references undeclared MOs or verifies traffic it never
describes is a CRITICAL defect and is rejected.

## Verdict Logic Rules (MANDATORY)
The Verification Criteria section is the test's pass/fail contract. The gate
(`[verdict]` checks) requires:
- An explicit PASS, FAIL, and INCONCLUSIVE / invalid-run path. A run where the
  behaviour was never exercised (e.g. no traffic flowed) must be marked
  inconclusive and re-collected, never silently PASSed.
- Each verdict names a concrete evidence source (trace / log / iPerf summary),
  not an assumption.
- PASS rests on a POSITIVE observation that the expected behaviour occurred —
  not merely on the absence of a failure ("no error", "nothing seen"). A
  pass-by-absence verdict is a CRITICAL defect and is rejected.

## Artifact Integrity Rules (MANDATORY)
- The manifest must carry `feature_md_sha256` = the sha256 of the exact `feature.md`
  that was validated. The OUTPUT gate recomputes the on-disk hash and REJECTs on
  mismatch, so approval applies only to the artifact that passed. Recompute the
  hash after any edit to `feature.md`.

## Do-Not-Invent Rules (MANDATORY)
- If a required section cannot be grounded in the document, set `status = STOP`
  and name the missing item. Never guess, and never reuse another feature's
  content (no barred-cell / SCell / CA / PMM defaults).
- Pull all node/connection facts (device id, node id, iPerf server/port/duration,
  log name) from `mission.env`. Never hardcode them in `feature.md`.

## Logging Sequence Rules (MANDATORY)
- The `## Logging Sequence` section is reusable, cross-feature procedural
  knowledge the feature document does NOT contain. Do NOT invent it and do NOT
  copy it from another feature. Source it from the log-collection PROFILE catalog
  `scaffold/validation/log-collection-profiles.json`.
- Select the profile named by `mission.env` `LOG_PROFILE` (default
  `RCA_CALL_FLOW`; `THROUGHPUT_SHORT` for throughput/Tput tests) and render that
  profile's ordered steps verbatim into the section.
- Mark the `logging` manifest section `provenance = DERIVED` with
  `reasoning = "repo log-collection profile <id>"` (grounding is not required for
  this section, consistent with `feature-sections.json`).
- The `[logging]` OUTPUT gate re-checks that the rendered section contains the
  selected profile's mandatory phrases IN ORDER. A wrong, garbled, out-of-order,
  or omitted sequence — or a `LOG_PROFILE` not in the catalog — is a CRITICAL
  defect and is rejected.

## Analysis Log File Rules (MANDATORY)
- The `## Analysis Log File` section names the trace file the downstream analyzer
  downloads and reads. Do NOT guess or invent the filename and do NOT reuse
  another mission's label. Source it from the mission LOG MASK
  `<NODE_TYPE>_Log.txt` (`NODE_TYPE` from `mission.env`, e.g. `CRGNB_Log.txt`).
- Extract the `LOG_TRACE_...log` token from the mask's redirect line
  (`l $moncommand > LOG_TRACE_01_$nodename_$(date +%Y%m%d_%H%M%S)_RAC_TEST12_10.log &`)
  and render that real trace name into the section, keeping the per-run node/date
  segments as `<nodename>` / `<YYYYMMDD_HHMMSS>` placeholders (they are wildcarded
  by the analyzer; the FIXED literals — prefix and suffix — must be exact).
- Also reference `results/log-run-start.json` (`run_start_iso` / `run_start_epoch`)
  as the authoritative run timestamp the downloader uses as a freshness guard.
- Mark the `analysis_log_file` manifest section `provenance = DERIVED` with
  `reasoning = "mission log mask <NODE_TYPE>_Log.txt"` (grounding is not required
  for this section, consistent with `feature-sections.json`).
- The `[analysis-log]` OUTPUT gate re-checks that the section carries the mask
  token's fixed literals IN ORDER. A wrong, invented, or out-of-order trace name
  is a CRITICAL defect and is rejected. (If the mask or token cannot be
  established, the gate does not fire — it never invents a requirement.)

## Input Validation (MANDATORY — before authoring)
- Do not begin until the INPUT gate passes:
  `python3 "$SCAFFOLD_DIR/validation/validate_feature_author.py" --mission-dir "$MISSION_DIR" --input`
  returns `INPUT_VALID`.
- The feature document must exist, be readable, and yield non-trivial extractable
  text. A document that extracts to near-empty is `INPUT_INVALID` — do not author
  from it.

## Output Validation (MANDATORY — after authoring)
- Emit both `feature.md` and `validation/feature-extraction.json` conforming to
  `validation/feature-author-output-schema.json`.
- Every required section in `feature-sections.json` must be present, non-trivial
  (meets `min_chars`), and — when grounding is required — grounded with real
  quotes.
- The generated `feature.md` must be consumable by the next stage: the gate's
  round-trip check regenerates `test-planner-input.json` and runs the planner
  INPUT gate; a `feature.md` that breaks it is rejected.
- The file is accepted only when the OUTPUT gate returns `PASS`. The gate
  classifies every violation by severity (CRITICAL | HIGH | MEDIUM | LOW) and
  returns one of three verdicts:
  - `PASS` (exit 0) — no violations; accepted.
  - `REJECT` (exit 1) — at least one CRITICAL/HIGH violation; fix and re-run.
  - `NEEDS_REVIEW` (exit 3) — only MEDIUM/LOW gaps; correct them and re-run to
    reach `PASS`. NEEDS_REVIEW is NOT acceptance.
  After `${N}` failed attempts, fall back to `status = STOP`.
