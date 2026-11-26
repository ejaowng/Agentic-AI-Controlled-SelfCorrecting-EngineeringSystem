# Test Automation Agent Team (v2 — Generic Architecture)

A reusable, mission-independent test automation team powered by Kiro CLI agents.

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│  Layer 1: Agent JSON Configs (.kiro/agents/*.json)           │
│  → Tools, hooks, skills, model, prompt file reference        │
├─────────────────────────────────────────────────────────────┤
│  Layer 2: Skills (.kiro/skills/**/SKILL.md)                  │
│  → On-demand methodology & tooling docs (YAML frontmatter)  │
├─────────────────────────────────────────────────────────────┤
│  Layer 3: Hooks (.kiro/hooks/*.sh)                           │
│  → Auto-inject mission context + memory on agent spawn       │
├─────────────────────────────────────────────────────────────┤
│  Layer 4: Missions (missions/<name>/)                        │
│  → mission.env + constraints.md + feature docs + outputs     │
└─────────────────────────────────────────────────────────────┘
```

**Design Principle:** Agents know *how* to test (methodology). Missions provide *what* to test and *where* to test. Hooks wire them together automatically.

## Team Members

| Agent | Shortcut | Model | Role |
|-------|----------|-------|------|
| test-planner | Ctrl+1 | Sonnet | Test Strategist — brainstorms and plans |
| test-coder | Ctrl+2 | Sonnet | Automation Engineer — writes & executes scripts |
| test-reviewer | Ctrl+3 | **Opus** | Quality Gate — adversarial review |
| test-executor | Ctrl+4 | Sonnet | Execution Guide — human-in-the-loop |
| test-analyzer | Ctrl+5 | Sonnet | RCA Specialist — classifies failures |
| test-rca-analyzer | Ctrl+6 | Sonnet | Deep RCA — investigates FEATURE_DEFECTs |
| test-report-generator | Ctrl+7 | Sonnet | Report Writer — generates PPTX reports |
| test-ticket-generator | Ctrl+8 | Sonnet | Defect Filer — creates tickets |

## Quick Start

### 1. Set the active mission

```bash
cd ~/workspace/test-automation-team

# Option A: Symlink (recommended)
ln -sfn "missions/Inter-Platform Carrier Aggregation" missions/active

# Option B: File-based
echo "Inter-Platform Carrier Aggregation" > .active-mission
```

### 2. Start an agent

```bash
kiro chat --agent test-planner
```

The agent automatically receives:
- Mission environment (node IPs, credentials, device IDs) from `mission.env`
- Mission-specific constraints from `constraints.md`
- Team memory (lessons learned) from `MEMORY.md`
- Skills loaded on-demand as needed

### 3. Follow the workflow

```
Planner → Coder → Reviewer → Executor → Analyzer → Report/Ticket
```

## Creating a New Mission

```bash
# 1. Create directory
mkdir -p "missions/My New Feature"

# 2. Create mission.env (copy from an existing one and edit)
cp "missions/Inter-Platform Carrier Aggregation/mission.env" "missions/My New Feature/mission.env"
# Edit with your node IPs, credentials, etc.

# 3. (Optional) Add mission-specific constraints
cat > "missions/My New Feature/constraints.md" << 'EOF'
# Mission-Specific Constraints

## Feature Focus
- What specifically to verify about this feature
EOF

# 4. Add your feature documentation
cp ~/docs/feature.pptx "missions/My New Feature/"

# 5. Set as active
ln -sfn "missions/My New Feature" missions/active

# Done! All agents now work with this mission.
```

## Directory Structure

```
~/workspace/test-automation-team/
├── .kiro/
│   ├── agents/                     ← Agent JSON configs (tools, hooks, model)
│   │   ├── test-planner.json
│   │   ├── test-coder.json
│   │   ├── test-reviewer.json
│   │   ├── test-executor.json
│   │   ├── test-analyzer.json
│   │   ├── test-rca-analyzer.json
│   │   ├── test-report-generator.json
│   │   └── test-ticket-generator.json
│   ├── skills/                     ← Reusable methodology (on-demand loaded)
│   │   ├── moshell/SKILL.md        ← Moshell rules, mos_utils functions
│   │   ├── rdt/SKILL.md            ← RDT two-script pattern, Termux, ADB
│   │   ├── log-collection/SKILL.md ← start_log/stop_log usage
│   │   ├── test-methodology/SKILL.md ← Snapshot rule, Step 0, scope
│   │   ├── report-pptx/SKILL.md    ← PPTX template inspection rules
│   │   └── elex-lookup/SKILL.md    ← CPI documentation lookup
│   └── hooks/                      ← Auto-run on agent spawn
│       ├── inject-mission-context.sh
│       └── inject-memory.sh
├── prompts/                        ← Agent system prompts (generic, no env)
│   ├── test-planner.md
│   ├── test-coder.md
│   └── ...
├── missions/                       ← Mission data (env-specific)
│   ├── active -> ...               ← Symlink to current mission
│   ├── Inter-Platform Carrier Aggregation/
│   │   ├── mission.env             ← Node IPs, credentials, devices
│   │   ├── constraints.md          ← Feature-specific overrides only
│   │   ├── feature-doc.pptx
│   │   ├── template.pptx
│   │   ├── *.txt                   ← Snapshots (DL105, BS1022, etc.)
│   │   └── [outputs: test-plan.md, scripts/, results/, reports/, tickets/]
│   └── NR Preemptive Mobility Management - 3/
│       └── ...
├── skills/                         ← Python/shell skill scripts (executable)
│   ├── run_on_rdt.py
│   ├── start_log.py
│   ├── stop_log.py
│   ├── CRGNB_Log.txt
│   └── MSRBS_Log.txt
├── MEMORY.md                       ← Team lessons learned (auto-injected)
└── README.md                       ← This file
```

## How It Works

### Agent Spawn Flow

```
kiro chat --agent test-coder
    │
    ├── 1. Load .kiro/agents/test-coder.json
    │       → prompt from prompts/test-coder.md
    │       → tools: fs_read, fs_write, execute_bash, grep, glob, code
    │       → skills: metadata loaded (names + descriptions)
    │
    ├── 2. Run agentSpawn hooks:
    │       ├── inject-mission-context.sh
    │       │   → reads missions/active/mission.env
    │       │   → reads missions/active/constraints.md
    │       │   → injects into agent context
    │       └── inject-memory.sh
    │           → reads MEMORY.md
    │           → injects into agent context
    │
    └── 3. Agent is ready with:
            - Generic methodology (prompt + skills on-demand)
            - Mission-specific environment (from hook)
            - Team memory (from hook)
```

### Skills: On-Demand Loading

Skills are NOT loaded in full at startup. The agent sees only:
- **Name**: `moshell-automation`
- **Description**: "Rules and utilities for executing moshell commands..."

When the agent encounters a task that needs moshell rules, it loads the full SKILL.md content. This keeps context lean.

## Workflow

```
You + Planner (Ctrl+1)
    │  Feature doc + verification goal
    │  Output: test-plan.md
    ▼
Coder (Ctrl+2)
    │  Reads test-plan.md
    │  Executes step-by-step on live node
    │  Output: scripts/, results/
    ▼
Reviewer (Ctrl+3, Opus) ◄── different model = more rigorous
    │  Pre-execution review OR live failure analysis
    │  Output: review/review-findings.md or review/step_suggestion.json
    │
    ├─ REJECTED → Coder fixes → Reviewer re-reviews
    ▼
APPROVED
    │
    ├─ ALL PASSED → Report Generator (Ctrl+7) → reports/report.pptx
    │
    └─ FAILURES → Analyzer (Ctrl+5)
                    │  Output: testAnalysis/test-analysis-report.md
                    │  Routes: SCRIPT_BUG → Coder
                    │          PLAN_GAP → Planner
                    │          FEATURE_DEFECT → RCA Analyzer (Ctrl+6)
                    ▼
                  RCA Analyzer → deep-rca/deep-rca-report.md
                    ▼
                  Ticket Generator (Ctrl+8) → tickets/ticket-001.md
```

## Collaborative Coder + Reviewer Mode

Run in two terminals for real-time failure analysis:

**Terminal 1 — Coder:**
```bash
kiro chat --agent test-coder
> Execute the test plan step-by-step. On failure, write results/step_failure.json and wait for review/step_suggestion.json.
```

**Terminal 2 — Reviewer:**
```bash
kiro chat --agent test-reviewer
> Monitor results/step_failure.json. When a failure appears, analyze and write review/step_suggestion.json.
```

## Migration from v1

The old structure (agents/*.md + missions/*/test-*-constraints.md) is preserved for reference. The new structure adds:

