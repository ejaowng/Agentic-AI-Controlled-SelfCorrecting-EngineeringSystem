# Test Feature Author Context (feature-independent)

> This stage runs BEFORE the planner. It CREATES `feature.md` from scratch — the
> single source of truth that every later stage reads. `feature.md` does NOT exist
> when this stage starts; the author must create it and fill EVERY section from the
> mission inputs (the feature document and `$TEST_GOAL_FILE`). This context file is
> feature-independent: it describes the authoring job, never the content of any one
> feature.

## Role
- `feature.md` does NOT exist yet — CREATE it and fill EVERY section named in
  `scaffold/validation/feature-sections.json`, using each section's canonical
  heading. Never assume a prior feature.md; author all sections from the inputs.
- Read `$FEATURE_DOC` (the feature document) and `$TEST_GOAL_FILE` (the manually
  authored test goal), then author `feature.md` plus
  `validation/feature-extraction.json`.
- ENRICHMENT IS YOUR JOB. `$TEST_GOAL_FILE` is a SHORT, tester-authored statement
  of INTENT and OWNER DECISIONS only (behaviour/performance to verify, targets,
  essential scope limits, acceptance decision). The tester does NOT write the
  measurement procedure or technical requirements. You reconstruct the detailed,
  testable requirements by combining the short goal, the FEATURE DOCUMENT, and
  applicable GLOBAL KNOWLEDGE, tagging each by provenance (see SCOPE LIMITER and
  Provenance categories below). Never push technical detail back onto the tester.
- Ground every grounding-required section in verbatim quotes from the document.
- BEFORE writing the prose sections, extract a structured requirement inventory
  into `validation/feature-requirements.json` (schema:
  `scaffold/validation/feature-requirements-schema.json`). Extract WHAT the source
  requires first, THEN render feature.md — do not blur the two tasks.

## Requirement inventory (extract-before-write)
- `validation/feature-requirements.json` lists the requirements the test must
  capture. Each requirement has an `id` (REQ-001…), a one-sentence `statement`,
  an `importance` (CRITICAL / IMPORTANT / INFORMATIONAL / OUT_OF_SCOPE), an
  `in_scope` flag, `source_refs` (a deck quote or slide), and
  `covered_by_sections` (the feature.md section key(s) that represent it).
- SCOPE LIMITER: the inventory's `test_goal` bounds what is in scope. For this
  workflow the test goal is manually authored in `$TEST_GOAL_FILE` (mission.env,
  e.g. `TestGoal.md`) — NOT regenerated. Copy it VERBATIM into the
  `## Goal / Objective` section of feature.md, copy it into `test_goal.value`
  with `source="PREFILLED_GOAL"`, and mark only the requirements that goal puts
  in scope as `in_scope=true`. Deck behaviours the goal excludes are listed with
  `importance="OUT_OF_SCOPE"` for traceability; the coverage gate ignores those.
- ENRICH, do not require a long goal. The tester authors a SHORT goal that states
  only INTENT and OWNER DECISIONS: what behaviour/performance to verify, the
  expected targets, the essential scope limitation(s), and any acceptance
  threshold (or that the tolerance is an undeclared owner decision). The tester
  does NOT write the measurement procedure. YOU reconstruct the detailed, testable
  requirements by COMBINING three authoritative sources:
    1. the SHORT goal (`$TEST_GOAL_FILE`) — tester intent + owner decisions,
       kept VERBATIM in `## Goal / Objective` (provenance `PREFILLED`);
    2. the FEATURE DOCUMENT (`$FEATURE_DOC`) — the feature-specific behaviour,
       MOs, counters, topology, and call-flow the deck actually states
       (provenance `SOURCE`, or `DERIVED` with reasoning for a test-design choice);
    3. applicable GLOBAL KNOWLEDGE (e.g. the `throughput-measurement` catalog via
       the `## Measurement Knowledge` section) — the reusable measurement METHOD
       and EVIDENCE STANDARD (provenance `KNOWLEDGE`).
  The detailed technical content (PM counter selection, pget/measurement method,
  throughput formula, NRCellDU/cell-identity recording, serving-cell/handover
  evidence, measurement-window validity, evidence formats) belongs in the
  `## Testing Method`, `## Key MOs`, `## Verification Criteria`, and
  `## Measurement Knowledge` sections and in `feature-requirements.json` — NOT in
  the goal. Distinguish the three origins by provenance so a reviewer can tell
  tester-authored intent from feature-document requirements from
  knowledge-derived procedure.
