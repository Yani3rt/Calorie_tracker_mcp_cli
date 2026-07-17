# Calorie Tracker MCP and CLI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a local Python calorie tracker with a `stdio` MCP server and JSON-first CLI backed by a profile-specific SQLite database.

**Architecture:** MCP and CLI are thin interfaces over shared application services and pure domain types. A repository protocol isolates SQLite, where transactions enforce idempotent meal creation, optimistic revisions, soft deletion, goal history, and deterministic summaries.

**Tech Stack:** Python 3.12+, official MCP Python SDK v1, Pydantic v2 for interface schemas, standard-library `sqlite3`/`argparse`/`zoneinfo`, pytest, Ruff, mypy, and Python wheel packaging.

## Global Constraints

- Before installing production dependencies, obtain explicit user confirmation for `mcp>=1.27,<2` and `pydantic>=2.11,<3`.
- Use Python 3.12 or newer and support Fedora Linux.
- MCP transport is local `stdio` only; never write diagnostics to MCP `stdout`.
- Each agent profile owns a separate database; do not add users, authentication, or `user_id` fields.
- The external agent supplies calorie/protein estimates; do not add nutrition providers, network calls, prompts, or estimation logic.
- CLI output is JSON by default and table output is optional.
- Meal creation requires an idempotency key and writes immediately without a confirmation flag.
- Meal totals are authoritative; item totals only generate audit differences and warnings.
- Updates preserve revisions; deletes are soft and restorable.
- Use parameterized SQL, `PRAGMA foreign_keys=ON`, WAL, and a 5000 ms busy timeout.
- Do not add water, weight, carbs, fat, exercise, barcode/photo analysis, HTTP transport, telemetry, or a UI.
- Follow TDD: each behavior begins with a failing test and each task ends with a focused commit.

---

## File Map

```text
pyproject.toml                         Package metadata, dependencies, scripts, tooling
src/calorie_tracker/__init__.py        Package version
src/calorie_tracker/config.py          XDG/env/CLI configuration resolution
src/calorie_tracker/domain/errors.py   Stable domain/application errors
src/calorie_tracker/domain/models.py   Pure meal, item, goal, revision, and filter types
src/calorie_tracker/domain/time.py     Fixed-profile timezone normalization and DST checks
src/calorie_tracker/domain/fingerprint.py Canonical JSON and SHA-256 request fingerprints
src/calorie_tracker/domain/calculations.py Item diffs, warnings, and summary arithmetic
src/calorie_tracker/application/results.py Shared JSON result/error envelopes
src/calorie_tracker/application/meals.py Meal use cases
src/calorie_tracker/application/goals.py Goal use cases
src/calorie_tracker/application/summaries.py Summary use cases
src/calorie_tracker/application/exports.py JSON/CSV export use cases
src/calorie_tracker/application/admin.py Profile, doctor, migration, and backup use cases
src/calorie_tracker/ports/repository.py Repository protocol and query dataclasses
src/calorie_tracker/adapters/migrations/001_initial.sql Initial strict SQLite schema
src/calorie_tracker/adapters/sqlite_repository.py SQLite transactions and row mapping
src/calorie_tracker/interfaces/contracts.py Pydantic request contracts shared by CLI/MCP
src/calorie_tracker/interfaces/output.py JSON/table rendering and exit-code mapping
src/calorie_tracker/interfaces/cli.py argparse command tree and dispatch
src/calorie_tracker/interfaces/mcp_server.py FastMCP tool registration and stdio entry
scripts/install-fedora.sh              Isolated venv installation
scripts/uninstall-fedora.sh            Remove runtime while preserving data by default
docs/examples/mcp-config.json          Per-agent MCP configuration example
tests/                                 Unit, repository, CLI, MCP, concurrency, and release tests
```

---

### Task 1: Bootstrap the Python package and shared configuration contract

**Files:**
- Create: `pyproject.toml`
- Create: `src/calorie_tracker/__init__.py`
- Create: `src/calorie_tracker/config.py`
- Create: `src/calorie_tracker/domain/errors.py`
- Create: `src/calorie_tracker/application/results.py`
- Create: `tests/test_config.py`
- Create: `tests/test_results.py`

**Interfaces:**
- Produces: `Settings.resolve(db_override: Path | None = None) -> Settings`
- Produces: `CalorieTrackerError(code, message, details)` and typed subclasses
- Produces: `success(data, warnings=()) -> dict` and `failure(error) -> dict`

- [ ] **Step 1: Ask for dependency confirmation, then create package metadata**

Ask the user to approve the two production dependencies named in Global Constraints. After approval, create `pyproject.toml` with these exact sections:

```toml
[build-system]
requires = ["setuptools>=75", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "calorie-tracker-mcp"
version = "0.1.0"
description = "Local calorie tracker MCP server and JSON-first CLI"
requires-python = ">=3.12"
dependencies = [
  "mcp>=1.27,<2",
  "pydantic>=2.11,<3",
]

[project.optional-dependencies]
dev = [
  "build>=1.2,<2",
  "mypy>=1.15,<2",
  "pytest>=8.3,<9",
  "pytest-cov>=6,<7",
  "ruff>=0.11,<1",
]

[project.scripts]
calorie-tracker = "calorie_tracker.interfaces.cli:main"
calorie-tracker-mcp = "calorie_tracker.interfaces.mcp_server:main"

[tool.setuptools.packages.find]
where = ["src"]

[tool.setuptools.package-data]
calorie_tracker = ["adapters/migrations/*.sql"]

[tool.pytest.ini_options]
addopts = "-q --strict-markers"
testpaths = ["tests"]

[tool.ruff]
line-length = 100
target-version = "py312"

[tool.ruff.lint]
select = ["E", "F", "I", "UP", "B", "SIM"]

[tool.mypy]
python_version = "3.12"
strict = true
packages = ["calorie_tracker"]
```

