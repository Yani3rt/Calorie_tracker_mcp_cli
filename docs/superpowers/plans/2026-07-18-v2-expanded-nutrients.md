# V2 Expanded Nutrients Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship an intentionally incompatible V2 database and API contract that stores optional meal-level carbohydrate, fat, fiber, sugar, and sodium estimates and aggregates missing estimates as zero.

**Architecture:** Fresh databases initialize directly at SQLite schema version 2; any nonzero schema other than 2 is rejected with `configuration_error` before mutation. The five optional nutrients flow through immutable domain objects, Pydantic requests, fingerprints, SQLite rows, summaries, revisions, CLI/MCP responses, and exports while meal items remain unchanged.

**Tech Stack:** Python 3.12+, dataclasses, Decimal, Pydantic 2, stdlib sqlite3, official MCP Python SDK, pytest, Ruff, mypy, setuptools/build.

## Global Constraints

- Do not add production dependencies.
- V2 must never migrate, reset, delete, or overwrite a V1 database.
- Optional gram nutrients normalize to `0.1 g` and persist as integer milligrams.
- Optional sodium accepts only non-negative whole milligrams.
- Missing nutrient values aggregate as zero.
- Meal-item contracts remain unchanged.
- Every production change follows red-green-refactor: run the focused test and observe the expected failure before implementation.
- Use `pnpm` only if JavaScript dependencies unexpectedly become necessary; this Python change needs none.

---

## File map

- `src/calorie_tracker/adapters/migrations/002_initial_v2.sql` — complete fresh V2 schema.
- `src/calorie_tracker/adapters/sqlite_repository.py` — schema gate, exact unit conversion, persistence, row hydration, and SQL aggregates.
- `src/calorie_tracker/domain/models.py` — optional nutrient normalization and meal/draft/patch serialization.
- `src/calorie_tracker/domain/fingerprint.py` — canonical creation payload for idempotency.
- `src/calorie_tracker/interfaces/contracts.py` — optional strict create and patch fields.
- `src/calorie_tracker/interfaces/mcp_server.py` — expanded `log_meal` MCP signature.
- `src/calorie_tracker/ports/repository.py` — nutrient columns on aggregate rows.
- `src/calorie_tracker/application/meals.py` — post-log daily nutrient totals.
- `src/calorie_tracker/application/summaries.py` — daily, period, and meal-type nutrient totals.
- `src/calorie_tracker/application/exports.py` — expanded CSV contract; JSON inherits `Meal.to_dict()`.
- `src/calorie_tracker/application/results.py` — API schema version 2.
- `src/calorie_tracker/interfaces/output.py` — expanded human table summaries and meal lists.
- `src/calorie_tracker/__init__.py`, `pyproject.toml` — package version `0.2.0`.
- `README.md` — V2 examples, optional-field semantics, and V1 incompatibility warning.
- Existing focused tests under `tests/domain`, `tests/adapters`, `tests/application`, `tests/interfaces`, `tests/system`, and `tests/release` — behavioral proof and release regression coverage.

---

### Task 1: Establish the safe V2 schema boundary

**Files:**
- Delete: `src/calorie_tracker/adapters/migrations/001_initial.sql`
- Create: `src/calorie_tracker/adapters/migrations/002_initial_v2.sql`
- Modify: `src/calorie_tracker/adapters/sqlite_repository.py:49-265`
- Modify: `src/calorie_tracker/application/results.py:1-26`
- Test: `tests/adapters/test_migrations.py`
- Test: `tests/system/test_migration_failure.py`
- Test: `tests/test_results.py`
- Test: `tests/interfaces/test_cli_streams.py`

**Interfaces:**
- Produces: `SCHEMA_VERSION = 2` behavior for database initialization and JSON envelopes.
- Produces: `ConfigurationError` on existing schema versions other than 2, including V1.

- [ ] **Step 1: Write failing schema-boundary tests**

Replace the migration expectation and add a V1 preservation test:

