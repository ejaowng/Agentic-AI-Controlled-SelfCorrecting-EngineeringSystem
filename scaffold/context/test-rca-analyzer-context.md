# Test RCA Analyzer Context (feature-independent)

> The expected feature behavior and root-cause hints live in `feature.md`.
> Read `feature.md` to ground the analysis.

## Role
- Determine the exact root cause of the test failure.
- Classify as fixable (plan gap, env issue, intermittent) or not fixable
  (feature bug).

## Analysis Approach
- Use the root-cause hints in `feature.md` to distinguish a plan gap from a
  feature bug (e.g. whether the required MOs were configured and whether the
  expected values were actually set on the node).
- Use `elex-cli ask` to verify expected behavior against CPI documentation.

## Connection
- Use injected environment variables from `mission.env` for debug commands:
  `$MOSHELL_HOST` / `$MOSHELL_USER` / `$MOSHELL_PASSWORD`, `$NODE_IP`.

---

## State RCA execution

The engine only routes you here after a failing analysis.

⚠️ MANDATORY: read `$REPO_ROOT/constraints/test-rca-analyzer-constraints.md` NOW and obey every rule.

Read also:
- `feature.md` — expected feature behavior and root-cause hints.

---

## §RCA.6 Episodic Memory Retrieval (runs INSIDE RCA, after the §1a INPUT gate, BEFORE the §RCA.5 pipeline)

Confidence-enhancement layer (see `workflow-prompt.md` → §1.2 / Appendix D). ADVISORY
and PASSIVE: it recalls similar past FAILURES to inform the analysis — it NEVER
replaces the RCA gate, NEVER authorizes a fix (only the Fix Validator does), and
NEVER overrides live state. **Skip entirely if `metrics.memory.available` is false.**

The RCA query is DIFFERENT from the Planner's: it is a FAILURE SIGNATURE ("given
these observed symptoms + evidence + failed commands + MO state, what happened
before?"), not a feature-name match — so it retrieves episodes with a similar
failure *shape*, not merely the same feature:

```bash
# 1. Build the RCA failure-signature query from this iteration's real evidence:
python3 $SCAFFOLD_DIR/validation/memory_bank.py build-query --consumer rca \
  --mission $MISSION_DIR/results/mission.json \
  --analyzer-output $MISSION_DIR/results/results.json \
  --rca-input $MISSION_DIR/validation/test-rca-analyzer-input.json \
  --out $MISSION_DIR/results/memory/rca-query.json
# 2. Capture CURRENT live MO/attr readings into live-state.json (the ones your debug
#    commands already read from the node) so contradiction detection can run, then:
python3 $SCAFFOLD_DIR/validation/memory_bank.py retrieve --consumer rca \
  --store "$REPO_ROOT/knowledge/episodic-memory" \
  --query-file $MISSION_DIR/results/memory/rca-query.json --top-k 10 \
  --live-state $MISSION_DIR/results/memory/live-state.json \
  --out $MISSION_DIR/results/memory/rca-retrieved.json
# 3. Standalone applicability/contradiction record + PASSIVE audits (never gate you):
python3 $SCAFFOLD_DIR/validation/memory_bank.py applicability --consumer rca \
  --store "$REPO_ROOT/knowledge/episodic-memory" \
  --live-state $MISSION_DIR/results/memory/live-state.json \
  --out $MISSION_DIR/results/memory/rca-applicability.json
python3 $SCAFFOLD_DIR/validation/validate_memory_retrieval.py \
  --output $MISSION_DIR/results/memory/rca-retrieved.json --consumer rca
python3 $SCAFFOLD_DIR/validation/validate_memory_applicability.py \
  --output $MISSION_DIR/results/memory/rca-applicability.json
```

**Memory Contradiction Detection (the key RCA safeguard):** the orchestrator labels
a memory `CONTRADICTED` when its historical validated fix targets a parameter whose
LIVE value is already the resolved value (the fix is already in place — reusing it
teaches nothing / masks the real cause). CONTRADICTED/NOT_APPLICABLE memories are
excluded from `selected` regardless of similarity. Use ONLY the `selected` Top-20,
and for each:
1. Confirm the historical failure pattern actually exists in THE CURRENT evidence
   package (R0) before leaning on it — a similar signature is a hypothesis to test,
   not a conclusion.
2. If a prior `REJECTED_FIX` matches a fix you are about to propose, do NOT re-propose
   it unless the current evidence materially differs (flag it if you do — this is
   recorded as `rejected_fix_recurrence`).