Create `src/calorie_tracker/__init__.py` with:

```python
"""Local calorie tracker MCP server and CLI."""

__version__ = "0.1.0"
```

- [ ] **Step 2: Create the environment and verify the empty package**

Run:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -c 'import calorie_tracker; print(calorie_tracker.__version__)'
```

Expected: the last command prints `0.1.0`.

- [ ] **Step 3: Write failing configuration and result-envelope tests**

Create `tests/test_config.py`:

```python
from pathlib import Path

from calorie_tracker.config import Settings


def test_db_override_wins_over_environment(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CALORIE_TRACKER_DB", str(tmp_path / "env.db"))
    settings = Settings.resolve(tmp_path / "flag.db")
    assert settings.db_path == (tmp_path / "flag.db").resolve()


def test_xdg_default_and_timezone(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("CALORIE_TRACKER_DB", raising=False)
    monkeypatch.delenv("CALORIE_TRACKER_TIMEZONE", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    settings = Settings.resolve()
    assert settings.db_path == tmp_path / "calorie-tracker" / "calories.db"
    assert settings.initial_timezone == "UTC"
```

Create `tests/test_results.py`:

```python
from calorie_tracker.application.results import failure, success
from calorie_tracker.domain.errors import RevisionConflict


def test_success_envelope_is_stable() -> None:
    assert success({"id": "meal-1"}, ["warning"]) == {
        "ok": True,
        "data": {"id": "meal-1"},
        "warnings": ["warning"],
        "meta": {"schema_version": 1},
    }


def test_failure_envelope_is_stable() -> None:
    error = RevisionConflict(expected=2, current=3)
    assert failure(error)["error"] == {
        "code": "revision_conflict",
        "message": "Meal has changed since revision 2.",
        "details": {"expected_revision": 2, "current_revision": 3},
    }
```

- [ ] **Step 4: Run the tests and verify they fail for missing modules**

Run: `.venv/bin/pytest tests/test_config.py tests/test_results.py -q`

Expected: collection errors naming `calorie_tracker.config` and `calorie_tracker.application.results`.

- [ ] **Step 5: Implement configuration, errors, and result envelopes**

Implement `Settings` as a frozen dataclass. Resolve `--db`, then the environment, then XDG; call `Path.expanduser().resolve()`. Define error subclasses with stable codes for validation, not-found, revision, idempotency, configuration, and storage failures. Implement `success`/`failure` exactly as asserted above, copying details so callers cannot mutate error state.

Use this implementation for `config.py`:

```python
from dataclasses import dataclass
import os
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Settings:
    db_path: Path
    initial_timezone: str

    @classmethod
    def resolve(cls, db_override: Path | None = None) -> "Settings":
        if db_override is not None:
            db_path = db_override
        elif raw_db := os.getenv("CALORIE_TRACKER_DB"):
            db_path = Path(raw_db)
        else:
            default_xdg = Path.home() / ".local" / "share"
            xdg = Path(os.getenv("XDG_DATA_HOME", default_xdg))
            db_path = xdg / "calorie-tracker" / "calories.db"
        return cls(
            db_path=db_path.expanduser().resolve(),
            initial_timezone=os.getenv("CALORIE_TRACKER_TIMEZONE", "UTC"),
        )
```

Use this base and subclass implementation for `domain/errors.py`:

```python
from collections.abc import Mapping


class CalorieTrackerError(Exception):
    def __init__(self, code: str, message: str, details: Mapping[str, object] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


class ValidationError(CalorieTrackerError):
    def __init__(self, message: str, details: Mapping[str, object] | None = None) -> None:
        super().__init__("validation_error", message, details)


class NotFoundError(CalorieTrackerError):
    def __init__(self, resource: str, resource_id: str) -> None:
        super().__init__("not_found", f"{resource} not found.", {"id": resource_id})


class RevisionConflict(CalorieTrackerError):
    def __init__(self, expected: int, current: int) -> None:
        super().__init__(
            "revision_conflict",
            f"Meal has changed since revision {expected}.",
            {"expected_revision": expected, "current_revision": current},
        )


class IdempotencyConflict(CalorieTrackerError):
    def __init__(self, key: str) -> None:
        super().__init__(
            "idempotency_conflict",
            "Idempotency key was already used with different meal data.",
            {"idempotency_key": key},
        )


class ConfigurationError(CalorieTrackerError):
    def __init__(self, message: str) -> None:
        super().__init__("configuration_error", message)


class StorageError(CalorieTrackerError):
    def __init__(self, message: str = "Storage operation failed.") -> None:
        super().__init__("storage_error", message)
```

Use these functions for `application/results.py`:

```python
from collections.abc import Iterable, Mapping
from typing import Any

from calorie_tracker.domain.errors import CalorieTrackerError


def success(data: Mapping[str, Any], warnings: Iterable[str] = ()) -> dict[str, Any]:
    return {
        "ok": True,
        "data": dict(data),
        "warnings": list(warnings),
        "meta": {"schema_version": 1},
    }


def failure(error: CalorieTrackerError) -> dict[str, Any]:
    return {
        "ok": False,
        "error": {
            "code": error.code,
            "message": error.message,
            "details": dict(error.details),
        },
        "meta": {"schema_version": 1},
    }
```

- [ ] **Step 6: Verify quality and commit**

Run:

```bash
.venv/bin/pytest tests/test_config.py tests/test_results.py -q
.venv/bin/ruff check src tests
.venv/bin/mypy src
```

Expected: all commands exit 0; pytest reports 4 passed.

Commit:

```bash
git add pyproject.toml src tests/test_config.py tests/test_results.py
git commit -m "chore: bootstrap calorie tracker package"
```

---

### Task 2: Implement pure domain models, time normalization, and fingerprints

**Files:**
- Create: `src/calorie_tracker/domain/models.py`
- Create: `src/calorie_tracker/domain/time.py`
- Create: `src/calorie_tracker/domain/fingerprint.py`
- Create: `src/calorie_tracker/domain/calculations.py`
- Create: `tests/domain/test_models.py`
- Create: `tests/domain/test_time.py`
- Create: `tests/domain/test_fingerprint.py`
- Create: `tests/domain/test_calculations.py`

**Interfaces:**
- Produces: `MealType`, `Confidence`, `RevisionAction`
- Produces: `MealItemDraft`, `MealDraft`, `MealItem`, `Meal`, `Goal`, `MealTime`
- Produces: `normalize_meal_time(local_date, local_time, timezone, now=None) -> TimeResult`
- Produces: `creation_fingerprint(MealDraft, idempotency_key) -> str`
- Produces: `item_audit(meal) -> ItemAudit`

- [ ] **Step 1: Write failing enum and nutrition-validation tests**

Test that blank names/raw text, negative calories/protein, invalid enum values, and empty idempotency keys fail with `ValidationError`. Test valid decimals are quantized to one decimal place and calories remain integers.

Use these constructors in tests:

```python
item = MealItemDraft(
    name="Chicken breast",
    quantity="200 g",
    estimated_calories=330,
    estimated_protein_g=Decimal("62.0"),
    confidence=Confidence.HIGH,
    notes=None,
)
draft = MealDraft(
    local_date=date(2026, 7, 17),
    local_time=time(12, 30),
    meal_type=MealType.LUNCH,
    meal_label="Post-workout lunch",
    items=(item,),
    estimated_total_calories=380,
    estimated_total_protein_g=Decimal("64.0"),
    confidence=Confidence.MEDIUM,
    raw_text="Chicken breast with sauce",
    notes="Sauce included in meal total",
)
```

- [ ] **Step 2: Write failing timezone tests including DST boundaries**

Cover these exact cases:

```python
def test_date_without_time_keeps_utc_unknown() -> None:
    result = normalize_meal_time(date(2026, 7, 10), None, "America/New_York")
    assert result.value.local_date == date(2026, 7, 10)
    assert result.value.local_time is None
    assert result.value.occurred_at_utc is None


def test_nonexistent_dst_time_is_rejected() -> None:
    with pytest.raises(ValidationError, match="does not exist"):
        normalize_meal_time(date(2026, 3, 8), time(2, 30), "America/New_York")


def test_ambiguous_dst_time_is_preserved_with_warning() -> None:
    result = normalize_meal_time(date(2026, 11, 1), time(1, 30), "America/New_York")
    assert result.value.occurred_at_utc is None
    assert result.warnings == ("Local time is ambiguous because of daylight saving time.",)
```

- [ ] **Step 3: Write failing fingerprint and item-audit tests**

Assert reordered dictionary keys yield the same SHA-256 fingerprint, changed nutrition yields a different fingerprint, and a meal with 380 kcal versus a 330 kcal item subtotal reports a +50 kcal unallocated difference and a material-difference warning.

- [ ] **Step 4: Run focused tests and verify failure**

Run: `.venv/bin/pytest tests/domain -q`

Expected: collection fails because the new domain modules are absent.

- [ ] **Step 5: Implement immutable domain types**

Use `StrEnum`, frozen slotted dataclasses, and `Decimal`. Keep serialization explicit with `to_dict()` methods that output protein as JSON numbers through a shared `decimal_to_json_number()` helper. Define `MealTime` with local date, optional local time, timezone string, and optional aware UTC datetime.

Required meal shape:

```python
@dataclass(frozen=True, slots=True)
class Meal:
    id: str
    idempotency_key: str
    local_date: date
    local_time: time | None
    occurred_at_utc: datetime | None
    timezone: str
    meal_type: MealType
    meal_label: str | None
    items: tuple[MealItem, ...]
    estimated_total_calories: int
    estimated_total_protein_g: Decimal
    confidence: Confidence
    raw_text: str
    notes: str | None
    revision: int
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None
```

- [ ] **Step 6: Implement robust local-time resolution**

For both `fold=0` and `fold=1`, convert the candidate local datetime to UTC and back. No valid round-trip means nonexistent time. Two valid candidates with different offsets means ambiguous time. Identical offsets are unambiguous. If both date and time are omitted, use `now` in the configured zone; reject time without date.

- [ ] **Step 7: Implement canonical fingerprints and audit calculations**

Serialize a creation payload with sorted keys and separators `(",", ":")`; normalize `Decimal` to fixed strings without exponent notation; hash UTF-8 bytes with SHA-256. Define a material warning threshold of either 50 calories or 5.0 protein grams, while always returning exact differences.

- [ ] **Step 8: Verify and commit**

Run:

```bash
.venv/bin/pytest tests/domain -q
.venv/bin/ruff check src tests
.venv/bin/mypy src
```

Expected: all commands pass.

Commit:

```bash
git add src/calorie_tracker/domain tests/domain
git commit -m "feat: add calorie tracker domain model"
```

---

### Task 3: Create the strict SQLite schema and repository foundation

**Files:**
- Create: `src/calorie_tracker/ports/repository.py`
- Create: `src/calorie_tracker/adapters/migrations/001_initial.sql`
- Create: `src/calorie_tracker/adapters/sqlite_repository.py`
- Create: `tests/adapters/test_migrations.py`
- Create: `tests/adapters/test_sqlite_pragmas.py`
- Create: `tests/adapters/test_profile.py`

**Interfaces:**
- Consumes: domain dataclasses from Task 2
- Produces: `MealFilter`, `Page[T]`, `RevisionRecord`, `Repository` protocol
- Produces: `SQLiteRepository.open(settings)`, `.initialize()`, `.profile()`, `.set_timezone()`

- [ ] **Step 1: Write failing migration and pragma tests**

Create a temporary repository, call `initialize()`, and assert:

```python
assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
assert repository.profile().timezone == "America/New_York"
```

Also call `initialize()` twice and assert one `schema_migrations` row exists.

- [ ] **Step 2: Run tests and verify missing repository failure**

Run: `.venv/bin/pytest tests/adapters/test_migrations.py tests/adapters/test_sqlite_pragmas.py -q`

Expected: collection errors for `calorie_tracker.adapters.sqlite_repository`.

- [ ] **Step 3: Create the initial strict schema**

The migration must create these tables in one transaction:

```sql
CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
) STRICT;

CREATE TABLE profile_settings (
    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    timezone TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE meals (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    request_fingerprint TEXT NOT NULL,
    local_date TEXT NOT NULL,
    local_time TEXT,
    occurred_at_utc TEXT,
    timezone TEXT NOT NULL,
    meal_type TEXT NOT NULL CHECK (meal_type IN ('breakfast','lunch','dinner','snack','other')),
    meal_label TEXT,
    estimated_total_calories INTEGER NOT NULL CHECK (estimated_total_calories >= 0),
    estimated_total_protein_mg INTEGER NOT NULL CHECK (estimated_total_protein_mg >= 0),
    confidence TEXT NOT NULL CHECK (confidence IN ('low','medium','high')),
    raw_text TEXT NOT NULL CHECK (length(trim(raw_text)) > 0),
    notes TEXT,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
) STRICT;

CREATE TABLE meal_items (
    id TEXT PRIMARY KEY,
    meal_id TEXT NOT NULL REFERENCES meals(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 0),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    quantity TEXT NOT NULL CHECK (length(trim(quantity)) > 0),
    estimated_calories INTEGER NOT NULL CHECK (estimated_calories >= 0),
    estimated_protein_mg INTEGER NOT NULL CHECK (estimated_protein_mg >= 0),
    confidence TEXT NOT NULL CHECK (confidence IN ('low','medium','high')),
    notes TEXT,
    UNIQUE (meal_id, position)
) STRICT;

CREATE TABLE meal_revisions (
    meal_id TEXT NOT NULL REFERENCES meals(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    action TEXT NOT NULL CHECK (action IN ('created','updated','deleted','restored')),
    snapshot_json TEXT NOT NULL CHECK (json_valid(snapshot_json)),
    changed_at TEXT NOT NULL,
    PRIMARY KEY (meal_id, revision)
) STRICT;

CREATE TABLE goal_history (
    effective_from_date TEXT PRIMARY KEY,
    daily_calorie_target INTEGER NOT NULL CHECK (daily_calorie_target > 0),
    daily_protein_target_mg INTEGER NOT NULL CHECK (daily_protein_target_mg > 0),
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX idx_meals_active_date ON meals(deleted_at, local_date);
CREATE INDEX idx_meals_type_date ON meals(meal_type, local_date);
CREATE INDEX idx_revisions_meal ON meal_revisions(meal_id, revision DESC);
```

Set `PRAGMA user_version = 1` only after the migration succeeds.

- [ ] **Step 4: Implement connection and migration lifecycle**

`SQLiteRepository.open()` creates the parent directory with mode `0700`, opens the database with `isolation_level=None`, sets row factory to `sqlite3.Row`, enables pragmas, and initializes migrations. Convert `sqlite3.Error` to `StorageError` at the adapter boundary. Do not include SQL or meal content in error messages.

- [ ] **Step 5: Implement profile access and timezone updates**

Validate timezones with `ZoneInfo`. Insert the singleton profile on first initialization using `initial_timezone`. `set_timezone()` updates only the singleton row and never rewrites historical meals.

- [ ] **Step 6: Verify permissions, schema, quality, and commit**

Run:

```bash
.venv/bin/pytest tests/adapters/test_migrations.py tests/adapters/test_sqlite_pragmas.py tests/adapters/test_profile.py -q
.venv/bin/ruff check src tests
.venv/bin/mypy src
```

Expected: all pass; database parent mode is `0700` and a newly created database is `0600` on Linux.

Commit:

```bash
git add src/calorie_tracker/ports src/calorie_tracker/adapters tests/adapters
git commit -m "feat: add SQLite repository foundation"
```

---

### Task 4: Implement transactional meal creation and query use cases

**Files:**
- Create: `src/calorie_tracker/application/meals.py`
- Modify: `src/calorie_tracker/ports/repository.py`
- Modify: `src/calorie_tracker/adapters/sqlite_repository.py`
- Create: `tests/application/test_log_meal.py`
- Create: `tests/application/test_query_meals.py`
- Create: `tests/adapters/test_meal_persistence.py`

**Interfaces:**
- Produces: `MealService.log_meal(idempotency_key, draft) -> LogMealResult`
- Produces: `MealService.get_meal(meal_id, include_deleted=False) -> Meal`
- Produces: `MealService.list_meals(MealFilter) -> Page[Meal]`
- Repository create returns `(meal: Meal, replayed: bool)`

Define `LogMealResult` in `application/meals.py` as:

```python
@dataclass(frozen=True, slots=True)
class LogMealResult:
    meal: Meal
    audit: ItemAudit
    daily_totals: NutritionTotals
    replayed: bool
    warnings: tuple[str, ...]
```

- [ ] **Step 1: Write failing idempotency tests**

Test three transactions:

1. A new key creates revision 1 and one revision snapshot.
2. The same key and fingerprint returns the original meal with warning `Idempotent replay returned the existing meal.` and does not create rows.
3. The same key with a changed calorie value raises `IdempotencyConflict`.

Also assert a failed item insert rolls back the meal and revision.

- [ ] **Step 2: Write failing date, filter, and pagination tests**

Seed breakfast, lunch, and deleted dinner records across three dates. Verify inclusive date filtering, meal type, confidence, case-insensitive raw-text/label/item-name search, deleted-state behavior, chronological ordering, a default limit of 50, a maximum of 200, and opaque cursor continuation without duplicates.

- [ ] **Step 3: Run focused tests and verify failure**

Run: `.venv/bin/pytest tests/application/test_log_meal.py tests/application/test_query_meals.py -q`

Expected: failures because `MealService` and repository meal methods do not exist.

- [ ] **Step 4: Implement transactional creation**

Inside `BEGIN IMMEDIATE`:

1. Query by idempotency key.
2. If found, compare fingerprint and return or raise conflict.
3. Insert UUID meal and ordered UUID items.
4. Map the inserted rows to a domain `Meal`.
5. Store canonical `meal.to_dict()` as revision 1 with action `created`.
6. Commit and calculate `ItemAudit` outside the transaction.

Store protein as integer milligrams (`Decimal grams * 1000`) and convert back to quantized `Decimal` in row mappers.

- [ ] **Step 5: Implement safe list filters and cursor pagination**

Build SQL from a fixed allowlist of clauses; parameterize every value. Use `(local_date, COALESCE(local_time,''), created_at, id)` as the cursor tuple, encode canonical JSON with URL-safe base64, and reject malformed cursors with `ValidationError`.

- [ ] **Step 6: Verify and commit**

Run:

```bash
.venv/bin/pytest tests/application/test_log_meal.py tests/application/test_query_meals.py tests/adapters/test_meal_persistence.py -q
.venv/bin/ruff check src tests
.venv/bin/mypy src
```

Expected: all pass.

Commit:

```bash
git add src/calorie_tracker/application/meals.py src/calorie_tracker/ports src/calorie_tracker/adapters tests/application tests/adapters
git commit -m "feat: add idempotent meal logging and queries"
```

---

### Task 5: Add revisions, updates, soft deletion, restoration, and history

**Files:**
- Modify: `src/calorie_tracker/domain/models.py`
- Modify: `src/calorie_tracker/application/meals.py`
- Modify: `src/calorie_tracker/ports/repository.py`
- Modify: `src/calorie_tracker/adapters/sqlite_repository.py`
- Create: `tests/application/test_meal_mutations.py`
- Create: `tests/adapters/test_meal_history.py`

**Interfaces:**
- Produces: `MealPatch` with explicit `UNSET` sentinel fields
- Produces: `MealService.update_meal(meal_id, expected_revision, patch) -> Meal`
- Produces: `delete_meal`, `restore_meal`, and `get_history`

- [ ] **Step 1: Write failing optimistic-locking and patch tests**

Assert that:

- A patch with `expected_revision=1` produces revision 2.
- Repeating it with expected revision 1 raises `RevisionConflict(expected=1, current=2)`.
- Omitting `items` preserves them.
- Supplying `items=[]` removes them.
- Every revision snapshot contains the complete post-mutation meal.

- [ ] **Step 2: Write failing deletion, restoration, and history tests**

Assert delete creates revision 3 and hides the meal from normal reads/summaries; restore creates revision 4, clears `deleted_at`, and makes it visible. Deleting an already deleted meal and restoring an active meal return validation errors. History defaults to metadata and optionally parses snapshots.

- [ ] **Step 3: Run focused tests and verify failure**

Run: `.venv/bin/pytest tests/application/test_meal_mutations.py tests/adapters/test_meal_history.py -q`

Expected: failures for missing mutation methods.

- [ ] **Step 4: Implement patch semantics and mutation transactions**

Use a private sentinel so omitted values differ from explicit nulls. In one `BEGIN IMMEDIATE` transaction, select the current meal including deleted state, compare revisions, merge and validate the patch, update current rows, replace items only when supplied, increment revision, write the snapshot, and commit.

- [ ] **Step 5: Implement soft delete, restore, and history mapping**

Delete sets `deleted_at` and action `deleted`; restore clears it and uses action `restored`. Preserve original `id`, `idempotency_key`, `created_at`, and creation fingerprint across all mutations.

- [ ] **Step 6: Verify and commit**

Run:

```bash
.venv/bin/pytest tests/application/test_meal_mutations.py tests/adapters/test_meal_history.py -q
.venv/bin/pytest tests -q
.venv/bin/ruff check src tests
.venv/bin/mypy src
```

Expected: full suite passes.

Commit:

```bash
git add src tests/application/test_meal_mutations.py tests/adapters/test_meal_history.py
git commit -m "feat: add recoverable meal revisions"
```

---

### Task 6: Implement goals, summaries, export, profile, doctor, and backup services

**Files:**
- Create: `src/calorie_tracker/application/goals.py`
- Create: `src/calorie_tracker/application/summaries.py`
- Create: `src/calorie_tracker/application/exports.py`
- Create: `src/calorie_tracker/application/admin.py`
- Modify: `src/calorie_tracker/ports/repository.py`
- Modify: `src/calorie_tracker/adapters/sqlite_repository.py`
- Create: `tests/application/test_goals.py`
- Create: `tests/application/test_summaries.py`
- Create: `tests/application/test_exports.py`
- Create: `tests/application/test_admin.py`

**Interfaces:**
- Produces: `GoalService.set_goals`, `.get_goals`, `.history`
- Produces: `SummaryService.get_summary(start_date, end_date) -> PeriodSummary`
- Produces: `ExportService.export_meals(format, filters, output_path, overwrite)`
- Produces: `AdminService.profile`, `.set_timezone`, `.doctor`, `.backup`

- [ ] **Step 1: Write failing effective-goal tests**

Set goals effective July 1 and July 15. Verify July 14 uses the first goal, July 15 uses the second, a date before both reports no goal, and replacing the same effective date is rejected rather than silently overwriting history.

- [ ] **Step 2: Write failing summary tests**

Create meals across three days, including a deleted meal and a day with no meal. Verify totals, per-day goal selection, remaining values, percentages, averages over tracked days, inclusive calendar details, meal-type breakdown, confidence distribution, and exclusion of deleted meals.

- [ ] **Step 3: Write failing export/admin tests**

Verify deterministic JSON and RFC 4180 CSV columns, bounded row limits, parent-directory creation, mode `0600`, overwrite protection, SQLite backup integrity, `doctor` redaction, and timezone changes that do not rewrite historical meal rows.

- [ ] **Step 4: Run focused tests and verify failure**

Run: `.venv/bin/pytest tests/application/test_goals.py tests/application/test_summaries.py tests/application/test_exports.py tests/application/test_admin.py -q`

Expected: collection errors for missing services.

- [ ] **Step 5: Implement services and repository aggregate queries**

Use SQL aggregation for calories, protein milligrams, count, meal type, and confidence. Build the inclusive date sequence in Python so zero-meal days appear. Resolve each day's goal with `effective_from_date <= day ORDER BY effective_from_date DESC LIMIT 1`. Round displayed protein to one decimal place and percentages to one decimal place; never divide by zero.

- [ ] **Step 6: Implement safe export, backup, and diagnostics**

JSON export is an array of canonical meal dictionaries. CSV columns are fixed to ID, local date/time, timezone, meal type/label, totals, confidence, raw text, notes, revision, deletion state, and serialized items. Use `connection.backup()` for snapshots. `doctor` reports only paths, modes, versions, counts, integrity status, timezone validity, and capability checks—not meal text or notes.

- [ ] **Step 7: Verify and commit**

Run:

```bash
.venv/bin/pytest tests/application -q
.venv/bin/pytest tests -q
.venv/bin/ruff check src tests
.venv/bin/mypy src
```

Expected: all pass.

Commit:

```bash
git add src/calorie_tracker/application src/calorie_tracker/ports src/calorie_tracker/adapters tests/application
git commit -m "feat: add goals summaries exports and diagnostics"
```

---

### Task 7: Build the JSON-first CLI with full service parity

**Files:**
- Create: `src/calorie_tracker/interfaces/contracts.py`
- Create: `src/calorie_tracker/interfaces/output.py`
- Create: `src/calorie_tracker/interfaces/cli.py`
- Create: `tests/interfaces/test_cli_contracts.py`
- Create: `tests/interfaces/test_cli_meals.py`
- Create: `tests/interfaces/test_cli_reporting.py`
- Create: `tests/interfaces/test_cli_streams.py`

**Interfaces:**
- Consumes: all application services from Tasks 4-6
- Produces: `main(argv: Sequence[str] | None = None) -> int`
- Produces: console command `calorie-tracker`

- [ ] **Step 1: Write failing JSON-input and output tests**

Use `subprocess.run()` against `.venv/bin/calorie-tracker`. Cover `--input file`, `--input-json`, and `--input -`. Assert default compact JSON, `--pretty`, deterministic exit codes 0/2/3/4/5/6, empty `stderr` on success, and no stack traces on expected errors.

- [ ] **Step 2: Write failing command-parity tests**

Exercise this exact command tree:

```text
doctor
meal add|get|list|update|delete|restore|history
goals set|get|history
summary
export
profile show|set-timezone
db info|migrate|backup
```

Verify `meal add` returns the meal, audit, and daily totals; list filters map to `MealFilter`; mutations require expected revision; summary accepts either `--date` or `--from/--to`; export separates result output format from export file format.

- [ ] **Step 3: Run CLI tests and verify failure**

Run: `.venv/bin/pytest tests/interfaces/test_cli_*.py -q`

Expected: executable/import failures because CLI modules do not exist.

- [ ] **Step 4: Implement shared Pydantic request contracts**

Define strict models with `extra="forbid"` for meal items, log meal, meal patch, goals, filters, summary, and export. Convert models to pure domain values at the interface boundary. Pydantic validation errors map to `validation_error` without including Python tracebacks.

- [ ] **Step 5: Implement argparse and dispatch**

Create one root parser with global `--db`, `--output {json,table}`, and `--pretty`. Register the command tree above. Dispatch through a service container factory that opens one repository, invokes one use case, serializes the shared envelope, and closes the repository in `finally`.

- [ ] **Step 6: Implement deterministic rendering and exit-code mapping**

JSON uses sorted keys only where contract fixtures require canonical output; normal result field order follows the result schema. Table output is supported for meal list, goals, summary, doctor, profile, and DB info. Unsupported table output returns validation error rather than silently switching formats.

- [ ] **Step 7: Verify and commit**

Run:

```bash
.venv/bin/pytest tests/interfaces/test_cli_*.py -q
.venv/bin/ruff check src tests
.venv/bin/mypy src
```

Expected: all CLI tests pass.

Commit:

```bash
git add src/calorie_tracker/interfaces tests/interfaces/test_cli_*.py
git commit -m "feat: add JSON-first calorie tracker CLI"
```

---

### Task 8: Build the protocol-safe MCP stdio server

**Files:**
- Create: `src/calorie_tracker/interfaces/mcp_server.py`
- Create: `tests/interfaces/test_mcp_tools.py`
- Create: `tests/interfaces/test_mcp_contract_parity.py`
- Create: `tests/interfaces/test_mcp_stdio.py`

**Interfaces:**
- Consumes: Pydantic contracts and application services
- Produces: eleven tools from the approved design
- Produces: `main() -> None` and console command `calorie-tracker-mcp`

- [ ] **Step 1: Write failing tool-discovery tests**

Start the server with the official MCP Python client over `StdioServerParameters`. Assert exactly these tools are advertised:

```python
EXPECTED_TOOLS = {
    "log_meal",
    "get_meal",
    "list_meals",
    "update_meal",
    "delete_meal",
    "restore_meal",
    "get_meal_history",
    "set_goals",
    "get_goals",
    "get_summary",
    "export_meals",
}
```

Assert input schemas require idempotency keys for creation and expected revisions for update/delete. Assert annotations identify read-only, destructive, and idempotent behavior.

- [ ] **Step 2: Write failing behavior and CLI-parity tests**

Run the same fixture payloads through MCP and CLI against separate temporary databases, remove transport-only metadata, and assert equal domain `data`, warnings, and error codes for create, idempotent replay, conflict, summary, delete, restore, and export.

- [ ] **Step 3: Write failing protocol-safety test**

Capture the spawned process streams. Complete initialize/list/call/close, then assert every `stdout` frame is valid MCP JSON-RPC and diagnostics appear only on `stderr`. Add a regression fixture that triggers an internal mocked storage error.

- [ ] **Step 4: Run MCP tests and verify failure**

Run: `.venv/bin/pytest tests/interfaces/test_mcp_*.py -q`

Expected: failures because the MCP entry point is absent.

- [ ] **Step 5: Register FastMCP tools as thin adapters**

Create `FastMCP("Calorie Tracker", json_response=True)` with concise instructions stating that the caller supplies estimates and all dates use the configured profile timezone. Each tool validates with the shared request contracts, calls one application service, and returns the shared envelope as structured content. Catch `CalorieTrackerError`; log unexpected exceptions with `logging` to `stderr` and return `storage_error` without internal details.

- [ ] **Step 6: Verify and commit**

Run:

```bash
.venv/bin/pytest tests/interfaces/test_mcp_*.py -q
.venv/bin/pytest tests/interfaces -q
.venv/bin/ruff check src tests
.venv/bin/mypy src
```

Expected: all MCP and interface tests pass.

Commit:

```bash
git add src/calorie_tracker/interfaces/mcp_server.py tests/interfaces/test_mcp_*.py
git commit -m "feat: add calorie tracker MCP server"
```

---

### Task 9: Harden concurrency, migrations, privacy, and full lifecycle behavior

**Files:**
- Create: `tests/system/test_concurrency.py`
- Create: `tests/system/test_lifecycle.py`
- Create: `tests/system/test_privacy.py`
- Create: `tests/system/test_migration_failure.py`
- Modify: implementation files only where these tests expose gaps

**Interfaces:**
- Consumes: finished CLI, MCP, services, and repository
- Produces: verified cross-process safety and privacy invariants

- [ ] **Step 1: Write a two-process concurrency test**

Launch two CLI subprocesses against one database with the same idempotency key and payload. Assert both exit 0, return the same meal ID, and the database contains one meal and one creation revision. Repeat with distinct keys and assert two meals. Hold a `BEGIN IMMEDIATE` lock longer than 5000 ms and assert the second writer exits 6 with `storage_error` rather than a traceback.

- [ ] **Step 2: Write the complete lifecycle test**

From an empty database: run doctor, create a historical meal without time, create a current meal with items, set two effective goals, query daily/range summaries, update, inspect history, delete, confirm summary exclusion, restore, export JSON/CSV, back up, open the backup, and verify identical active meals.

- [ ] **Step 3: Write privacy and migration-failure tests**

Assert directory/database/export/backup modes, logs omit a distinctive secret meal phrase, MCP cannot accept a database path, overwrite requires an explicit flag, and a deliberately failing migration rolls back without increasing `user_version` or inserting `schema_migrations`.

- [ ] **Step 4: Run system tests and fix only demonstrated gaps**

Run: `.venv/bin/pytest tests/system -q`

Expected initially: at least one failure exposing integration timing, permissions, or cleanup behavior. Apply the smallest implementation changes that make the asserted contract pass.

- [ ] **Step 5: Run the complete quality gate and commit**

Run:

```bash
.venv/bin/pytest --cov=calorie_tracker --cov-report=term-missing --cov-fail-under=90
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
.venv/bin/mypy src
```

Expected: all tests pass, coverage is at least 90%, and static checks exit 0.

Commit:

```bash
git add src tests/system
git commit -m "test: harden calorie tracker lifecycle"
```

---

### Task 10: Package and verify the Fedora installation

**Files:**
- Create: `scripts/install-fedora.sh`
- Create: `scripts/uninstall-fedora.sh`
- Create: `docs/examples/mcp-config.json`
- Create: `README.md`
- Create: `tests/release/test_wheel.py`
- Create: `tests/release/test_install_scripts.py`
- Create: `tests/release/test_fedora_smoke.sh`
- Modify: `pyproject.toml` if package-data tests find omissions

**Interfaces:**
- Produces: wheel, isolated venv installation, two executables, examples, and safe removal

- [ ] **Step 1: Write failing wheel and installer tests**

Build a wheel into `dist/`, install it into a temporary venv, and assert both console scripts exist, migrations are packaged, `calorie-tracker doctor` succeeds with a temporary database, and an MCP client can list tools. Assert uninstall removes the venv but leaves the database unless `--delete-data` is supplied.

- [ ] **Step 2: Run release tests and verify failure**

Run: `.venv/bin/pytest tests/release -q`

Expected: failures because scripts and documentation do not exist.

- [ ] **Step 3: Implement the Fedora installer and uninstaller**

`install-fedora.sh` must use `set -euo pipefail`, require `python3 >= 3.12`, create `${XDG_DATA_HOME:-$HOME/.local/share}/calorie-tracker/venv`, install the supplied wheel with that venv's pip, and print executable paths plus a config example. It must not use `sudo` or modify shell startup files.

`uninstall-fedora.sh` removes only the managed venv by default. `--delete-data` separately removes the calorie-tracker data directory after printing the exact path.

- [ ] **Step 4: Write operator documentation and config example**

README sections must cover prerequisites, install, separate agent profiles, MCP config, CLI examples, past dates, idempotency, revisions, goals, summaries, export/backup, upgrades, removal, privacy, and troubleshooting. Use absolute executable paths in the MCP example and explain that each profile needs a unique `CALORIE_TRACKER_DB`.

- [ ] **Step 5: Run local release verification**

Run:

```bash
rm -rf dist build
.venv/bin/python -m build
.venv/bin/pytest tests/release -q
.venv/bin/pytest -q
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
.venv/bin/mypy src
git status --short
```

Expected: wheel and source archive build; every check passes; only intended release files are uncommitted.

- [ ] **Step 6: Run Fedora 44 container smoke verification**

Fedora 44 is the current Fedora release at plan creation. Run:

```bash
podman run --rm -v "$PWD:/src:Z" -w /src fedora:44 bash -lc '
  set -euo pipefail
  dnf install -y python3 python3-pip
  python3 -m venv /tmp/calorie-venv
  /tmp/calorie-venv/bin/pip install dist/*.whl pytest
  export CALORIE_TRACKER_DB=/tmp/calories.db
  export CALORIE_TRACKER_TIMEZONE=America/New_York
  /tmp/calorie-venv/bin/calorie-tracker doctor
  /tmp/calorie-venv/bin/calorie-tracker meal add --input-json '\''{
    "idempotency_key":"fedora-smoke-1",
    "local_date":"2026-07-17",
    "meal_type":"lunch",
    "estimated_total_calories":500,
    "estimated_total_protein_g":35,
    "confidence":"medium",
    "raw_text":"Fedora smoke-test lunch"
  }'\''
  /tmp/calorie-venv/bin/calorie-tracker summary --date 2026-07-17
  /tmp/calorie-venv/bin/python -m pytest tests/interfaces/test_mcp_tools.py -q
'
```

Expected: installation succeeds, doctor returns `ok: true`, the meal and summary commands return `ok: true`, and the MCP tool-discovery test passes without systemd, a database server, or an open port. If the deployment computer is not Fedora 44, repeat this command with its exact supported Fedora image tag before release.

- [ ] **Step 7: Commit the release packaging**

```bash
git add pyproject.toml scripts docs/examples README.md tests/release
git commit -m "docs: add Fedora packaging and operations"
```

---

## Final Verification Checklist

- [ ] Compare every section of `docs/plans/2026-07-17-calorie-tracker-mcp-design.md` with the implemented tasks; record no uncovered requirement.
- [ ] Run `grep -RInE 'TODO|TBD|pass$|NotImplementedError' src tests scripts README.md` and verify there are no implementation placeholders.
- [ ] Run the full test, coverage, Ruff, format, mypy, build, wheel-install, CLI lifecycle, MCP protocol, and Fedora-container gates.
- [ ] Inspect `calorie-tracker-mcp` under a raw subprocess and verify `stdout` contains only MCP protocol frames.
- [ ] Inspect the final dependency tree and confirm no unapproved production dependency was added.
- [ ] Run `git status --short` and verify the worktree is clean after the final commit.