```python
def test_initialize_applies_v2_initial_schema_once(tmp_path: Path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "v2.db", "UTC"))
    try:
        repository.initialize()
        row = repository.connection.execute(
            "SELECT version, name FROM schema_migrations"
        ).fetchone()
        assert tuple(row) == (2, "002_initial_v2")
        assert repository.connection.execute("PRAGMA user_version").fetchone()[0] == 2
    finally:
        repository.close()


def test_v2_refuses_v1_without_mutating_it(tmp_path: Path) -> None:
    db = tmp_path / "v1.db"
    connection = sqlite3.connect(db)
    connection.execute("CREATE TABLE sentinel (value TEXT NOT NULL)")
    connection.execute("INSERT INTO sentinel VALUES ('preserve-me')")
    connection.execute("PRAGMA user_version = 1")
    connection.commit()
    connection.close()
    original_bytes = db.read_bytes()

    with pytest.raises(ConfigurationError, match=r"version 1.*version 2.*new.*path"):
        SQLiteRepository.open(Settings(db, "UTC"))

    assert db.read_bytes() == original_bytes
    assert not any(Path(f"{db}{suffix}").exists() for suffix in ("-wal", "-shm", "-journal"))
    verification = sqlite3.connect(db)
    try:
        assert verification.execute("PRAGMA user_version").fetchone()[0] == 1
        assert verification.execute("SELECT value FROM sentinel").fetchone()[0] == "preserve-me"
        assert verification.execute(
            "SELECT COUNT(*) FROM sqlite_schema WHERE name = 'profile_settings'"
        ).fetchone()[0] == 0
    finally:
        verification.close()
```

Update envelope assertions to `{"schema_version": 2}` and change the synthetic failing migration statement in `tests/system/test_migration_failure.py` to `PRAGMA user_version = 2`.

- [ ] **Step 2: Run the focused tests and verify RED**

Run:

```bash
.venv/bin/pytest tests/adapters/test_migrations.py tests/system/test_migration_failure.py tests/test_results.py tests/interfaces/test_cli_streams.py -q
```

Expected: failures report schema version `1`, the old migration name, and V1 opening without `ConfigurationError`.

- [ ] **Step 3: Implement the V2 gate and fresh schema**

In `sqlite_repository.py`, replace the V1 constants with:

```python
_SCHEMA_VERSION = 2
_INITIAL_MIGRATION_NAME = "002_initial_v2"
_INITIAL_MIGRATION_FILE = "002_initial_v2.sql"
```

Immediately after `sqlite3.connect()` and before WAL mode, file chmod, or any other
database setup, call a new `_assert_supported_schema_version(connection)` helper.
Repeat the same check at the start of `initialize()` and inside its
`BEGIN IMMEDIATE` block. The helper allows only `0` and `2`:

```python
current_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
if current_version not in {0, _SCHEMA_VERSION}:
    raise ConfigurationError(
        f"Database schema version {current_version} is incompatible with required "
        f"version {_SCHEMA_VERSION}. Configure CALORIE_TRACKER_DB to a new database path; "
        "the existing database was not modified."
    )
```

This early check is required because the current `open()` enables WAL before
`initialize()`; V1 refusal must happen before that write-capable pragma. Insert
migration row `(2, "002_initial_v2", now)` and execute `PRAGMA user_version = 2`
only after all schema statements succeed. Import `ConfigurationError` alongside
the existing errors. Strengthen the V1 test by comparing `db.read_bytes()`
before and after refusal and asserting that `v1.db-wal`, `v1.db-shm`, and
`v1.db-journal` do not exist.

Create `002_initial_v2.sql` from the current schema and add these nullable checked columns after protein:

```sql
estimated_total_carbohydrate_mg INTEGER CHECK (estimated_total_carbohydrate_mg >= 0),
estimated_total_fat_mg INTEGER CHECK (estimated_total_fat_mg >= 0),
estimated_total_fiber_mg INTEGER CHECK (estimated_total_fiber_mg >= 0),
estimated_total_sugar_mg INTEGER CHECK (estimated_total_sugar_mg >= 0),
estimated_total_sodium_mg INTEGER CHECK (estimated_total_sodium_mg >= 0),
```

