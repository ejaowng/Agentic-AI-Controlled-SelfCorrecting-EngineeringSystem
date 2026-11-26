---
name: moshell-automation
description: Rules and utilities for executing moshell commands on Ericsson nodes. Use when writing or executing .mos scripts, querying MOs, or modifying node configuration on CRGNB or MSRBS nodes.
---

# Moshell Automation Rules

## Universal Rules (STRICTLY ENFORCED)

1. **`lt all` first** — Always include `lt all` as the first command in .mos files on CRGNB. Without it, `get` returns "Total: 0 MOs".
2. **One attribute per `get`/`set`** — Do NOT combine multiple attributes in a single get/set line.
3. **One objective per .mos script** — Get one value, evaluate, then write the next script for the next action.
4. **VERIFY → FIX → RE-VERIFY** — Every MO operation must verify state, fix if wrong, then re-verify. `Total: 0 MOs` = path failure, not success.
5. **EXHAUST ALTERNATIVES** — If a primary path fails, try all known candidates from snapshots. For dependency chains: check ALL lower layers bottom-up before failing.
6. **LOCK before modifying** — LOCK NRSectorCarrier before changing configuredMaxTxPower, then UNLOCK.
7. **Use partial MO names** — e.g., `get NRSectorCarrier=26 configuredMaxTxPower` (no full path with GNBDUFunction prefix needed).
8. **Regex for long names** — `get NRCellDU=.*0002_10 cellBarred` (the `.*` prefix is required because plain names return 0 MOs on CRGNB).
9. **DERIVE `mos_create` PARAMS FROM SNAPSHOT** — Locate an existing instance, count ALL prompted attributes, provide values in order. `moRef` attributes need full LDN paths. Include a reference comment citing the snapshot source.

## Available Functions (from mos_utils.sh)

The utility library is located at `knowledge/mos_utils.sh` (project root).
All scripts MUST contain: `source mos_utils.sh`

| Function | Purpose |
|----------|---------|
| `mos_run` | Execute arbitrary moshell commands |
| `mos_get_admin_state` | Check administrative state |
| `mos_get_oper_state` | Check operational state |
| `mos_get_value` | Read a single attribute value |
| `mos_get_ref` | Read a reference attribute |
| `mos_mo_exists` | Check if an MO exists |
| `mos_set` | Set a single attribute value |
| `mos_create` | Create a new MO |
| `mos_unlock` | Set adminState to UNLOCKED |
| `mos_lock` | Set adminState to LOCKED |
| `mos_wait_enabled` | Wait for operState = ENABLED |

## Execution Pattern

```
write .mos → execute → read output → decide next action → write next .mos
```

- Never pre-write all scripts
- Each step is written, executed, and verified independently
- Do NOT create "run_all" master scripts
- Do NOT batch multiple reads into one big script

## Remote Execution

Scripts are transferred to the moshell server and executed there:

```bash
# Connection info comes from mission.env:
# MOSHELL_HOST, MOSHELL_USER, MOSHELL_PASSWORD

# Execute a .mos file on a node:
moshell $NODE_IP < file.mos

# Commands require confb+/confb- for auto-confirm
```

## Moshell Path

On the moshell server: `/usr/moshell/moshell`
