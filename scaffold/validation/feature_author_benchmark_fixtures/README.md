# Feature Author Benchmark — on-disk fixture cases

`run_feature_author_benchmark.py` runs an **embedded synthetic suite** (one case
per gate rule, defined in code) PLUS any **on-disk fixture cases** found here.
Fixtures are how you grow the benchmark toward the proposal's ~50 engineer-
reviewed cases with REAL decks and a HELD-OUT subset — without touching code.

## Why fixtures (vs the embedded suite)

- The embedded suite proves every gate rule still fires (rule-coverage self-test)
  but uses one tiny synthetic `.md` and corruptions the author already knew the
  gate catches. It cannot tell "reliable" from "agrees with itself".
- Fixtures carry REAL `.pptx` decks and engineer-reviewed manifests, so the
  false-approval rate they produce is a trustworthy quality measurement.
- Mark a fixture `"held_out": true` to reserve it from any prompt/schema tuning.
  The benchmark reports the held-out false-approval rate separately — if the gate
  improves on tuning cases but not held-out cases, you are overfitting.

## Layout

One sub-directory per case. The directory is a COMPLETE mission that the harness
copies verbatim into a throwaway `missions/_fa_bench_*` dir and runs the real
gate against. Required contents:

```
<case_name>/
  case.json                          # metadata (below)
  mission.env                        # must set FEATURE_DOC=<the deck filename>
  <deck>                             # .pptx / .ppt / .md / .txt (name per mission.env)
  feature.md                         # the generated SSoT under test
  validation/
    feature-extraction.json          # the manifest (schema: feature-author-output-schema.json)
```

Because the gate's planner round-trip resolves `../../constraints`,
`../../scaffold`, `../../networkNodes` relative to the mission dir, the harness
always materializes each case directly under `missions/` (one level deep). You do
NOT place fixtures under `missions/` yourself — keep them here; the harness copies
them to the right depth at run time.

## `case.json`

```json
{
  "name": "real_deck_fabricated_mo_value",
  "kind": "negative",                      // "positive" | "negative"
  "severity": "critical",                  // informational: critical|high|medium|low|n/a
  "expected_verdict": "REJECT",            // PASS | REJECT | NEEDS_REVIEW
  "expected_tags": ["[grounding]"],        // [tag] substrings the gate output MUST contain
  "held_out": true,                        // reserve from tuning (overfitting signal)
  "notes": "Manifest cites an MO value not present in the deck."
}
```

- `kind=positive`  -> `expected_verdict` should be `PASS`, `expected_tags` empty.
- `kind=negative`  -> `expected_verdict` is `REJECT` (CRITICAL/HIGH defect) or
  `NEEDS_REVIEW` (MEDIUM/LOW gap); `expected_tags` names the rule(s) that should
  fire (e.g. `[grounding]`, `[verdict]`, `[provenance]`, `[integrity]`,
  `[structural]`, `[schema]`).

## Recommended cases to add (per the proposal)

Normal: complete well-documented features; many-MO/dependency features.
Hard:   one deck with several test goals; conflicting/outdated slides; missing
        traffic/logging details; ambiguous expected behaviour; unsupported
        scenarios; a planted technical error (wrong MO value/threshold); a case
        where observed behaviour differs from the expected result.

Keep a portion `"held_out": true` and never tune prompts/schema against them.

## Authoring a case

1. Copy a real mission dir's `mission.env`, deck, and `feature.md` into a new
   `<case_name>/` folder here.
2. Author `validation/feature-extraction.json` (provenance + grounded quotes +
   `feature_md_sha256` of the feature.md you ship). For a NEGATIVE case,
   introduce exactly the defect you want to test and record the expected tag.
3. Write `case.json`.
4. `./workflow/run.sh benchmark` — the new case is picked up automatically.