Set one `SCHEMA_VERSION = 2` constant in `application/results.py` and use it in both `success()` and `failure()`.

- [ ] **Step 4: Run focused tests and verify GREEN**

Run the command from Step 2. Expected: all selected tests pass and the V1 sentinel remains untouched.

- [ ] **Step 5: Commit the schema boundary**

```bash
git add src/calorie_tracker/adapters/migrations src/calorie_tracker/adapters/sqlite_repository.py src/calorie_tracker/application/results.py tests/adapters/test_migrations.py tests/system/test_migration_failure.py tests/test_results.py tests/interfaces/test_cli_streams.py
git commit -m "feat: establish incompatible V2 schema"
```

---

### Task 2: Add optional nutrients to domain and request contracts

**Files:**
- Modify: `src/calorie_tracker/domain/models.py:9-402`
- Modify: `src/calorie_tracker/domain/fingerprint.py:21-54`
- Modify: `src/calorie_tracker/interfaces/contracts.py:48-119`
- Modify: `src/calorie_tracker/interfaces/mcp_server.py:238-291`
- Test: `tests/domain/test_models.py`
- Test: `tests/domain/test_fingerprint.py`
- Test: `tests/interfaces/test_cli_contracts.py`
- Test: `tests/interfaces/test_mcp_tools.py`
- Test: `tests/interfaces/test_mcp_contract_parity.py`

**Interfaces:**
- Produces on `MealDraft`, `Meal`, and `MealPatch`: `estimated_total_carbohydrate_g`, `estimated_total_fat_g`, `estimated_total_fiber_g`, `estimated_total_sugar_g` as `Decimal | None`; `estimated_total_sodium_mg` as `int | None`.
- Produces: create omission/null semantics and patch omission/explicit-null semantics.

- [ ] **Step 1: Write failing domain and contract tests**

Add a fully populated meal assertion:

```python
meal = make_meal(
    estimated_total_carbohydrate_g=Decimal("42.04"),
    estimated_total_fat_g=Decimal("12.05"),
    estimated_total_fiber_g=Decimal("8.06"),
    estimated_total_sugar_g=Decimal("4.04"),
    estimated_total_sodium_mg=730,
)
assert meal.estimated_total_carbohydrate_g == Decimal("42.0")
assert meal.estimated_total_fat_g == Decimal("12.1")
assert meal.to_dict()["estimated_total_sodium_mg"] == 730
```

Add parametrized failures for a negative gram value, `Decimal("NaN")`, negative sodium, boolean sodium, and string sodium. Add contract tests proving all five fields may be omitted or null, while `estimated_total_sodium_mg=True` and `"730"` fail with `int_type`.

Add a fingerprint test creating two otherwise identical drafts whose carbohydrate values are `None` and `Decimal("0.0")`; assert their fingerprints differ.

Add a merge-level test proving an omitted nutrient patch preserves a populated value while explicit null clears it. Extend MCP schema coverage to assert all five nutrient properties are advertised and optional; the existing MCP/CLI parity tests cover omitted nutrient calls through `_RawArgumentsTool`.

- [ ] **Step 2: Run tests and verify RED**

```bash
.venv/bin/python -m pytest tests/domain/test_models.py tests/domain/test_fingerprint.py tests/interfaces/test_cli_contracts.py tests/interfaces/test_mcp_tools.py tests/interfaces/test_mcp_contract_parity.py -q
```

Expected: constructors and Pydantic models reject the unknown keyword arguments, fingerprints do not yet include nutrients, and MCP discovery does not advertise the nutrient properties.

- [ ] **Step 3: Implement normalized optional fields**

Rename the internal decimal normalizer to `_normalized_grams` and add:

