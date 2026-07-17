# Calorie Tracker MCP and CLI Design

**Date:** 2026-07-17  
**Status:** Approved  
**Target:** Local Fedora Linux installation  

## 1. Purpose

Build a local, agent-first calorie tracker consisting of an MCP server and a
first-class CLI. An external agent estimates calories and protein and calls the
tracker to persist, edit, query, summarize, and export those estimates.

The project does not implement the agent itself, meal estimation, image
analysis, or external nutrition-database lookup.

## 2. Product constraints

- Each person has a separately configured local agent profile.
- Each profile owns a separate SQLite database.
- There is no multi-user schema, authentication, OAuth, or account system.
- The MCP uses local `stdio` only.
- The CLI emits JSON by default and optionally renders tables for humans.
- Meals can be inserted for current or past dates.
- The configured profile timezone applies to every meal.
- The agent supplies all calorie and protein estimates.
- A valid `log_meal` call writes immediately; there is no confirmation gate.
- Meal creation requires a caller-generated idempotency key.
- Updates are revision-checked, and deletions are recoverable.
- V1 includes calorie and protein goals, but not water, weight, carbohydrates,
  fat, exercise, or broader wellness tracking.

## 3. Research findings

Several existing projects informed the design:

- [akutishevsky/nutrition-mcp](https://github.com/akutishevsky/nutrition-mcp)
  demonstrates a broad hosted tracker with OAuth, Supabase, timezone-aware
  logging, idempotency, history, summaries, and exports. Its hosted multi-user
  architecture is excessive for this local two-profile use case.
- [davidmosiah/wellness-nourish](https://github.com/davidmosiah/wellness-nourish)
  has strong CLI coverage, agent-oriented tool descriptions, explicit mutation
  behavior, diagnostics, and source/confidence handling. Its feature set and
  filesystem stores are broader and less transactional than required here.
- [ronkommoji/nutrition-mcp](https://github.com/ronkommoji/nutrition-mcp)
  is close to the desired small, local calorie/protein tracker, but assumes one
  filesystem profile and lacks the required SQLite, CLI, goals, and revision
  model.
- [deadletterq/mcp-opennutrition](https://github.com/deadletterq/mcp-opennutrition)
  is a useful local food-lookup server, but lookup is intentionally outside this
  project's V1 boundary.

The project will reuse patterns rather than fork one of these implementations.
The official Python MCP SDK supports the selected `stdio` transport, and SQLite
is appropriate for a low-volume, single-machine application.

## 4. Architecture

```mermaid
flowchart LR
    Agent["Existing Agent"] -->|"MCP stdio"| MCP["MCP adapter"]
    Agent -->|"Shell commands"| CLI["JSON-first CLI"]

    MCP --> App["Application services"]
    CLI --> App

    App --> Domain["Domain models and validation"]
    App --> Repo["Repository port"]
    Repo --> SQLite["SQLite repository"]
    SQLite --> DB[("Profile-specific calories.db")]
```

### 4.1 Runtime

- Python 3.12 or newer.
- Official stable MCP Python SDK, pinned below its next breaking major version.
- Standard-library `sqlite3`, `argparse`, `zoneinfo`, `json`, and `csv`.
- No HTTP framework, database server, daemon, or runtime container.

### 4.2 Package boundaries

```text
src/calorie_tracker/
├── domain/
│   ├── models.py
│   ├── validation.py
│   └── errors.py
├── application/
│   ├── meals.py
│   ├── goals.py
│   ├── summaries.py
│   └── exports.py
├── ports/
│   └── repository.py
├── adapters/
│   └── sqlite_repository.py
├── interfaces/
│   ├── cli.py
│   └── mcp_server.py
├── migrations/
├── config.py
└── __main__.py
```

The domain and application layers do not import MCP or CLI types. Both
interfaces call the same application services and serialize the same result
objects.

### 4.3 Executables

- `calorie-tracker`: management CLI.
- `calorie-tracker-mcp`: protocol-safe MCP `stdio` entry point.

The MCP executable reserves `stdout` for JSON-RPC. Diagnostics go to `stderr`.

## 5. Configuration and profile isolation

Database path precedence:

1. CLI `--db PATH`.
2. `CALORIE_TRACKER_DB`.
3. `$XDG_DATA_HOME/calorie-tracker/calories.db`, falling back to
   `~/.local/share/calorie-tracker/calories.db`.

The initial timezone comes from `CALORIE_TRACKER_TIMEZONE` and defaults to
`UTC`. Once initialized, the timezone stored in the profile database is
authoritative. It can be changed explicitly with the CLI.

Example agent configuration:

```json
{
  "command": "/home/user/.local/share/calorie-tracker/venv/bin/calorie-tracker-mcp",
  "env": {
    "CALORIE_TRACKER_DB": "/home/user/.local/share/calorie-tracker/alex/calories.db",
    "CALORIE_TRACKER_TIMEZONE": "America/New_York"
  }
}
```

Each agent profile uses a different database path. No operation accepts a
`user_id` or a path-changing argument through MCP.

## 6. Domain model

### 6.1 Meal

The meal is the authoritative summary record.

| Field | Type | Rules |
|---|---|---|
| `id` | UUID string | Server-generated |
| `idempotency_key` | string | Required and unique per database |
| `request_fingerprint` | string | Hash of canonical creation payload |
| `local_date` | ISO date | Always present; summary bucket |
| `local_time` | local time or null | May be unknown for historical entries |
| `occurred_at_utc` | UTC datetime or null | Derived only when unambiguous |
| `timezone` | IANA timezone | Immutable snapshot at write time |
| `meal_type` | enum | `breakfast`, `lunch`, `dinner`, `snack`, `other` |
| `meal_label` | string or null | Free-form descriptive label |
| `estimated_total_calories` | integer | Non-negative; authoritative |
| `estimated_total_protein_g` | decimal | Non-negative; authoritative |
| `confidence` | enum | `low`, `medium`, `high` |
| `raw_text` | string | Original agent-supplied description |
| `notes` | string or null | Assumptions and context |
| `revision` | integer | Starts at 1 and increases per mutation |
| `created_at` | UTC datetime | Immutable |
| `updated_at` | UTC datetime | Latest mutation |
| `deleted_at` | UTC datetime or null | Soft deletion marker |

The original generic `entry_type` is intentionally omitted. This schema is
meal-specific. New record categories should use separate domain models and
tools rather than broadening the meal type.

### 6.2 Meal items

A meal has zero or more ordered items:

| Field | Type | Rules |
|---|---|---|
| `id` | UUID string | Server-generated |
| `meal_id` | UUID string | Foreign key to meal |
| `position` | integer | Stable display order |
| `name` | string | Required |
| `quantity` | string | Free form, such as `2 large` or `about 200 g` |
| `estimated_calories` | integer | Non-negative |
| `estimated_protein_g` | decimal | Non-negative |
| `confidence` | enum | `low`, `medium`, `high` |
| `notes` | string or null | Item-specific assumptions |

Meal totals remain authoritative even when items exist. Responses compute item
subtotals and the unallocated difference. Material differences generate a
warning but do not reject the meal.

### 6.3 Meal revisions

Every create, update, delete, and restore stores an immutable snapshot:

| Field | Type |
|---|---|
| `meal_id` | UUID string |
| `revision` | integer |
| `action` | `created`, `updated`, `deleted`, `restored` |
| `snapshot_json` | canonical JSON containing the meal and items |
| `changed_at` | UTC datetime |

The current-state meal and item tables keep normal queries fast. Revision
snapshots support inspection and restoration.

### 6.4 Goal history

Goals are effective-dated:

| Field | Type |
|---|---|
| `effective_from_date` | ISO date, unique |
| `daily_calorie_target` | positive integer |
| `daily_protein_g_target` | positive decimal |
| `created_at` | UTC datetime |

The applicable goal for a date is the latest record whose effective date is on
or before that date. Historical summaries therefore remain meaningful after a
goal changes.

### 6.5 Supporting tables

- `profile_settings`.
- `schema_migrations`.

SQLite tables use strict typing, checks, foreign keys, and indexes for date,
meal type, deletion state, idempotency, and revision history.

## 7. Time semantics

- The configured IANA timezone applies to all meals.
- A call without a date uses the current profile-local date and time.
- A past entry may provide a date without a time; the server does not invent
  false precision.
- `local_date` is authoritative for summaries and date filters.
- The timezone is snapshotted on the meal so later profile changes do not
  rebucket history.
- When a local time is unambiguous, the server also stores UTC.
- Ambiguous DST times retain the local value, leave UTC unresolved when needed,
  and return a warning.
- Impossible local times return `validation_error`.

## 8. MCP contract

V1 exposes no prompts and no nutrition-estimation or network tools.

### 8.1 Meal tools

- `log_meal`
- `get_meal`
- `list_meals`
- `update_meal`
- `delete_meal`
- `restore_meal`
- `get_meal_history`

`log_meal` requires an idempotency key. Replaying the same key and canonical
payload returns the original meal. Replaying the key with different data
returns `idempotency_conflict`.

`update_meal` and `delete_meal` require `expected_revision`. A stale revision
returns `revision_conflict`. When an update includes `items`, the supplied array
replaces the current complete item list. Omitting `items` leaves it unchanged.

### 8.2 Goal and reporting tools

- `set_goals`
- `get_goals`
- `get_summary`
- `export_meals`

`get_summary` accepts a date or inclusive date range and returns totals, daily
averages, applicable goals, progress, remaining calories/protein, meal-type
breakdown, confidence distribution, and per-day details.

`export_meals` produces bounded JSON or CSV. It may return a small export inline
or write to an explicitly supplied local path.

### 8.3 Result envelope

Success:

```json
{
  "ok": true,
  "data": {},
  "warnings": [],
  "meta": {
    "schema_version": 1
  }
}
```

Failure:

```json
{
  "ok": false,
  "error": {
    "code": "revision_conflict",
    "message": "Meal has changed since revision 2.",
    "details": {
      "expected_revision": 2,
      "current_revision": 3
    }
  }
}
```

Stable error codes include:

- `validation_error`
- `not_found`
- `revision_conflict`
- `idempotency_conflict`
- `configuration_error`
- `storage_error`

MCP annotations identify read-only, destructive, and idempotent tools.

## 9. CLI contract

```text
calorie-tracker doctor

calorie-tracker meal add|get|list|update|delete|restore|history
calorie-tracker goals set|get|history
calorie-tracker summary
calorie-tracker export
calorie-tracker profile show|set-timezone
calorie-tracker db info|migrate|backup
```

Complex mutations accept JSON from a string, a file, or `stdin`:

```bash
calorie-tracker meal add --input meal.json
calorie-tracker meal add --input-json '{"idempotency_key":"..."}'
cat meal.json | calorie-tracker meal add --input -
```

JSON is the default output. `--output table` renders selected commands for
humans, and `--pretty` indents JSON without changing its schema. Results go to
`stdout`; diagnostics go to `stderr`.

Exit codes:

| Code | Meaning |
|---:|---|
| 0 | Success |
| 2 | Command usage or validation error |
| 3 | Not found |
| 4 | Revision or idempotency conflict |
| 5 | Configuration error |
| 6 | Storage or migration error |

## 10. Transactions and concurrency

Each connection enables:

```text
PRAGMA foreign_keys = ON
PRAGMA journal_mode = WAL
PRAGMA busy_timeout = 5000
```

Mutations use `BEGIN IMMEDIATE` and complete atomically. A meal mutation loads
the current state, checks idempotency or revision rules, validates the new
state, changes the current tables, writes the revision snapshot, and commits.
Any exception rolls back the complete operation.

The creation fingerprint uses canonical JSON with stable key ordering,
normalized decimal values, and explicit optional-field handling.

Default reads and summaries exclude soft-deleted meals.

## 11. Diagnostics and failure behavior

- Expected failures return structured errors.
- Internal exceptions and stack traces are never sent through MCP.
- Unexpected details go to `stderr` without meal contents.
- `doctor` checks configuration, migrations, writability, database integrity,
  timezone validity, and required SQLite capabilities.
- Export and backup operations never mutate meal records.

## 12. Privacy and security

- No telemetry or application-initiated network calls.
- Profile directories default to mode `0700`.
- Databases, backups, and personal-data exports default to mode `0600`.
- SQL statements use parameters exclusively.
- Meal contents are excluded from operational logs.
- MCP cannot change its configured database path.
- Existing export files require an explicit overwrite option.

## 13. Testing strategy

### 13.1 Domain tests

- Meal and item validation.
- Enums and non-negative nutrition values.
- Item subtotal and warning calculations.
- Date and DST normalization.
- Canonical payload fingerprints.
- Effective-dated goal selection.
- Daily and range summaries.

### 13.2 SQLite integration tests

- Initial and repeat migrations.
- Foreign keys and checks.
- Idempotent replay and conflicting payloads.
- Revision creation for all mutations.
- Deletion and restoration.
- Transaction rollback.
- Backup and recovery.
- Concurrent connections under WAL.

### 13.3 Interface contract tests

- CLI JSON, table output, exit codes, and stream separation.
- MCP tool discovery, schemas, structured output, and error envelopes.
- Shared fixtures proving CLI/MCP domain parity.
- Full lifecycle: create, read, summarize, update, delete, restore, export.
- Protocol test proving MCP `stdout` contains no diagnostics.

## 14. Fedora delivery

V1 ships as:

- A Python wheel.
- A Fedora-oriented installation script that creates an isolated virtual
  environment.
- The two console executables.
- Example agent-profile configuration.
- A removal script that preserves databases unless explicitly asked to delete
  them.

The release is smoke-tested in a Fedora container using the installation path,
then exercised with `doctor`, a full CLI lifecycle, and an MCP client protocol
test. No systemd service, Docker runtime, database server, or port is required
on the target computer.

## 15. Explicitly deferred

- Agent implementation and prompts.
- Nutrition estimation and food databases.
- Barcode or photo analysis.
- Streamable HTTP and remote access.
- Authentication and multi-user storage.
- Water, weight, carbs, fat, exercise, and micronutrients.
- Web or mobile UI.
- Heuristic duplicate detection.

