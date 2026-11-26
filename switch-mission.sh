#!/bin/bash
# switch-mission.sh — Set the active mission for the test automation team
#
# Usage:
#   ./switch-mission.sh                    # List available missions
#   ./switch-mission.sh "Mission Name"     # Set active mission

WORKSPACE="$(cd "$(dirname "$0")" && pwd)"
MISSIONS_DIR="$WORKSPACE/missions"

if [ -z "$1" ]; then
    echo "Available missions:"
    echo ""
    for dir in "$MISSIONS_DIR"/*/; do
        if [ -d "$dir" ] && [ "$(basename "$dir")" != "active" ]; then
            MISSION="$(basename "$dir")"
            if [ -L "$MISSIONS_DIR/active" ] && [ "$(readlink -f "$MISSIONS_DIR/active")" = "$(readlink -f "$dir")" ]; then
                echo "  ● $MISSION  (ACTIVE)"
            else
                echo "  ○ $MISSION"
            fi
        fi
    done
    echo ""
    echo "Usage: $0 \"Mission Name\""
    exit 0
fi

TARGET="$MISSIONS_DIR/$1"

if [ ! -d "$TARGET" ]; then
    echo "Error: Mission not found: $1"
    echo "Available missions:"
    for dir in "$MISSIONS_DIR"/*/; do
        [ -d "$dir" ] && echo "  - $(basename "$dir")"
    done
    exit 1
fi

# Create symlink
ln -sfn "$TARGET" "$MISSIONS_DIR/active"
echo "✓ Active mission set to: $1"

# Show what agents will see
if [ -f "$TARGET/mission.env" ]; then
    echo ""
    echo "Environment:"
    grep -E "^(NODE_IP|NODE_TYPE|RDT_HOST|DEVICE_ID)" "$TARGET/mission.env" | sed 's/^/  /'
fi