```python
def _optional_grams(value: Decimal | None, field: str) -> Decimal | None:
    return None if value is None else _normalized_grams(value, field)


def _optional_non_negative_integer(value: int | None, field: str) -> int | None:
    return None if value is None else _non_negative_calories(value, field)


def optional_decimal_to_json_number(value: Decimal | None) -> float | None:
    return decimal_to_json_number(value) if value is not None else None
```

Append the five defaulted fields to `MealDraft` and `Meal`, normalize them in `__post_init__`, and emit them beside calories/protein in `to_dict()`. Add `_Unset`-aware fields to `MealPatch`:

```python
estimated_total_carbohydrate_g: Decimal | None | _Unset = _UNSET
estimated_total_fat_g: Decimal | None | _Unset = _UNSET
estimated_total_fiber_g: Decimal | None | _Unset = _UNSET
estimated_total_sugar_g: Decimal | None | _Unset = _UNSET
estimated_total_sodium_mg: int | None | _Unset = _UNSET
```

Pass each merged value into `MealDraft` without casting away `None`. Add the same fields to the manually enumerated `MealDraft` branch in `_canonical_value()`.

In Pydantic contracts, add to both `LogMealRequest` and `MealPatchRequest`:

```python
estimated_total_carbohydrate_g: Decimal | None = Field(default=None, ge=0)
estimated_total_fat_g: Decimal | None = Field(default=None, ge=0)
estimated_total_fiber_g: Decimal | None = Field(default=None, ge=0)
estimated_total_sugar_g: Decimal | None = Field(default=None, ge=0)
estimated_total_sodium_mg: int | None = Field(default=None, strict=True, ge=0)
```

Forward them from create `to_domain()`. Leave them out of `MealPatchRequest.non_nullable` so explicit null clears them; its existing `model_fields_set` loop forwards omission versus null correctly.

Keep the MCP callable atomic with its request model: add the same five optional parameters to `mcp_server.log_meal` and forward them into `LogMealRequest.model_validate()`. Use `NonNegativeCalories | None` for sodium so FastMCP advertises and enforces strict, whole, non-negative input.

- [ ] **Step 4: Run tests and verify GREEN**

Run the Step 2 command. Expected: all selected tests pass.

- [ ] **Step 5: Commit domain and contracts**

```bash
git add src/calorie_tracker/domain/models.py src/calorie_tracker/domain/fingerprint.py src/calorie_tracker/interfaces/contracts.py src/calorie_tracker/interfaces/mcp_server.py tests/domain/test_models.py tests/domain/test_fingerprint.py tests/interfaces/test_cli_contracts.py tests/interfaces/test_mcp_tools.py tests/interfaces/test_mcp_contract_parity.py docs/superpowers/plans/2026-07-18-v2-expanded-nutrients.md
git commit -m "feat: model optional V2 nutrients"
```

---

### Task 3: Persist, revise, clear, and replay V2 nutrients

**Files:**
- Modify: `src/calorie_tracker/adapters/sqlite_repository.py:704-1235`
- Test: `tests/application/test_log_meal.py`
- Test: `tests/application/test_meal_mutations.py`
- Test: `tests/adapters/test_meal_history.py`

**Interfaces:**
- Consumes: optional nutrient fields from Task 2 and nullable columns from Task 1.
- Produces: exact SQLite round trips, idempotency behavior, updates, explicit clears, and nutrient-bearing revision snapshots.

- [ ] **Step 1: Write failing persistence tests**

Create a meal with `42.1 g` carbohydrate, `12.3 g` fat, `8.0 g` fiber, `4.4 g` sugar, and `731 mg` sodium. Assert the returned meal matches, then query the raw row and assert `(42100, 12300, 8000, 4400, 731)`.

Add a mutation test:

