# Calorie Tracker V2 Expanded Nutrients Design

**Date:** 2026-07-18  
**Status:** Approved  
**Target:** Fresh, incompatible V2 profile databases

## 1. Purpose

Extend authoritative meal totals with optional carbohydrate, fat, fiber, sugar,
and sodium estimates. Surface the values consistently through the domain,
SQLite storage, CLI and MCP contracts, summaries, revision history,
idempotency, and exports.

V2 intentionally does not migrate V1 databases. A V1 profile remains intact
and must be preserved at its existing path; V2 requires a different database
path.

## 2. Compatibility boundary

- New databases initialize directly at SQLite `user_version = 2`.
- Existing V2 databases open normally.
- V2 refuses to open V1 databases and returns a structured
  `configuration_error` that identifies the detected and required schema
  versions and directs the user to configure a new `CALORIE_TRACKER_DB` path.
- Refusal happens before any statement can mutate the V1 database.
- V2 never deletes, resets, migrates, or overwrites V1 data.
- Result envelopes report `meta.schema_version: 2`.
- V1 executables continue to reject V2 databases as newer, unsupported schemas.

## 3. Meal nutrient model

The meal remains the authoritative summary record. Add these optional fields:

| External field | SQLite column | Type and rules |
|---|---|---|
| `estimated_total_carbohydrate_g` | `estimated_total_carbohydrate_mg` | Nullable, non-negative decimal, normalized to 0.1 g |
| `estimated_total_fat_g` | `estimated_total_fat_mg` | Nullable, non-negative decimal, normalized to 0.1 g |
| `estimated_total_fiber_g` | `estimated_total_fiber_mg` | Nullable, non-negative decimal, normalized to 0.1 g |
| `estimated_total_sugar_g` | `estimated_total_sugar_mg` | Nullable, non-negative decimal, normalized to 0.1 g |
| `estimated_total_sodium_mg` | `estimated_total_sodium_mg` | Nullable, non-negative whole integer |

Gram values use integer milligrams in SQLite, matching the existing exact
protein-storage pattern. Sodium is already expressed in milligrams and is
stored directly as an integer.

Meal items do not gain new nutrient fields in V2.

## 4. Request and response contracts

Create requests may omit any of the five fields or provide `null`. Update
requests preserve the existing patch semantics:

- Omitted field: leave the current value unchanged.
- Explicit `null`: clear the estimate.
- Numeric value: validate, normalize, and replace the current value.

All meal responses include the five fields and use `null` when an estimate is
unknown. Values participate in creation fingerprints, so an idempotency-key
replay conflicts when any nutrient differs. Immutable revision snapshots also
include them.

CLI and MCP adapters continue to call the same application services and emit
the same result shape.

## 5. Aggregation and exports

The log-meal daily totals, daily summaries, range summaries, meal-type
breakdowns, and confidence breakdowns include all five new nutrients.

Missing nutrient estimates count as zero during aggregation. This deliberately
favors a simple numeric summary even though it may understate intake. Gram
totals are normalized to 0.1 g and sodium totals remain whole integers.

JSON exports inherit the expanded meal representation. CSV exports add one
column for each external field.

## 6. Validation and errors

- Gram nutrient values must be finite, non-negative decimals.
- Sodium must be a non-negative integer; booleans and numeric strings are not
  accepted as integers.
- Optional fields accept `null`.
- An incompatible V1 database produces `configuration_error`, not a generic
  storage failure, with no mutation of the source database.

## 7. Verification

Implementation follows test-driven development. Coverage includes:

- V2 initialization and explicit, non-mutating V1 refusal.
- Optional validation, normalization, serialization, and SQLite round trips.
- Create, update, explicit clearing, revisions, and idempotency conflicts.
- Summary aggregation with missing estimates treated as zero.
- JSON and CSV exports.
- CLI and MCP contract parity.
- Result-envelope schema version 2.
- Full pytest, Ruff, mypy, package build, and wheel test verification.

No new production dependency is required.