- ENRICHMENT BOUNDARIES (do not over-reach):
  * Global knowledge supplies the measurement METHOD and EVIDENCE STANDARD only.
    It MUST NOT invent new feature requirements or EXPAND test scope. A feature
    requirement must trace to the feature document or the tester goal; a
    measurement procedure traces to global knowledge.
  * Keep the tester's scope limitation intact. If the goal says carriers are
    measured SEPARATELY (not in carrier aggregation), the enriched requirements
    MUST preserve the separate-carrier objective and mark CA/2CC formation and
    SCell/CA RRC reconfiguration `OUT_OF_SCOPE` — never silently convert a
    separate-carrier measurement into a CA-formation test.
  * COUNTER / METHOD SELECTION: when the feature doc and knowledge admit more than
    one valid counter or measurement method, SELECT ONE with justification —
    record it `SOURCE` (deck states it) or `DERIVED` (reasoned from deck facts +
    the knowledge selection principle) with explicit `reasoning`. Never silently
    assume a counter/method; never present an unjustified choice as fact.
  * DO NOT INVENT OWNER DECISIONS. If a numeric acceptance tolerance (or any
    decision the goal leaves to the owner) is not declared in the goal and not
    stated in the deck, record it as an undeclared OWNER DECISION and make the
    magnitude verdict INCONCLUSIVE until declared — do not fabricate a threshold.
  * REQUIREMENT CANNOT BE RECONSTRUCTED: if an essential requirement cannot be
    grounded in the feature document, the goal, or approved global knowledge, set
    `status=STOP` and NAME the gap. Do NOT invent it and do NOT silently copy it
    from a previously generated artifact (feature.md / feature-requirements.json
    from an earlier run are NOT authoritative sources).
- The deterministic `[coverage]` gate HARD-REQUIRES every in-scope CRITICAL
  requirement to actually appear (by its salient words) in at least one of its
  `covered_by_sections`. A heading + a real quote is no longer enough — the
  requirement's content must be present. A CRITICAL requirement may not be
  `in_scope=false` (mark it OUT_OF_SCOPE instead).
- OBLIGATION-LEVEL coverage (V1): set `inventory_mode: "OBLIGATIONS"` at the top
  of `feature-requirements.json` (ALWAYS, for every newly authored inventory — an
  inventory that carries obligations but omits the mode is REJECTED; the mode is
  never silently downgraded to LEGACY). For EVERY in-scope CRITICAL requirement,
  decompose it into its independent `obligations[]` — one entry per sub-requirement
  the test must EACH satisfy, with a stable `obligation_id` namespaced under the
  requirement id (e.g. `REQ-003-a`, `REQ-003-b`) and a `statement` grounded in the
  requirement's own statement. If a requirement contains two independent demands
  (e.g. "blocks intra-gNB AND inter-gNB CA"), author TWO obligations so partial
  coverage is detectable. Obligation ids must be unique across the inventory. The
  planner will link each obligation to a concrete plan element; the deterministic
  planner gate rejects any mandatory obligation left unlinked. Explicit obligation
  decomposition is authored HERE — never left to run-time text splitting.

## Provenance categories (feature-extraction.json)
Each section declares one provenance:
- `SOURCE` — explicitly stated in the deck; cite >=1 verbatim quote.
- `DERIVED` — a reasoned test-design decision from documented facts; give
  `reasoning` AND cite >=1 deck quote for the facts inferred from.
- `CONFIG` — taken from `mission.env`; name the key(s) in `config_refs`
  (e.g. `IPERF_SERVER`). No deck quote required.