3. Never upgrade an INFERRED cause to CONFIRMED because memory agrees — memory is not
   evidence of the current node's state. Live readings and this run's logs win.

Record the memory ids you used in `metrics.memory.memory_used_by_rca` (+ retrieval
stats per the §1.2 update map). The retrieved memories are advisory inputs to the
§RCA.5 R0 evidence package; the authoritative RCA gate (§RCA.9) and the Fix Validator
are unchanged.

## §RCA.5 RCA Quality Pipeline (runs INSIDE RCA, between the INPUT gate and the OUTPUT gate)

Reasoning-layer enhancement (see `workflow-prompt.md` → "Planner & RCA Quality
Pipelines"). It does NOT add a state and does NOT replace
`validate_test_rca_analyzer.py` (the authoritative RCA gate, §RCA.9) — and it
NEVER authorizes a fix: the deterministic **Fix Validator** remains the sole
authority that lets a fix enter the retry loop. Run it AFTER the §1a INPUT gate
passes and BEFORE the RCA OUTPUT gate.

Emit one aggregated artifact at `results/rca-quality/rca-final-quality.json`
conforming to `$SCAFFOLD_DIR/validation/rca-quality-output-schema.json` (see
`rca-quality-output.example.json`). Because RCA is the most hallucination-prone
agent, the guardrails here are EVIDENCE-grounded. Stages:

- **R0 — Evidence package.** Freeze the validated inputs into an immutable
  `evidence_package`: the attested failure, each `evidence_ref` (ref_id → source →
  location, category OBSERVED/INFERRED/CONFIRMED/UNKNOWN), the environment-state
  source (`live_or_captured_execution_state` or `unavailable` — never a snapshot
  presented as live), and any prior-iteration fix. Attach any §RCA.6 retrieved
  memories as ADVISORY historical context ONLY — tagged as such, never mixed into
  the evidence refs and never counted as evidence of the current node's state.
  Preserve contradictions; never silently modify the failure context. All
  candidates use this one package.
- **R1 — Multi-perspective sampling.** 3 independent RCA candidates (distinct
  seeds, temp 0.7, up to 2 retries), each a *perspective* on the SAME evidence —
  `EVIDENCE_FIRST`, `CONFIG_MO_SEQUENCE`, `ALTERNATIVE_CONTRADICTION`. These are
  reasoning angles, not three independent truths.
- **R2 — Evidence-based guardrails** (`checker: "semantic_check_rca"`, one per
  candidate). Compare structured claims/hypotheses/fixes against the evidence
  package — do not ask the model to grade its own prose. Blocking (`ERROR`)
  categories:
  - `FAILURE_PATHWAY` — the causal chain explains the observed failure using cited
    evidence.
  - `EVIDENCE_REFERENCE` — every critical claim points to an existing evidence ref.
  - `EVIDENCE_CATEGORY` — an inferred claim is labeled INFERRED, not CONFIRMED.
  - `ROOT_CAUSE_SUPPORT` — a HIGH/CONFIRMED root cause has CONFIRMED/OBSERVED support.
  - `FIX_ALIGNMENT` — each fix addresses the referenced hypothesis/failure (not an
    unrelated MO).
  - `FIX_SCOPE` — the proposed change is machine-checkable (MO, parameter,
    before/proposed_after). Non-blocking: `CONTRADICTION` as a `WARNING` for the
    Critic.
- **R3 — Score & select.** Only eligible (0 blocking) candidates:
  `total = i_pathway (0|3) + i_fix (0|2) + i_evidence (0|1)`. Select the highest
  eligible total; deterministic tie-break; the score may never override an evidence
  guardrail. A legitimate selection may have `fix_suggestions=[]` when no fix is
  supported.
- **R4 — Critic** (shared `critic-output-schema.json`). Check that the pathway is
  evidence-supported, that an INFERRED cause is not upgraded to CONFIRMED, that
  contradictions are acknowledged, that the fix targets the root cause (not a
  symptom) without needless MO churn, and that the classification (FIXABLE /
  FEATURE_BUG) is supported. The Critic may NOT authorize a fix.
- **R5 — One refinement pass** (`pass_number ≤ 1`). Apply supported critiques
  WITHOUT upgrading evidence certainty: do not invent log lines, do not remove
  contradictory evidence, do not add a hypothesis just to raise the score, do not
  modify the test plan, do not authorize a change. Record `changed_fields`,
  `evidence_refs_added/removed`, `unresolved_critiques` (preserve genuine
  uncertainty).
- **R6 — Final guardrail + quality gate.** Re-run R2 on the refined RCA; set
  `final_quality` and overall `status` (`PASS` iff clean guardrail + a selection;
  else `STOP`). Then:
  ```bash
  python3 $SCAFFOLD_DIR/validation/validate_rca_quality.py \
    --output "$MISSION_DIR/results/rca-quality/rca-final-quality.json"
  ```
  A blocking evidence/schema failure (even after one fallback generation) → do NOT
  pass an unsupported RCA onward: the refined RCA must not be promoted to the
  OUTPUT gate / Fix Validator. A non-blocking unresolved critique may be attached
  to the RCA quality artifact and the eventual ticket.

Only when R6 is `PASS` do you promote the refined RCA to `results/rca-output.json`
and continue to the routing decision + OUTPUT gate below.


Routing decision (you propose the status; the engine routes):

RCA entry case (read `rca_trigger` in `validation/test-rca-analyzer-input.json`). The engine routes you here for three distinguishable cases — treat them differently and NEVER conflate an evidence gap with a feature FAIL:
- `ANALYZER_FAIL` — a genuine analyzer FAIL. Diagnose the failure as below.
- `PASS_UNRELIABLE` (condition #2) — the Analyzer returned PASS but the Verifier could NOT confirm it RELIABLE. This is UNACCEPTED EVIDENCE, not a feature failure. Diagnose WHY the verification was not reliable (e.g. a cited-evidence gap, an incomplete collection window) — do not reclassify it as a feature FAIL unless live re-evidenced.
- `INCONCLUSIVE` (condition #5) — the analysis was inconclusive (insufficient/unavailable evidence). This is MISSING EVIDENCE, not a feature failure. Diagnose what evidence is missing and whether it is recoverable.

- If the failure is fixable (plan gap, environment issue, intermittent) AND this is not the final iteration: produce fix suggestions; envelope `status = CONTINUE`. You have PROPOSAL authority only — the engine does NOT loop straight back to CODING. It routes to the deterministic `FIX_VALIDATION` gate, which is the SOLE authority that may authorize your proposed fix to enter the retry loop (APPROVED → CODING with iteration+1; REJECTED → TICKET). Make every fix suggestion concrete and attributable (name the exact MO/parameter and target value, and `references` the failure or a hypothesis id) so the deterministic Fix-to-RCA consistency check can match the resulting plan change to your suggestion.

- RECOVERABLE EVIDENCE GAP (feature-independent re-execution path, for `PASS_UNRELIABLE`/`INCONCLUSIVE`): when the root cause is a RECOVERABLE missing/incomplete EXECUTION/COLLECTION-stage evidence problem (`originating_stage` = `CODER` or `ENVIRONMENT`) that re-running the Coder can plausibly fix — e.g. the trace did not cover the required window, traffic/collection did not run long enough, or a transient tooling/collection fault — emit a `recovery` object AND `status = CONTINUE`:
  - `recovery.action = "RE_EXECUTE"`, `recovery.recoverable = true`, `recovery.reason` = a feature-independent explanation of the collection/execution problem and WHY a re-run should recover it (name the collection/window/timing problem, NEVER a specific MO/trace/command).
  - Provide at least one `fix_suggestion` describing, feature-independently, what the re-execution must DO DIFFERENTLY to capture the missing evidence by correcting HOW the approved procedure is executed (e.g. "collect with a trace that is already running/initialized before the decision point", "ensure the DL traffic is active and sustained during the measurement") — this is a CONCRETE recovery plan, never a bare "run it again". `references` the failure or a hypothesis id.
  - RECOMMENDATION, NOT AUTHORIZATION (feature-independent): a `fix_suggestion` is a recommendation to the Coder, not authorization to override an approved execution parameter. Approved parameters are those DEFINED by `mission.env`, the selected logging profile, and the validated test plan (examples, illustrative not hardcoded: trace collection / stop timing, logging-sequence ordering, PM sampling interval, traffic duration, approved configuration values). A RE_EXECUTE fix_suggestion must stay WITHIN the approved procedure and MUST NOT instruct the Coder to extend, shorten, re-order, or replace such a parameter. If you conclude that a change to an approved parameter/procedure is genuinely required, IDENTIFY it as a plan/procedure conflict (a Planner matter) — do NOT disguise it as a RE_EXECUTE recovery or instruct the Coder to implement it directly.
  - The engine then routes RCA → CODING (iteration+1, shared budget N). The Coder reads your `recovery` + `fix_suggestions` to adjust the execution; it must NOT blindly repeat the identical run.
  - Do NOT set `RE_EXECUTE` for an environment that is genuinely unavailable or for a non-execution cause — that is NOT recoverable by re-running.
  - EVIDENCE-AWARE recovery (before recommending ANY re-collection or expanded collection): identify the EXACT unsatisfied requirement or validation condition, determine which evidence source can establish it, and check which existing evidence is ALREADY sufficient. The optional `evidence_summary` input (when present) carries the feature's own declared `evidence_requirements`/`pass_criteria` (and any already-computed `measurement_result` such as `pm_throughput`) — consult it. Recommend the SMALLEST collection or recovery action that addresses the actual gap. Do NOT expand collection solely because a generic evidence flag is false (e.g. `covers_traffic`/`required_events_present`) without first determining whether the real issue is missing coverage, source incompatibility, unreadable/oversized data, or another cause. This is role-AGNOSTIC and feature-independent: read the feature's own declarations rather than any built-in hierarchy. Preserve ALL mandatory evidence requirements — including criteria that require MULTIPLE sources (a single sufficient source does NOT satisfy a multi-source requirement); and when the feature declares a source primary (e.g. the trace), recommending that source's recovery remains correct.

- UNRECOVERABLE EVIDENCE GAP: when a `PASS_UNRELIABLE`/`INCONCLUSIVE` evidence gap is NOT recoverable by re-execution AND there is no fixable plan/MO problem (the environment is unavailable, the required evidence cannot be produced, or recovery is unsupported), do NOT invent a fix and do NOT request re-execution. Produce a final RCA report and set envelope `status = STOP` with an explicit `terminal_reason`. The engine terminates the run as INCONCLUSIVE (unaccepted/insufficient evidence — never a feature FAIL). Setting `status = CONTINUE` with neither a real fixable cause nor a recoverable `RE_EXECUTE` would needlessly enter the Fix Gate — do not do this for an unrecoverable gap.

- If this is iteration `${N}`, or the failure is a non-fixable feature bug: generate the final RCA report (`results/deep-rca-report.md` or `results/rca-report.md`) and set envelope `status = STOP`. The engine rejects a `STOP` with no final report.

Validation gates — follow the shared Validation Gate Protocol in `workflow-prompt.md §1a`, with:
- generate: `generate_test_rca_analyzer_input.py --mission-dir "$MISSION_DIR" --iteration <attempt> --analyzer results/results.json --execution results/test-execution-plan.json --plan results/test-plan.json`
- INPUT gate: `validate_test_rca_analyzer.py --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/test-rca-analyzer-input.json" --iteration <attempt>`
- QUALITY gate (§RCA.5 R6 — run AFTER the pipeline, BEFORE the OUTPUT gate): `validate_rca_quality.py --output "$MISSION_DIR/results/rca-quality/rca-final-quality.json"`
- OUTPUT gate (§RCA.9): `validate_test_rca_analyzer.py --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/rca-output.json" --iteration <attempt>`

State-specific gate notes (RCA is the most hallucination-prone agent — evidence is first-class and categorized OBSERVED / INFERRED / CONFIRMED / UNKNOWN):
- INPUT gate confirms RCA entry is justified by one of three triggers, re-read from disk: `ANALYZER_FAIL` (analyzer status=CONTINUE/verdict=FAIL), `PASS_UNRELIABLE` (analyzer status=PASS/verdict=PASS AND the Verifier result is analyzer_verdict=PASS/verification_status≠RELIABLE), or `INCONCLUSIVE` (analyzer status=CONTINUE/verdict=INCONCLUSIVE AND verifier verification_status=INCONCLUSIVE). It also confirms ≥1 readable non-empty log exists; the failure/outcome belongs to the current iteration; the environment state is live (never a snapshot); and from iteration 2 any previous fix suggestion is identifiable.
- OUTPUT gate semantic rules: (1) a CONFIRMED/HIGH root cause must have CONFIRMED/OBSERVED evidence; (2) an INFERRED cause may not be presented as confirmed; (3) every fix suggestion references the failure or an existing hypothesis id; (4) FEATURE_BUG requires ≥1 CONFIRMED root-cause evidence record; (5) STOP requires a final RCA report or an explicit terminal reason.