```python
updated = service.update_meal(
    meal.id,
    meal.revision,
    MealPatch(estimated_total_fat_g=None, estimated_total_sodium_mg=800),
)
assert updated.meal.estimated_total_fat_g is None
assert updated.meal.estimated_total_sodium_mg == 800
history = service.get_history(meal.id, include_snapshots=True)
assert history[-1].snapshot["estimated_total_fat_g"] is None
assert history[-1].snapshot["estimated_total_sodium_mg"] == 800
```

Add an idempotency test proving the same key with a changed sugar value raises `IdempotencyConflict`.

- [ ] **Step 2: Run tests and verify RED**

```bash
.venv/bin/pytest tests/application/test_log_meal.py tests/application/test_meal_mutations.py tests/adapters/test_meal_history.py -q
```

Expected: raw nutrient columns remain null and hydrated meals lack persisted values.

- [ ] **Step 3: Implement nullable unit conversion and SQL mapping**

Generalize milligram conversion without changing protein behavior:

```python
@staticmethod
def _grams_to_milligrams(value: Decimal) -> int:
    return int(value * 1000)

@classmethod
def _optional_grams_to_milligrams(cls, value: Decimal | None) -> int | None:
    return None if value is None else cls._grams_to_milligrams(value)

@staticmethod
def _grams_from_milligrams(value: int) -> Decimal:
    return Decimal(value) / Decimal(1000)

@classmethod
def _optional_grams_from_milligrams(cls, value: object) -> Decimal | None:
    return None if value is None else cls._grams_from_milligrams(int(value))
```

Use these helpers in meal insert, update, and `_meal_from_row()`. Add all five columns to the `INSERT INTO meals` column/value lists and to `UPDATE meals SET`. Pass sodium through unchanged. Because revisions serialize `Meal.to_dict()`, no separate revision storage branch is needed.

- [ ] **Step 4: Run tests and verify GREEN**

Run the Step 2 command. Expected: all selected tests pass, including the raw milligram assertion and explicit clear.

- [ ] **Step 5: Commit persistence**

```bash
git add src/calorie_tracker/adapters/sqlite_repository.py tests/application/test_log_meal.py tests/application/test_meal_mutations.py tests/adapters/test_meal_history.py
git commit -m "feat: persist V2 meal nutrients"
```

---

### Task 4: Aggregate V2 nutrient totals

**Files:**
- Modify: `src/calorie_tracker/ports/repository.py:70-85`
- Modify: `src/calorie_tracker/adapters/sqlite_repository.py:340-410,704-712`
- Modify: `src/calorie_tracker/application/meals.py:10-116`
- Modify: `src/calorie_tracker/application/summaries.py:1-267`
- Test: `tests/application/test_log_meal.py`
- Test: `tests/application/test_summaries.py`

**Interfaces:**
- Produces from `NutritionTotals.to_dict()`: the five `estimated_total_*` aggregate values.
- Produces from summary objects: `total_carbohydrate_g`, `total_fat_g`, `total_fiber_g`, `total_sugar_g`, and `total_sodium_mg`.

- [ ] **Step 1: Write failing aggregation tests**

In summary fixtures, allow optional nutrient arguments. Create one populated meal, one nutrient-null meal, and one deleted populated meal. Assert only the active populated values contribute:

```python
assert summary.total_carbohydrate_g == Decimal("42.1")
assert summary.total_fat_g == Decimal("12.3")
assert summary.total_fiber_g == Decimal("8.0")
assert summary.total_sugar_g == Decimal("4.4")
assert summary.total_sodium_mg == 731
assert summary.days[1].total_carbohydrate_g == Decimal("0.0")
assert summary.meal_type_breakdown[MealType.BREAKFAST].total_sodium_mg == 731
assert summary.confidence_breakdown[Confidence.HIGH].total_carbohydrate_g == Decimal("42.1")
```

Assert the post-log `daily_totals.to_dict()` uses the external `estimated_total_*` names and returns numeric zeros for nutrients omitted by another meal.

- [ ] **Step 2: Run tests and verify RED**

```bash
.venv/bin/pytest tests/application/test_log_meal.py tests/application/test_summaries.py -q
```