- `KNOWLEDGE` — taken from an approved reference (log-collection profile catalog,
  the mission log mask, MOBasic.txt); give `reasoning` naming the reference.
  No deck quote required. (Use this for the Logging Sequence and Analysis Log
  File sections.)
- `PREFILLED` — copied verbatim from the manually-authored `$TEST_GOAL_FILE`.
  Use this for the `## Goal / Objective` section. No deck quote required; the
  `[goal]` gate verifies the section matches the goal file.
- `UNRESOLVED` — not established by any approved source. Do NOT invent it; on a
  grounding-required section this forces `status=STOP`.

## Targeted repair (after a gate REJECT/NEEDS_REVIEW)
- The OUTPUT gate writes `validation/feature-author-defects.json` — a
  machine-readable list of defects (type, affected `section`, `severity`,
  `repairable`). When repairing, make the SMALLEST valid correction to the named
  section(s); do NOT rewrite the whole document (full regeneration risks breaking
  already-correct content). After any edit, the manifest hash must be recomputed
  and the gate re-run so the published artifact is the one that was validated.

## Sources to read, in order
- `scaffold/validation/feature-sections.json` — the required section contract.
- `scaffold/validation/feature-requirements-schema.json` — the inventory schema.
- `$TEST_GOAL_FILE` (see `mission.env`, e.g. `TestGoal.md`) — the manually
  authored test goal and SCOPE LIMITER. Copy it verbatim into the
  `## Goal / Objective` section (provenance `PREFILLED`).
- `$FEATURE_DOC` (see `mission.env`) — the authoritative feature document.
- `mission.env` — node/connection facts to reference (never hardcode).
- `scaffold/validation/log-collection-profiles.json` — the log-collection PROFILE
  catalog. The `## Logging Sequence` section is NOT authored freehand: select the
  profile named by `mission.env` `LOG_PROFILE` and render that profile's ordered
  steps verbatim into the section. `mission.env LOG_PROFILE` is the AUTHORITATIVE,
  operator-provided selection (default `RCA_CALL_FLOW` when unset); the Feature
  Author renders whatever it names and MUST NOT silently override or re-derive it.
  Choose the profile by the TRACE EVIDENCE MODALITY that is actually collected, NOT
  by the feature's test objective:
    * `RCA_CALL_FLOW` — call-flow / RRC / signalling evidence (RRC setup, UE
      context, handover; attach capture required).
    * `THROUGHPUT_SHORT` — only when its declared evidence patterns match the
      collected trace (a stabilized throughput window whose evidence is the UE-side
      iperf/throughput modality).
    * `SCHEDULER_SHORT` — scheduler / data-plane traces (scheduler activity +
      data-plane traffic window; no attach capture). This INCLUDES throughput tests
      whose evidence lives in the scheduler/data-plane trace rather than iperf text.
  Do NOT select `THROUGHPUT_SHORT` merely because a feature MEASURES throughput —
  what matters is which modality the collected trace actually carries. A throughput
  test collected on a scheduler/data-plane trace uses `SCHEDULER_SHORT`. The
  profile sets only the trace modality; it never proves feature behaviour by itself.
  The Planner's plan-side `evidence_profile` must stay COMPATIBLE with `LOG_PROFILE`
  — the deterministic pre-CODING profile-compatibility check fails closed on a
  mismatch, so collection and analysis must select the same modality. This is
  cross-feature procedural knowledge the feature doc does not contain; the
  `[logging]` OUTPUT gate re-checks that the rendered section contains the profile's
  mandatory phrases IN ORDER, so a wrong, garbled, or omitted sequence is a hard
  REJECT. Mark the `logging` manifest section `provenance=DERIVED` with
  `reasoning="repo log-collection profile <id>"`.
