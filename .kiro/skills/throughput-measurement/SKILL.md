---
name: throughput-measurement
description: PM-counter data-plane throughput measurement — counter discovery and semantics, periodic PM counter sampling, pget snapshot collection and counter-delta calculation, per-carrier PM sample file evidence, throughput units and calculation formula, traffic-window alignment of samples, per-role versus aggregate counter selection principles, runtime cell/MO identity and evidence correlation, serving-cell verification and handover evidence, measurement-window validity and invalid-sample handling, UE/iPerf complementary evidence, and counter limitations and applicability. Use when a test measures DL or UL throughput from node PM byte/PDU-volume counters and derives a rate over a traffic window. Do NOT use for features that do not measure throughput from PM counters.
---

# Throughput Measurement (PM-counter, feature-independent)

> Reusable, cross-feature measurement knowledge. It describes counter SEMANTICS
> and SELECTION PRINCIPLES only. It names NO feature, MO, counter, cell, node,
> frequency, role, topology, lab, or sampling interval. A mission's actual
> counter/role/topology/interval selection lives in that mission's `TestGoal.md`
> / `feature.md` / `mission.env` / runtime artifacts — never here. The
> machine-readable source of truth for the IDs, versions, integrity digest, and
> required rendering topics is `scaffold/validation/throughput-knowledge.json`;
> this file is the human-readable body the Feature Author renders into feature.md's
> `## Measurement Knowledge` section (provenance `KNOWLEDGE`).

## PM counter discovery and counter semantics

Discover the applicable PM counters live on the node / MO under test, and read
each counter's own MOM definition — WHAT it counts, its UNIT, and its AGGREGATION
LEVEL (per-UE, per-role, per-cell, or per-function) — before using it. Never infer
a counter's meaning from its name alone. The counter set and the correct counter
for a given measurement are mission-specific; this knowledge only tells you to
establish them from the live MOM, not to assume them.

## Periodic PM counter sampling

Collect the selected counter PERIODICALLY at a configurable interval throughout
the traffic window — NOT only at the start and end — so per-interval throughput
and fluctuations are observable. The sampling interval is a configurable
per-mission value (e.g. from `mission.env`) and is NOT fixed here. For every
sample, record a timestamp immediately BEFORE and immediately AFTER the `pget`
read (to preserve collection timing and latency) on an UNAMBIGUOUS time basis:
epoch seconds plus ISO-8601 UTC. A single pre/post pair per sample lets the
Analyzer bound each read's collection latency and choose a consistent timestamp
for the interval math.

## pget snapshot collection and counter-delta calculation

Each periodic sample is a read-only `pget` of the selected counter with its own
recorded timestamp. Throughput over any interval is the delta between two
CONSECUTIVE valid samples. Record, for every sample: the exact `pget` command,
the MO identity, the counter value, and the before/after collection timestamps.
Two-point collection (start + end only) is the degenerate SINGLE-INTERVAL case of
this same method and remains valid where only two samples exist.

## Per-carrier PM sample file evidence

Save the raw samples for EACH carrier to a SEPARATE file (one carrier per file).
Samples from different carriers MUST never be mixed. Each sample records:

- counter name,
- counter value,
- unit,
- node,
- MO / cell identity,
- carrier identity,
- sample status (OK / error),
- the before/after collection timestamps, and
- the raw `pget` output.

These files are runtime evidence from which the Analyzer re-derives throughput
INDEPENDENTLY — it never trusts a throughput value reported by the collector/Coder.

## Throughput units and calculation formula

Per interval, between two consecutive VALID samples:

```
throughput = unit_scale * (counter[i+1] - counter[i]) / actual_elapsed_seconds[i..i+1]
```

Use the ACTUAL elapsed time between the recorded sample timestamps — NEVER the
nominal configured interval. Apply `unit_scale` per the counter's own MOM unit
(a byte-volume counter uses `unit_scale = 8` to yield bits per second).

Compute the OVERALL per-carrier figure as the cumulative total valid counter
delta divided by the corresponding total actual elapsed time over the valid
window:

