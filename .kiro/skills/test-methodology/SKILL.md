---
name: test-methodology
description: Core test methodology rules — snapshot handling, pre-test validation, scope constraints, and execution discipline. Use when designing, reviewing, or executing test plans.
---

# Test Methodology

## Snapshot Rule (MANDATORY — ALL MISSIONS)

Snapshots (DL105.txt, BS1022.txt, etc.) are ONLY for learning:
- MO path structure (e.g., GNBDUFunction=16871053001_5GDU_PLDL05)
- Attribute names (e.g., configuredMaxTxPower, sCellCandidate)
- MO naming conventions (e.g., NRCellDU=1919055_0001_0001_02)

**NEVER** use snapshots to determine:
- Whether an MO exists or doesn't exist
- Current attribute values (power, state, sCellCandidate, etc.)
- Whether a step is "already done" or "not needed"

Every MO the test depends on MUST have a live check step. No exceptions.
Assume NOTHING about the live node state.

## Mandatory Pre-Test Validation (Step 0)

Before ANY scenario involving mobility (handover, PSCell change, SCell addition, traffic blocking):

1. **Verify** the FULL prerequisite chain EXISTS and is CORRECT on the live node
2. **Create** missing MOs if absent
3. **Check** every cell involved (source, target, neighbor) — explicitly check UNLOCKED/ENABLED/ACTIVE
4. **Rollback** must undo any MOs created in Step 0

10-day-old snapshots are reference for MO structure only — not source of truth.

## Scope Constraints

- Minimum necessary scenarios to directly verify the goal — fewer is better
- Test cases should be as simple and minimal as possible
- Beyond setup/configuration: attach UE in RDT and run traffic
- Do NOT include online analysis or result verification — only collect logs/data
- Start log collection before UE traffic (start traffic after 2 minutes)
- Stop log collection after traffic stops
- Avoid handover scenarios unless specifically required by the verification goal
- Include only the scenarios necessary to validate the goal specified by the user

## One Action Per Script (ALL Script Types — MANDATORY)

Never combine multiple test steps into a single script. Each action must be its own separate invocation:

- Execute one action → read the output → evaluate → then decide and write the next action
- Do NOT create "orchestrator" scripts that chain SSH calls, RDT deployments, log start/stop, and waits together
- Each must be a standalone step with visible output between them
- This applies to Python, PowerShell, bash, AND .mos scripts

## Automation Rule

- Do NOT create manual/human interaction steps
- All steps must be fully automated — including UE attach and traffic generation
- If you don't know how to automate a step, ask the user before proceeding

## Test Plan Output Format

```markdown
# Test Plan: [Mission Name]

## Verification Goal
[One sentence]

## Prerequisites
- Node access, software version, credentials needed

## Test Scenarios

### Scenario N: [Name]
- **Priority:** P1/P2/P3
- **Type:** positive/negative/boundary/stress
- **Steps:**
    1. ...
- **Expected Result:** ...
- **Rollback:** ...
```

## Scenario Design Principles

- Make it a **runbook**, not a plan
- Break scenarios into individually executable actions with sufficient detail
- Prioritize by risk/impact (P1 first)
- Always include rollback for destructive tests
- Keep scenarios independent and idempotent when possible
- Reference specific config parameters, CLI commands, and expected outputs
- Think like a tester who wants to break things
- Do not parenthetically explain standard 3GPP terms — use as-is

## Coder Scope Boundary

The Coder's job ends at trace collection stop. Do NOT:
- Download log files from the moshell server
- Analyze or parse log content
- Write results.json (that's the Analyzer's output)

The Coder keeps ALL detection/evidence the plan and skills call for (screencaps,
process liveness, device clock, any live UE/node state reads, MO before/after) —
detection is NOT reduced — but does NOT draw a FEATURE verdict from it. This holds
for every feature. Record execution facts and raw observations only (action ran +
exit status, the step's own success criterion, quoted observed values like
"<metric> = <value observed>"); never conclude "<feature> working/not working",
"the expected behaviour did/did not happen", or "PASS/FAIL". The verdict is the
Analyzer's, from the trace. (Concrete MO/metric names are illustrative only.)

## Analyzer Output

The Analyzer outputs to `testAnalysis/test-analysis-report.md` (not `rca/rca-report.md`).

## Follow the FSM Strictly — No Early/Convenience Steps (MANDATORY)

> Lesson EP-2026-PROCESS-FSM-SCOPE-BOUNDARY.

- The workflow is control-plane driven: each agent is a typed function over ONE
  FSM state. Do ONLY the current state's scope, emit the typed envelope, then let
  `fsm.py advance` decide the next state. Confirm the state with `fsm.py current`
  before acting.
- NEVER run a downstream state's work early for simplicity, efficiency, or
  convenience — even if the data/command is readily available. Crossing the
  boundary breaks the typed-boundary contract and can corrupt artifact ordering.
- Concrete boundary (the one that bit us): the Coder (CODING) STOPS at
  trace-collection stop and MUST NOT download or analyze the log. Downloading and
  analyzing the trace is the Analyzer's (ANALYZING) job — do it only after the
  engine routes to ANALYZING. If you catch yourself doing another agent's step,
  stop, undo the leaked artifact, and resume at the correct state.