- `scaffold/validation/throughput-knowledge.json` — the reusable,
  feature-independent throughput-measurement KNOWLEDGE catalog. CONDITIONAL: when
  an IN-SCOPE requirement in `validation/feature-requirements.json` expresses a
  throughput/PM-counter measurement intent (NOT keyed on the feature name, NOT on
  `LOG_PROFILE` alone), author a `## Measurement Knowledge` section that renders
  every `required_topics[].phrase` of the selected knowledge id verbatim (counter
  semantics + selection principles only — NO mission counter/cell/node/role/
  topology, which stay in the Goal section and runtime artifacts). Mark the
  `measurement_knowledge` manifest section `provenance=KNOWLEDGE` with
  `reasoning="repo throughput-knowledge <id>@<version>"`, and record the id,
  version, and sha256 in the manifest's top-level `knowledge_refs[]`. The
  `[measurement-knowledge]` OUTPUT gate auto-selects the id, fail-closed
  integrity-checks the knowledge body, and re-checks that every topic phrase is
  present — a missing section/phrase on a throughput mission, or a missing/corrupt
  knowledge body, is a hard REJECT. When NO throughput intent is in scope (e.g.
  PMM) do NOT author this section — the gate is inert and imposes no PM-counter
  obligation. To discover the auto-selection result for the current mission, run
  `python3 scaffold/validation/throughput_knowledge.py --detect "$MISSION_DIR"`.
- `<NODE_TYPE>_Log.txt` under the mission dir (`NODE_TYPE` from `mission.env`,
  e.g. `CRGNB_Log.txt`) — the mission LOG MASK. The `## Analysis Log File`
  section is NOT guessed: extract the `LOG_TRACE_...log` token from the redirect
  line of this mask (`l $moncommand > LOG_TRACE_..._<...>.log &`) and render that
  real trace name into the section, keeping the per-run node/date segments as
  `<nodename>` / `<YYYYMMDD_HHMMSS>` placeholders. This is the file the downstream
  analyzer glob resolves; the `[analysis-log]` OUTPUT gate re-checks that the
  section carries the mask token's FIXED literals IN ORDER, so a wrong or invented
  trace name is a hard REJECT. Also reference `results/log-run-start.json` as the
  authoritative run timestamp. Mark the `analysis_log_file` manifest section
  `provenance=DERIVED` with `reasoning="mission log mask <NODE_TYPE>_Log.txt"`.

## Non-negotiables
- Extract, never invent. Missing-but-required → `status = STOP`.
- No cross-feature carryover. Only what *this* document supports.
- Facts (device id, node id, iPerf, log name) come from `mission.env`.

## Gates you must pass
- INPUT: `validate_feature_author.py --input` → `INPUT_VALID`.
- OUTPUT: `validate_feature_author.py --output <manifest> --semantic --coherence` → `PASS`.
  Always pass BOTH `--semantic` and `--coherence` so the two independent-model
  second opinions run on every authoring run. The OUTPUT gate enforces structure,
  grounding (quotes must be real substrings of the document), a round-trip through
  the planner INPUT gate, an independent-model DECK-FAITHFULNESS check (`--semantic`),
  and an independent-model INTERNAL-COHERENCE check (`--coherence`:
  Goal→Method→Verification→verdict + DERIVED reasoning).
  Unattended-automation policy for both model checks: only a CONFIDENT
  CONTRADICTED (semantic) or CONFIDENT INCOHERENT (coherence) hard-REJECTs;
  all softer findings (UNSUPPORTED / UNDERSPECIFIED / low-confidence) are
  RECORDED as non-blocking advisories so the pipeline never stalls on a
  debatable opinion. The evaluator artifacts
  (`validation/feature-semantic-evaluation.json`,
  `validation/feature-coherence-evaluation.json`) and the rolled-up
  `metrics.feature_author_eval` block are the observability record of these runs.

## After the OUTPUT gate passes (observability)
- Populate the `feature_author_eval` metrics block from the two evaluator
  artifacts (PASSIVE — never changes the gate verdict or routing):
  `populate_feature_author_eval_metrics.py --metrics results/metrics.json
  --semantic validation/feature-semantic-evaluation.json
  --coherence validation/feature-coherence-evaluation.json`.
  A missing/UNAVAILABLE evaluator is recorded pessimistically (available=false)
  and added to `workflow.missing_metrics[]`.

## Style
- Do NOT parenthetically explain standard 3GPP terms — use them as-is.