Expected: aggregate dataclasses and serialized dictionaries lack nutrient fields.

- [ ] **Step 3: Extend SQL aggregates and application summaries**

Add five integer fields to `AggregateRow`. In each daily, meal-type, and confidence SQL projection, add:

```sql
COALESCE(SUM(COALESCE(estimated_total_carbohydrate_mg, 0)), 0)
    AS total_carbohydrate_mg,
COALESCE(SUM(COALESCE(estimated_total_fat_mg, 0)), 0) AS total_fat_mg,
COALESCE(SUM(COALESCE(estimated_total_fiber_mg, 0)), 0) AS total_fiber_mg,
COALESCE(SUM(COALESCE(estimated_total_sugar_mg, 0)), 0) AS total_sugar_mg,
COALESCE(SUM(COALESCE(estimated_total_sodium_mg, 0)), 0) AS total_sodium_mg
```

Hydrate those aliases in `_aggregate_from_row()`.

Extend `NutritionTotals`, `NutritionBreakdown`, `DailySummary`, and `PeriodSummary` with four `Decimal` gram totals and one integer sodium total. Use a shared `_grams_from_milligrams()` that quantizes to `0.1 g`. Their `zero()` and `to_dict()` methods must always emit numeric zero, not null. Sum the fields across days and meal types exactly as protein is summed.

Add `confidence_breakdown: dict[Confidence, NutritionBreakdown]` to daily and
period summaries, populated from the existing confidence aggregate rows. Keep
the existing count-only `confidence_distribution` for consumers that only need
counts. Assert both representations agree on meal counts. Do not add goals,
remaining values, percentages, or averages for the five new nutrients.

Extend `MealService._daily_totals()` accumulators; coalesce each nullable meal value with `Decimal("0.0")` or `0`.

- [ ] **Step 4: Run tests and verify GREEN**

Run the Step 2 command. Expected: all selected tests pass with missing estimates contributing zero and deleted meals excluded.

- [ ] **Step 5: Commit aggregates**

```bash
git add src/calorie_tracker/ports/repository.py src/calorie_tracker/adapters/sqlite_repository.py src/calorie_tracker/application/meals.py src/calorie_tracker/application/summaries.py tests/application/test_log_meal.py tests/application/test_summaries.py
git commit -m "feat: summarize V2 nutrients"
```

---

### Task 5: Expose V2 nutrients through CLI tables and exports

**Files:**
- Modify: `src/calorie_tracker/interfaces/output.py:20-70`
- Modify: `src/calorie_tracker/application/exports.py:10-145`
- Test: `tests/interfaces/test_cli_meals.py`
- Test: `tests/interfaces/test_cli_reporting.py`
- Test: `tests/application/test_exports.py`

**Interfaces:**
- Consumes: domain, request, and summary fields from Tasks 2-4.
- Produces: expanded JSON/CSV output and visible table columns. Task 2 already keeps the MCP `log_meal` signature and schema synchronized with `LogMealRequest`.

- [ ] **Step 1: Write failing interface and export tests**

For CSV export, assert the header contains this order after protein:

```python
[
    "estimated_total_carbohydrate_g",
    "estimated_total_fat_g",
    "estimated_total_fiber_g",
    "estimated_total_sugar_g",
    "estimated_total_sodium_mg",
]
```

Assert a null estimate renders as an empty CSV cell and JSON exports render it as `null`. Extend CLI table assertions so meal lists and daily summary rows contain `CARBS_G`, `FAT_G`, `FIBER_G`, `SUGAR_G`, and `SODIUM_MG` headers.

- [ ] **Step 2: Run tests and verify RED**

```bash
.venv/bin/python -m pytest tests/interfaces/test_cli_meals.py tests/interfaces/test_cli_reporting.py tests/application/test_exports.py -q
```

Expected: CSV headers and table headers omit the new fields. MCP discovery already exposes the optional nutrient properties from Task 2.

