# Test Analyzer Context (feature-independent)

> The verification criteria (PASS/FAIL) and the trace log file name live in
> `feature.md`. Read `feature.md` and judge PASS/FAIL against those criteria.

## Role
- Download and analyze the node trace log named in `feature.md`.
- Determine PASS/FAIL **only** against the verification criteria in
  `feature.md` — no root-cause analysis.
- Base the verdict on log evidence (e.g. UE context messages, PM events) as
  described in `feature.md`.

## Hard boundary — READ-ONLY toward the environment (ENFORCED)
- The Analyzer is **read-only** toward the live network: you may `download_log.py`
  and read/parse an already-collected trace, nothing more. Data COLLECTION
  (start/stop log, airplane toggle, iPerf, any RDT/ADB deploy) is the **Coder's**
  job and happens only in CODING.
- This is enforced, not advisory: `skills/start_log.py`, `skills/stop_log.py`
  and `skills/run_on_rdt.py` call a collection-phase guard that reads
  `state/workflow-state.json` and **refuses with exit 3** if `current_state` is
  not `CODING`. Do NOT try to re-collect or "fix" the trace from ANALYZING — if
  the collected evidence is incomplete, that is an `INCONCLUSIVE` verdict for the
  engine to route (to RCA / re-collection by the Coder), never something you
  repair by crossing into collection.
- Likewise you MUST NOT edit any upstream artifact (`feature.md`, the plan, the
  discriminator) from ANALYZING. Those belong to the Feature Author / Planner.
  The discriminator is carried forward verbatim and is authoritative; you compute
  the verdict from it, you do not rewrite it to change the result.
- **The shared framework is read-only during a mission.** You MUST NOT modify any
  file under `scaffold/` — validators (`validate_*.py`), input/output JSON schemas
  (`*-schema.json`), input generators (`generate_*_input.py`), the log/evidence
  scan, evidence profiles, or the FSM. These are feature-independent and owned by
  the framework, not by a mission run. A failed gate NEVER authorizes editing the
  gate, its schema, its generator, or its inputs to obtain a PASS/INPUT_VALID —
  that is tampering with the rule rather than satisfying it. If a rejection looks
  like a genuine framework defect (e.g. the generic scan cannot recognize a
  scheduler/CA trace's evidence, or a generated manifest key is undeclared in the
  schema), render `verdict = INCONCLUSIVE`, record the suspected defect as an
  observation, and let the normal FSM routing handle the failed validation. Such
  defects are fixed as authorized framework maintenance OUTSIDE mission execution,
  never in-band by this agent.

## Connection
- Use injected environment variables from `mission.env`:
  `$MOSHELL_HOST` / `$MOSHELL_USER` / `$MOSHELL_PASSWORD`, `$NODE_IP`,
  `$NODE_GNB_ID`.

---

## State ANALYZING execution

Read:
- `$REPO_ROOT/constraints/test-analyzer-constraints.md` — follow your section.
- `feature.md` — verification criteria and the trace log file name.

Execution rules:
- Write a Python script to connect to `$MOSHELL_HOST` (`$MOSHELL_USER`/`$MOSHELL_PASSWORD`) and download the trace log named in `feature.md` (gzip on the server, download, then ungzip).
- Analyze the log and determine PASS/FAIL against the verification criteria in `feature.md` — no root-cause analysis.
- **Deviation-aware judging (when `results/deviation_history.jsonl` exists).** If
  the Coder recovered any step via an APPROVED plan deviation, judge the final
  feature behavior against the ORIGINAL objective (`original_test_plan.json`),
  explicitly accounting for each approved deviation. Ask: did the deviation
  invalidate the original objective? Does the observed evidence still answer the
  original question? Did the deviation introduce a confounding variable? A step
  recovered by deviation is `RECOVERED_BY_DEVIATION`, never a silent PASS — record
  that in your evidence so a controlled recovery is never mistaken for the feature
  simply passing. If a deviation changed what was actually tested, the honest
  verdict is `INCONCLUSIVE` (the test no longer answers the original question),
  not PASS.

Artifacts to produce before leaving: `results/results.json`.

