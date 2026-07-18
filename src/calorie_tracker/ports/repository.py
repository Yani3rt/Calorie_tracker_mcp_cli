from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Protocol

from calorie_tracker.domain.errors import ValidationError
from calorie_tracker.domain.models import (
    Confidence,
    Goal,
    Meal,
    MealDraft,
    MealPatch,
    MealType,
    RevisionAction,
)


@dataclass(frozen=True, slots=True)
class MealFilter:
    start_date: date | None = None
    end_date: date | None = None
    meal_type: MealType | None = None
    confidence: Confidence | None = None
    search: str | None = None
    include_deleted: bool = False
    limit: int = 50
    cursor: str | None = None

    def __post_init__(self) -> None:
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.start_date > self.end_date
        ):
            raise ValidationError("Start date must not be after end date.")
        if self.meal_type is not None and not isinstance(self.meal_type, MealType):
            raise ValidationError("Meal type is invalid.")
        if self.confidence is not None and not isinstance(self.confidence, Confidence):
            raise ValidationError("Confidence is invalid.")
        if not isinstance(self.include_deleted, bool):
            raise ValidationError("include_deleted must be a boolean.")
        if type(self.limit) is not int or not 1 <= self.limit <= 200:
            raise ValidationError("Limit must be between 1 and 200.")
        if self.search is not None:
            if not isinstance(self.search, str):
                raise ValidationError("Search must be a string or null.")
            object.__setattr__(self, "search", self.search.strip() or None)
        if self.cursor is not None and (
            not isinstance(self.cursor, str) or not self.cursor.strip()
        ):
            raise ValidationError("Cursor is invalid.")


@dataclass(frozen=True, slots=True)
class Page[T]:
    items: tuple[T, ...]
    total: int
    limit: int
    next_cursor: str | None
    offset: int = 0


@dataclass(frozen=True, slots=True)
class RevisionRecord:
    meal_id: str
    revision: int
    action: RevisionAction
    changed_at: datetime
    snapshot: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class Profile:
    timezone: str


@dataclass(frozen=True, slots=True)
class AggregateRow:
    local_date: date
    category: str | None
    meal_count: int
    total_calories: int
    total_protein_mg: int
    total_carbohydrate_mg: int
    total_fat_mg: int
    total_fiber_mg: int
    total_sugar_mg: int
    total_sodium_mg: int


@dataclass(frozen=True, slots=True)
class SummaryAggregateRows:
    daily: tuple[AggregateRow, ...]
    meal_types: tuple[AggregateRow, ...]
    confidences: tuple[AggregateRow, ...]


@dataclass(frozen=True, slots=True)
class MealWriteResult:
    meal: Meal
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DatabaseDiagnostics:
    database_path: Path
    database_mode: int
    sqlite_version: str
    schema_version: int
    migration_count: int
    meal_count: int
    active_meal_count: int
    goal_count: int
    integrity_status: str
    timezone: str
    timezone_valid: bool
    json_supported: bool
    strict_tables_supported: bool
    backup_supported: bool
    database_writable: bool


class Repository(Protocol):
    def read_snapshot(self) -> AbstractContextManager[None]: ...

    def assert_export_destination_safe(
        self, output_path: Path, parent_descriptor: int, leaf_name: str
    ) -> None: ...

    def assert_export_descriptor_safe(self, descriptor: int) -> None: ...

    def profile(self) -> Profile: ...

    def set_timezone(self, timezone: str) -> Profile: ...

    def add_goal(self, goal: Goal) -> Goal: ...

    def goal_for_date(self, on_date: date) -> Goal | None: ...

    def list_goal_history(self) -> tuple[Goal, ...]: ...

    def summary_aggregates(self, start_date: date, end_date: date) -> SummaryAggregateRows: ...

    def diagnostics(self) -> DatabaseDiagnostics: ...

    def backup_database(self, output_path: Path, *, overwrite: bool) -> str: ...

    def create_meal_mutation(
        self, draft: MealDraft, *, idempotency_key: str
    ) -> tuple[MealWriteResult, bool]: ...

    def create_meal(self, draft: MealDraft, *, idempotency_key: str) -> tuple[Meal, bool]: ...

    def get_meal(self, meal_id: str, *, include_deleted: bool = False) -> Meal: ...

    def list_meals(self, filters: MealFilter) -> Page[Meal]: ...

    def update_meal_mutation(
        self, meal_id: str, expected_revision: int, patch: MealPatch
    ) -> MealWriteResult: ...

    def update_meal(self, meal_id: str, expected_revision: int, patch: MealPatch) -> Meal: ...

    def delete_meal(self, meal_id: str, expected_revision: int) -> Meal: ...

    def restore_meal(self, meal_id: str, expected_revision: int) -> Meal: ...

    def get_history(
        self, meal_id: str, *, include_snapshots: bool = False
    ) -> tuple[RevisionRecord, ...]: ...
