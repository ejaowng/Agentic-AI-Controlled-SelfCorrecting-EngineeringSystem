#!/bin/bash
# Hook: inject-memory.sh
# Trigger: agentSpawn
# Purpose: Injects team memory (lessons learned) into agent context.
#          This replaces the manual "Read MEMORY.md first" instruction.

WORKSPACE="$(pwd)"
MEMORY_FILE="$WORKSPACE/MEMORY.md"

if [ -f "$MEMORY_FILE" ]; then
    echo "### Team Memory (Lessons Learned)"
    echo ""
    cat "$MEMORY_FILE"
else
    echo "### Team Memory"
    echo ""
    echo "No MEMORY.md found. Create one to persist lessons learned across sessions."
fi