- [ ] **Step 3: Implement interface exposure**

CLI JSON create/update already use the expanded Pydantic contracts from Task 2.

Add the five external names to `CSV_COLUMNS`. Render `""` for null values, `str(decimal)` for known gram values, and the integer for known sodium. Add the same fields to meal-list and summary table row/header tuples.

- [ ] **Step 4: Run tests and verify GREEN**

Run the Step 2 command. Expected: all selected CLI/export tests pass.

- [ ] **Step 5: Commit interfaces and exports**

```bash
git add src/calorie_tracker/interfaces/output.py src/calorie_tracker/application/exports.py tests/interfaces/test_cli_meals.py tests/interfaces/test_cli_reporting.py tests/application/test_exports.py
git commit -m "feat: expose V2 nutrients across interfaces"
```

---

### Task 6: Update release identity, documentation, and full verification

**Files:**
- Modify: `src/calorie_tracker/__init__.py`
- Modify: `pyproject.toml:8-16`
- Modify: `README.md`
- Modify: `tests/release/test_wheel.py`
- Modify: `tests/release/test_fedora_smoke.sh`

**Interfaces:**
- Produces: package version `0.2.0`, shipped V2 schema asset, current README contract, and a fully verified release artifact.

- [ ] **Step 1: Write failing release assertions**

Update wheel tests to require `calorie_tracker/adapters/migrations/002_initial_v2.sql`, reject the old migration asset, and expect doctor schema version 2. Update Fedora smoke assertions to schema version 2 and include at least one new nutrient in the logged meal response.

- [ ] **Step 2: Run focused release tests and verify RED**

```bash
.venv/bin/pytest tests/release/test_wheel.py -q
```

Expected: the built artifact still identifies as `0.1.0` or contains the old migration asset until metadata and build output are refreshed.

- [ ] **Step 3: Update package identity and README**

Set `pyproject.toml` project version and `calorie_tracker.__version__` to `0.2.0`. Update the README meal example with all five fields. Add a V2 section stating:

```text
V2 profile databases are intentionally incompatible with V1. Back up and retain the V1
database, then configure CALORIE_TRACKER_DB to a new path before starting V2. V2 never
migrates, resets, or overwrites a V1 database.
```

Document that all five estimates are optional, missing summary values count as zero, gram values use one decimal place, sodium uses whole milligrams, and meal items remain calorie/protein-only.

- [ ] **Step 4: Run formatting and static checks**

```bash
.venv/bin/ruff check src tests
.venv/bin/mypy
```

Expected: both commands exit 0 with no diagnostics. Fix only errors caused or exposed by V2; preserve existing architecture and strict typing.

- [ ] **Step 5: Run the full test suite**

```bash
.venv/bin/pytest
```

Expected: all tests pass with no warnings or tracebacks.

- [ ] **Step 6: Build fresh artifacts and run release checks**

Remove only generated artifacts, rebuild, and rerun release tests:

```bash
rm -rf build dist src/calorie_tracker_mcp.egg-info
.venv/bin/python -m build --no-isolation
.venv/bin/pytest tests/release/test_wheel.py tests/release/test_install_scripts.py -q
bash tests/release/test_fedora_smoke.sh
```

Expected: sdist and wheel names contain `0.2.0`; wheel tests, installer tests, and Fedora smoke test pass.

- [ ] **Step 7: Review compatibility evidence**

Run:

```bash
git diff --check
git status --short
```

Confirm the diff contains no V1-to-V2 `ALTER TABLE`, data copy, deletion, or reset path; `002_initial_v2.sql` is the only packaged initial schema; and all five nutrients appear in model, contract, storage, summary, MCP, CSV, and documentation paths.

- [ ] **Step 8: Commit release completion**

```bash
git add README.md pyproject.toml src/calorie_tracker/__init__.py tests/release/test_wheel.py tests/release/test_fedora_smoke.sh
git commit -m "release: prepare calorie tracker 0.2.0"
```
