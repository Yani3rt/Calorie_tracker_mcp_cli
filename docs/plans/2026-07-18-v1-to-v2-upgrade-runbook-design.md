# V1-to-V2 Upgrade Runbook Design

**Date:** 2026-07-18  
**Status:** Approved

## Purpose

Replace the README's short upgrade note with a complete operational runbook
for moving an existing V1 installation to V2 across the CLI executable, MCP
server configuration, and profile database.

## Location

Keep the full guide in `README.md` under a discoverable **Upgrade from V1 to
V2** heading. Do not create a second user-facing guide that could drift.

## Required sequence

1. Define paths for the V1 database, private backup, saved V1 wheel, V2 wheel,
   and managed executable.
2. Use the V1 executable to back up the V1 database before upgrading.
3. Preserve the V1 wheel so rollback remains possible after the managed venv
   is upgraded.
4. Build and install the `0.2.0` wheel, which updates both the CLI and MCP
   executables in the shared managed venv.
5. Configure the CLI to use a new V2 `CALORIE_TRACKER_DB` path.
6. Run `doctor` to initialize and verify the fresh V2 database.
7. Show a complete MCP JSON configuration using the installed V2 MCP command
   and the new V2 database path.
8. Tell the user to restart the MCP client and verify the tools after changing
   its configuration.
9. State explicitly that V2 does not import or migrate V1 meal data.
10. Document rollback by reinstalling the saved V1 wheel and restoring the
    original V1 database path and MCP configuration.

## Safety rules

- Never point the V2 executable at the V1 database.
- Never overwrite or delete the V1 database during upgrade.
- Back up before replacing the managed executable.
- Preserve the old wheel because the installer upgrades the shared venv in
  place.
- Use distinct, absolute V1 and V2 database paths.

## Verification

Extend the existing README release-contract test before editing the README.
The test must require the upgrade heading, backup-before-install ordering,
saved V1 wheel, `0.2.0` installer command, new V2 database path, `doctor`, MCP
configuration, restart instruction, no-data-migration statement, and rollback
steps.

No production code or dependency changes are required.