| Old | New | Change |
|-----|-----|--------|
| `agents/test-planner.md` | `prompts/test-planner.md` | Cleaned up (no hardcoded env) |
| — | `.kiro/agents/test-planner.json` | NEW: Kiro agent config |
| `missions/*/test-planner-constraints.md` (copied everywhere) | `.kiro/skills/test-methodology/SKILL.md` | Generic rules extracted to skills |
| `missions/*/test-coder-constraints.md` (hardcoded IPs) | `missions/*/mission.env` | Env separated from methodology |
| — | `.kiro/hooks/inject-mission-context.sh` | NEW: Auto-injects env on spawn |
| "Read MEMORY.md first" in every prompt | `.kiro/hooks/inject-memory.sh` | NEW: Auto-injects on spawn |
| `skills/run_on_rdt.md` (loose file) | `.kiro/skills/rdt/SKILL.md` | Proper skill with frontmatter |

### What You Can Delete (After Verifying)

Once you've confirmed the new system works:
```bash
# Old per-agent constraint files (now in skills + mission.env)
rm missions/*/test-planner-constraints.md
rm missions/*/test-coder-constraints.md
rm missions/*/test-analyzer-constraints.md
rm missions/*/test-rca-analyzer-constraints.md
rm missions/*/test-report-generator-constraints.md

# Old agent md files (replaced by prompts/ + .kiro/agents/*.json)
# Keep for reference or remove:
# rm agents/*.md
```

## Tips

- **Switch missions:** `ln -sfn "missions/New Feature" missions/active`
- **Update memory:** Tell any agent "remember this: [lesson]" and it will update MEMORY.md
- **Add a skill:** Create `.kiro/skills/my-skill/SKILL.md` with YAML frontmatter
- **New lab/node:** Only change `mission.env` — no agent files touched
- **Keyboard shortcuts:** Ctrl+1–8 to switch between agents instantly during a session