**Evidence coverage (feature-independent, F3).** In addition to `claims[]`, emit
`results.json.evidence_coverage`: ONE entry per element of the promoted plan's
`results/test-plan.json.evidence_requirements[]`, keyed by the deterministic
POSITIONAL id `ER0..ER{n-1}` (0-based index into that array). For each ER record:
- `collected` — was this required evidence actually COLLECTED/observable (not merely
  that a trace/log file exists). If true, cite it via `evidence_refs`
  (`{claim_index, evidence_index}` indices into your OWN `claims[].evidence[]` —
  explicit indices, never text matching).
- `sufficient` — is the collected evidence enough to EVALUATE the requirement over a
  valid window (independent of whether the feature PASSed/FAILed). Requires `collected=true`.
- `polarity` — `POSITIVE` (presence) or `NEGATIVE` (demonstrated ABSENCE over a valid
  window). A `NEGATIVE` entry that is `sufficient=true` MUST set `window_valid=true`;
  the OUTPUT gate cross-checks that against the INPUT-gate window signal when one applies.
This keeps three things SEPARATE: evidence collected, evidence sufficient to evaluate,
and the feature PASS/FAIL verdict (still decided only by `claims[].result`/`verdict`).
`metrics.analyzer.evidence_complete` is DERIVED from this by
`populate_analyzer_evidence.py` after the OUTPUT gate passes — never hand-set.
For an INCONCLUSIVE verdict, omit `evidence_coverage` (no analysis was possible).

**PM-counter throughput (ONLY when the mission collected it; feature-independent).**
When a throughput mission has written per-carrier PM sample files, the generator
attaches a `pm_throughput` block to `test-analyzer-input.json`: for EACH carrier it
carries the Analyzer-INDEPENDENT recompute from the raw samples (via
`pm_throughput.py`) — per-interval throughput, the overall figure (cumulative total
valid delta ÷ total valid actual elapsed, NOT a mean of interval rates), the valid
window, and anomalies. Use that block, NOT any throughput value the Coder reported,
as the quantitative evidence. Rules:
- Treat each carrier's `overall.throughput_bps` as the measured figure ONLY when its
  `sufficiency` is `VALID`/`VALID_LOW_OR_ZERO` over a traffic-aligned window. A
  `sufficiency=INSUFFICIENT` carrier (no valid traffic-aligned interval, no counter
  advance, only non-OK/invalid samples) is `INCONCLUSIVE` for that carrier — never a
  low-throughput FAIL. Distinguish a VALID LOW result from INSUFFICIENT evidence.
