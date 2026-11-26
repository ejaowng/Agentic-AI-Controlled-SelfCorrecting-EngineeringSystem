#!/bin/bash
###############################################################################
# mos_utils.sh - Moshell utility functions for robust script automation
#
# Usage: source ./mos_utils.sh
#
# This library handles all known moshell output parsing quirks:
#   - \r characters in output
#   - get/st command output format differences
#   - MO existence verification without false positives
#   - MO creation with correct cr syntax
#   - State checking with parenthesized value matching
#
# IMPORTANT — choosing the right getter function:
#   mos_get_value  → for ENUM attributes with parenthesized output
#                    e.g. "administrativeState  1 (UNLOCKED)" → returns "UNLOCKED"
#   mos_get_bool   → for PLAIN attributes (integers, booleans, strings)
#                    e.g. "cellLocalId  27" → returns "27"
#                    e.g. "isHoAllowed  true" → returns "true"
#   mos_get_ref    → for MO references where you need pattern extraction
#
# KNOWN PITFALL: cellLocalId, cellRange, qHyst, nCI, nRTAC, etc. are plain
#   integers — NEVER use mos_get_value on them (it returns empty).
###############################################################################

# Run a moshell command and return clean output (no \r)
mos_run() {
    local node_ip="$1"
    local mos_file="$2"
    moshell "$node_ip" "$mos_file" 2>/dev/null | tr -d '\r'
}

# Get a single attribute value from a specific MO.
# Returns the text inside parentheses, e.g., "UNLOCKED" from "1 (UNLOCKED)"
# Usage: mos_get_value <node_ip> <mo_path> <attribute>
mos_get_value() {
    local node_ip="$1"
    local mo_path="$2"
    local attr="$3"
    local mos_file="/tmp/mos_get_value_$$.mos"

    cat > "$mos_file" << EOF
lt all
!sleep 10
get ${mo_path} ${attr}
EOF

    local output
    output=$(mos_run "$node_ip" "$mos_file")

    # Extract value in parentheses from the attribute line: "attrName   VALUE_NUM (VALUE_TEXT)"
    echo "$output" | grep "$attr" | grep -o '([^)]*)' | tr -d '()' | tail -1
}

# Check MO admin state. Returns "UNLOCKED" or "LOCKED" or "" if unknown.
# Usage: mos_get_admin_state <node_ip> <mo_path>
mos_get_admin_state() {
    mos_get_value "$1" "$2" "administrativeState"
}

# Check MO operational state. Returns "ENABLED" or "DISABLED" or "" if unknown.
# Usage: mos_get_oper_state <node_ip> <mo_path>
mos_get_oper_state() {
    mos_get_value "$1" "$2" "operationalState"
}

# Check if MO exists by getting a specific attribute and verifying non-empty result.
# Usage: mos_mo_exists <node_ip> <mo_path> <attribute> <expected_content>
# Returns 0 (true) if the attribute output contains expected_content, 1 otherwise.
mos_mo_exists() {
    local node_ip="$1"
    local mo_path="$2"
    local attr="$3"
    local expected="$4"
    local mos_file="/tmp/mos_exists_$$.mos"

    cat > "$mos_file" << EOF
lt all
!sleep 10
get ${mo_path} ${attr}
EOF

    local output
    output=$(mos_run "$node_ip" "$mos_file")

    # Exclude lines that are command echoes (prompt or raw command)
    if echo "$output" | grep -v "^get \|^lt \|^!\|> get \|> lt \|> pr \|Total:" | grep -q "$expected"; then
        return 0
    else
        return 1
    fi
}

# Set a single attribute on a MO.
# Usage: mos_set <node_ip> <mo_path> <attribute> <value>
mos_set() {
    local node_ip="$1"
    local mo_path="$2"
    local attr="$3"
    local value="$4"
    local mos_file="/tmp/mos_set_$$.mos"

    cat > "$mos_file" << EOF
lt all
!sleep 10
set ${mo_path} ${attr} ${value}
EOF

    mos_run "$node_ip" "$mos_file"
}

