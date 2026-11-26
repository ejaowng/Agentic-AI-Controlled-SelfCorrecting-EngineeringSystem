#!/bin/bash
# Hook: inject-mission-context.sh
# Trigger: agentSpawn
# Purpose: Reads the active mission's environment config and constraints,
#          injecting them into the agent's context automatically.
#
# The active mission is determined by:
#   1. The "missions/active" symlink (preferred)
#   2. Or a .active-mission file containing the mission directory name

WORKSPACE="$(pwd)"
MISSIONS_DIR="$WORKSPACE/missions"

# Determine active mission
if [ -L "$MISSIONS_DIR/active" ]; then
    MISSION_DIR="$(readlink -f "$MISSIONS_DIR/active")"
elif [ -f "$WORKSPACE/.active-mission" ]; then
    MISSION_NAME="$(cat "$WORKSPACE/.active-mission" | tr -d '\n')"
    MISSION_DIR="$MISSIONS_DIR/$MISSION_NAME"
else
    echo "## ⚠️ No Active Mission"
    echo ""
    echo "Set one with:"
    echo '```bash'
    echo 'ln -sfn "missions/<name>" missions/active'
    echo '# or'
    echo 'echo "<name>" > .active-mission'
    echo '```'
    exit 0
fi

if [ ! -d "$MISSION_DIR" ]; then
    echo "## ⚠️ Mission directory not found: $MISSION_DIR"
    exit 0
fi

MISSION_NAME="$(basename "$MISSION_DIR")"

echo "## Active Mission: $MISSION_NAME"
echo ""

# Inject environment variables
if [ -f "$MISSION_DIR/mission.env" ]; then
    echo "### Environment Configuration"
    echo '```bash'
    cat "$MISSION_DIR/mission.env"
    echo '```'
    echo ""
    echo "Use these variables when constructing commands (e.g., \$NODE_IP, \$RDT_HOST, \$DEVICE_ID)."
    echo ""
fi

# Inject mission-specific constraints (if any)
if [ -f "$MISSION_DIR/constraints.md" ]; then
    echo "### Mission-Specific Constraints"
    echo ""
    cat "$MISSION_DIR/constraints.md"
    echo ""
fi

# List available mission artifacts
echo "### Mission Directory Contents"
echo '```'
ls -1 "$MISSION_DIR" 2>/dev/null | grep -v "^results$\|^scripts$\|^review$\|^reports$\|^tickets$\|^testAnalysis$\|^deep-rca$"
echo '```'