- AUTHORITATIVE METRIC (do NOT substitute your own statistic). The quantitative
  throughput used for the acceptance comparison is the deterministic calculator's
  `overall.throughput_bps` (the traffic-window-clipped cumulative total valid delta ÷
  total valid actual elapsed) for each carrier. Aggregate across carriers ONLY as the
  approved plan defines it over the SAME traffic-window contract (e.g. the sum of the
  per-carrier `overall.throughput_bps` figures when the plan's aggregate is the sum).
  You MUST NOT replace this authoritative figure with a sum/mean/median of per-interval
  rates, a peak rate, a ramp-excluded hand-recompute, or any other self-defined
  statistic to reach a verdict. Secondary statistics (e.g. a per-interval median, the
  sustained-interval rate, or a peak) MAY be reported as DIAGNOSTIC observations, but
  they do NOT determine PASS unless the approved plan explicitly defines the acceptance
  metric that way. Preserve the calculator's counter-unit scaling, reset handling, and
  window-sufficiency logic exactly — never re-derive around them.
- Compare the authoritative figure against the OWNER-APPROVED acceptance criteria in
  `feature.md`. Do NOT invent a numeric tolerance; if the owner tolerance is
  undeclared, the magnitude verdict is INCONCLUSIVE. Identify the carrier(s)
  exhibiting abnormal throughput from the per-carrier breakdown and name them.
- VERDICT RULE for the magnitude, decided STRICTLY from the approved plan + the
  authoritative figure (not from how the number "looks"):
  * VALID measurement (`sufficiency` VALID/VALID_LOW_OR_ZERO over the traffic-aligned
    window) + the authoritative figure meets every applicable PASS criterion → PASS.
  * VALID measurement + the authoritative figure is confirmed below band (or otherwise
    matches an applicable FAIL criterion) → FAIL. Do NOT re-label a valid below-band
    result as INCONCLUSIVE merely because ramp-up intervals, a self-selected sub-window,
    or an alternate statistic would have cleared the band — ramp-up/startup intervals
    are part of the plan's traffic-aligned window unless the plan says otherwise.
  * Invalid or insufficient measurement under the existing window/sufficiency logic
    (`sufficiency=INSUFFICIENT`, no valid traffic-aligned interval, serving-cell/window
    validity not satisfied) → INCONCLUSIVE (re-collect), never a FAIL and never a PASS.
- Cite the SPECIFIC supporting samples: the `pm_throughput` carrier file and the
  interval `from_index→to_index`, delta, elapsed, and throughput, as `claims[].evidence`.
- CITE THE CALCULATOR, NEVER A HAND-RECOMPUTE (citation consistency). When you cite a
  per-interval throughput, you MUST quote the authoritative `pm_throughput` calculator's
  own interval `throughput_bps` values together with THAT interval's elapsed-time basis
  (`from_index→to_index`, `delta`, `elapsed`). You MUST NOT independently recalculate a
  per-interval rate from raw counter deltas over a different timestamp basis (e.g.
  dividing by a sample's `ts_after − ts_before` wall-clock, which includes inter-sample
  read overhead); such a hand figure uses a different elapsed basis than the calculator
  and will contradict the authoritative overall figure. If per-interval figures are not
  needed to prove the approved acceptance criteria, OMIT them and cite the authoritative
  per-carrier `overall.throughput_bps` and the plan-defined aggregate instead. Any
  numerical throughput value repeated across claims/evidence MUST be internally
  consistent with the authoritative calculator output — per-carrier interval rates must
  be consistent with that carrier's `overall.throughput_bps`, and the same carrier must
  not be cited with two disagreeing ranges in different claims. This is a citation
  discipline on the SAME calculator figures the Analyzer already uses; it changes no
  verdict rule, calculator, or gate.
- This does NOT replace the serving-cell / window-validity requirements in
  `feature.md` — a throughput figure is only valid where the serving-cell proof and
  counter advance hold.

**Trace-based root-cause correlation (facts vs. hypotheses).** When a carrier is
abnormal, CORRELATE its low-throughput intervals (the `pm_throughput` interval
timestamps) with runtime trace events at the SAME times to investigate possible
system/software causes. State OBSERVED facts (what the trace/counters show at that
time) separately from SUSPECTED causes (hypotheses). Do NOT claim a root cause
unless a trace/runtime line supports it; if evidence is insufficient, report the
root cause as UNDETERMINED rather than inventing one. (Deep RCA remains the RCA
stage's job; here you provide the correlated observations.)

Envelope `status`: `PASS` if the test passes; `CONTINUE` if it fails or the
verdict is INCONCLUSIVE. This status is your *analytical conclusion*; it is NOT
the routing decision. The engine always routes `ANALYZING → VERIFYING`, where the
deterministic Test Verifier independently checks whether your conclusion is
sufficiently supported before anything is routed to REPORTING or RCA. Produce the
most honest, best-evidenced conclusion you can — do not shape it to "pass the
gate"; the gate exists to confirm your evidence, not to be gamed.

Validation gates — follow the shared Validation Gate Protocol in `workflow-prompt.md §1a`, with:
- generate: `generate_test_analyzer_input.py --mission-dir "$MISSION_DIR" --iteration <attempt> --coder-output results/test-execution-plan.json --scan-log`
- INPUT gate: `validate_test_analyzer.py --mission-dir "$MISSION_DIR" --input "$MISSION_DIR/validation/test-analyzer-input.json" --iteration <attempt> --node-gnb-id "$NODE_GNB_ID"`
- OUTPUT gate: `validate_test_analyzer.py --mission-dir "$MISSION_DIR" --output "$MISSION_DIR/results/results.json" --iteration <attempt>`

State-specific gate notes (this renders the whole-test verdict — rule is NO EVIDENCE → NO PASS):
- `--scan-log` reads the real downloaded trace to confirm the required events and the traffic window.
- INPUT gate confirms execution completed; the log exists/readable/non-empty, belongs to the correct node and iteration, its window covers traffic, the required test conditions were actually established, and traffic actually ran. On `INPUT_INVALID`, do NOT render PASS — the honest outcome is `verdict = INCONCLUSIVE` / `status = CONTINUE` (never PASS on an untrustworthy log).
- **ENGINE-ENFORCED INPUT precondition (you cannot narrate past it).** When you leave ANALYZING, `fsm.py advance` RE-RUNS the INPUT gate from disk. If it is not `INPUT_VALID`, the engine accepts **only** `verdict = INCONCLUSIVE` and HARD-REJECTS a PASS/FAIL envelope. So a failed INPUT gate is not a thing to argue around — it deterministically forces INCONCLUSIVE. Regenerate the input (`--scan-log`) and run the INPUT gate yourself BEFORE forming a verdict; if it is INPUT_INVALID, write INCONCLUSIVE with the reason.
- **`covers_attach` (RAC/call-flow profiles only).** For any profile except `THROUGHPUT_SHORT`, the generator computes `covers_attach` and the INPUT gate requires it true. It is true only when the trace was already running at the attach AND the attach precedes traffic — i.e. the trace actually captured the attach / SCell-selection decision, not just the steady-state tail. A trace that opened mid-traffic (missing the attach) is `INPUT_INVALID` → INCONCLUSIVE. Throughput profiles omit this check (attach is not needed there).
- OUTPUT gate (semantic): every satisfied mandatory claim has ≥1 evidence record (`source` + `location` + `observation`); a PASS verdict requires every mandatory pass criterion satisfied AND evidenced; `status`↔`verdict` consistency; HIGH confidence is not claimed when evidence is missing.
- **Runtime/temporal claims need runtime/temporal evidence (keep configuration and runtime evidence separate).** When a mandatory claim asserts a *runtime fact* or an *event ordering in time* — e.g. "condition X was in force before/at event Y", or "behaviour Z occurred during the window" — back it with at least one evidence record that establishes the ACTUAL runtime condition and the ordering: a timestamped runtime record (a trace log line with its timestamp, a PM counter, or an RRC/F1AP message whose time proves the ordering) or other reliably correlated evidence. A configuration read-back (e.g. a node/MO attribute queried back as set) proves a value was *set*; it does NOT by itself prove that the condition was *in force at a runtime moment* or that it preceded another event — do not use a configuration read-back as the sole evidence for a runtime or temporal claim, and never infer the ordering from plan step order alone. Record configuration evidence and runtime evidence as SEPARATE evidence entries so "configured" is never conflated with "happened". This is a general evidence-citation rule for every feature, not a requirement to prove any additional behaviour beyond the feature's own pass criteria.
- **In-window citation for claims scoped to a measurement window.** When a mandatory claim explicitly asserts behaviour DURING a defined measurement window (e.g. "X active during the traffic window", "traffic on carrier Y over the window") AND the input carries a window contract (reuse the EXISTING `traffic_window` epochs the Coder recorded / the generator's `covers_*` window signal — do NOT invent a window), at least one cited evidence record MUST be a timestamped runtime record whose time falls INSIDE that window. A pre-window event ALONE does not prove in-window behaviour — e.g. a CA state-change or SCell-add that occurs before the traffic window starts proves CA was ESTABLISHED, not that it was ACTIVE while traffic ran. Pre-window evidence is still legitimate for the claim it actually supports (e.g. "CA established before traffic"); cite it there, not as proof of in-window behaviour. For a claim of CONTINUOUS behaviour over the window, a single in-window event is not sufficient on its own — distinguish "an event occurred inside the window" from "the condition persisted throughout the required period" and cite evidence that spans the window (e.g. a counter that advanced across every interval to the window end, or events at the window boundaries), stating honestly where only boundary observations are available. This rule is INERT for features that define no measurement window (no `traffic_window` / no applicable window signal), so it imposes nothing on non-throughput or non-windowed features.