# Create a MO with attribute values (values only, no attribute names).
# Usage: mos_create <node_ip> <mo_path> <value1> [value2] [value3] ...
# Values are provided in the order moshell prompts for them.
mos_create() {
    local node_ip="$1"
    local mo_path="$2"
    shift 2
    local mos_file="/tmp/mos_create_$$.mos"

    {
        echo "lt all"
        echo "!sleep 10"
        echo "cr ${mo_path}"
        for val in "$@"; do
            echo "$val"
        done
    } > "$mos_file"

    mos_run "$node_ip" "$mos_file"
}

# Unlock a MO (set administrativeState to 1).
# Usage: mos_unlock <node_ip> <mo_path>
mos_unlock() {
    mos_set "$1" "$2" "administrativeState" "1"
}

# Lock a MO (set administrativeState to 0).
# Usage: mos_lock <node_ip> <mo_path>
mos_lock() {
    mos_set "$1" "$2" "administrativeState" "0"
}

# Get attribute value as raw text (last field on the attribute line).
# Use when the value is not in parenthesized format (e.g., MO references).
# Usage: mos_get_ref <node_ip> <mo_path> <attribute> <pattern>
# pattern: grep -o pattern to extract the value, e.g., "SectorEquipmentFunction=[^ ]*"
mos_get_ref() {
    local node_ip="$1"
    local mo_path="$2"
    local attr="$3"
    local pattern="$4"
    local mos_file="/tmp/mos_get_ref_$$.mos"

    cat > "$mos_file" << EOF
lt all
!sleep 10
get ${mo_path} ${attr}
EOF

    local output
    output=$(mos_run "$node_ip" "$mos_file")
    echo "$output" | grep -o "$pattern" | head -1
}

# Check alarms on a MO.
# Usage: mos_alarms <node_ip> <mo_path>
mos_alarms() {
    local node_ip="$1"
    local mo_path="$2"
    local mos_file="/tmp/mos_alarms_$$.mos"

    cat > "$mos_file" << EOF
lt all
!sleep 10
al ${mo_path}
EOF

    mos_run "$node_ip" "$mos_file"
}

# Wait for MO to reach a target operational state with timeout.
# Usage: mos_wait_enabled <node_ip> <mo_path> [timeout_seconds]
# Returns 0 if ENABLED within timeout, 1 otherwise.
mos_wait_enabled() {
    local node_ip="$1"
    local mo_path="$2"
    local timeout="${3:-60}"
    local elapsed=0
    local interval=10

    while [ $elapsed -lt $timeout ]; do
        local state
        state=$(mos_get_oper_state "$node_ip" "$mo_path")
        if [ "$state" = "ENABLED" ]; then
            return 0
        fi
        sleep $interval
        elapsed=$((elapsed + interval))
    done
    return 1
}

# Get a boolean or plain-text attribute (no parentheses in moshell output).
# For attributes like "isHoAllowed  true" or "anrMeasOn  false".
# Returns the raw value text (e.g., "true", "false", or the literal string).
# Usage: mos_get_bool <node_ip> <mo_path> <attribute>
mos_get_bool() {
    local node_ip="$1"
    local mo_path="$2"
    local attr="$3"
    local mos_file="/tmp/mos_get_bool_$$.mos"

    cat > "$mos_file" << EOF
lt all
!sleep 10
get ${mo_path} ${attr}
EOF

    local output
    output=$(mos_run "$node_ip" "$mos_file")
    # Match line with the attribute and extract last whitespace-separated field
    echo "$output" | grep -v "^get \|^lt \|^!" | grep "$attr" | tail -1 | awk '{print $NF}'
}

# Check if a child MO exists under a parent.
# Uses "pr" to list children matching a pattern under the parent.
# Usage: mos_child_exists <node_ip> <parent_mo> <child_pattern> <expected_text>
# Example: mos_child_exists "$IP" "EUtranCellFDD=x,GUtranFreqRelation=y" "GUtranCellRelation=" "1687105"
# Returns 0 if found, 1 if not.
mos_child_exists() {
    local node_ip="$1"
    local parent_mo="$2"
    local child_pattern="$3"
    local expected="$4"
    local mos_file="/tmp/mos_child_$$.mos"

    cat > "$mos_file" << EOF
lt all
!sleep 10
pr ${parent_mo},${child_pattern}
EOF

    local output
    output=$(mos_run "$node_ip" "$mos_file")
    if echo "$output" | grep -v "^pr \|^lt \|^!" | grep -q "$expected"; then
        return 0
    else
        return 1
    fi
}