```
overall = unit_scale * sum(valid counter deltas) / sum(valid actual elapsed times)
```

Do NOT use an unweighted average of the per-interval rates — that is wrong when
sample durations differ. Retain the per-interval throughput values to reveal
fluctuations.

## Traffic-window alignment of samples

Correlate the samples to the ACTUAL traffic start and end timestamps and compute
the overall throughput over the valid TRAFFIC-ACTIVE window ONLY. Do NOT average
across the whole collection session: if collection runs longer than the traffic,
including idle pre/post samples DILUTES the rate (a long collection window makes a
high instantaneous rate look low). Do NOT assume every sample in a long collection
belongs to the active traffic interval. If the samples cannot establish a valid
traffic-aligned measurement interval, report INCONCLUSIVE — never invent or
extrapolate a throughput.

## Counter selection principle (per-role versus aggregate)

Prefer, as the PRIMARY figure, the counter whose MOM definition attributes volume
to the exact role / scope being measured (for example a per-UE or per-role
counter for a single-role window). A BROADER counter that aggregates multiple
roles or scopes across a function can include more traffic than the measured
scope, so it is NOT an interchangeable primary: use it only as a SECONDARY
cross-check, and only when its attribution to the measured scope is demonstrated
in the same evidence. Which specific counter is primary and which is secondary is
a per-mission selection recorded in that mission's goal — this principle does not
prescribe one counter for all throughput tests.

## Runtime cell/MO identity and evidence correlation

The measured cell / MO identities are RUNTIME DATA chosen at execution time and
may differ by lab / setup. Record, in a runtime selection artifact, the selected
node, MO, cell identity (where available), band, ARFCN / frequency, and PCI
(where relevant), plus how the cell was chosen and read live. Correlate every
counter read and every serving-cell observation back to that recorded identity so
the evidence is unambiguous, and associate each carrier's sample file with its
runtime-selected carrier and measurement window.

## Serving-cell verification and handover evidence

Prove, from UE / network runtime evidence, which cell is serving the measured
traffic at BOTH boundaries of the window, and that no serving-cell change /
handover occurred during it. Identify the serving cell UNAMBIGUOUSLY: use the
cell identity (e.g. NR CGI) where available; otherwise correlate PCI + ARFCN /
frequency to the recorded PCI+ARFCN->MO mapping in the selection artifact (a PCI
or frequency value alone is not sufficient unless that mapping is in evidence).
If continuous UE / network event evidence is available over the window, use it to
prove no handover occurred; if only the two boundary observations are available,
retain them and STATE THAT LIMITATION HONESTLY — do not claim continuous proof
from two endpoint reads alone.

## Measurement-window validity and invalid-sample handling

A window is a valid throughput result ONLY if traffic flowed AND the counter
advanced over a traffic-aligned interval. Explicitly DETECT and EXCLUDE invalid
data — never silently bridge an invalid gap as if it were valid throughput:

- missing samples,
- invalid or non-monotonic timestamps,
- non-positive elapsed time,
- counter resets or unexpected decreases,
- any other invalid delta.

Clearly distinguish a VALID LOW throughput result from INSUFFICIENT / INVALID
measurement evidence. A non-advancing counter, no traffic, an unproven / changed
serving cell, or the absence of any valid traffic-aligned interval is
INCONCLUSIVE (re-collect) — it is NOT a measured throughput and must not be
reported as one.

## UE/iPerf complementary evidence

UE-side throughput over the same window (for example an iPerf3 DL/UL summary) is
COMPLEMENTARY evidence recorded ALONGSIDE the node-counter-derived figure — never
in place of it. The authoritative per-scope figure is the counter-delta result.

## Counter limitations and measurement applicability

State the measurement's limitations and applicability explicitly: the selected
counter's aggregation scope (and whether it matches the scope under test),
whether serving-cell evidence is continuous or boundary-only, the accuracy of the
epoch/clock used for the interval, and the rule that a counter is usable as a
PRIMARY figure only where its MOM-defined attribution matches the measured scope.
A counter whose attribution is broader than the scope may only cross-check, not
define, the result.
