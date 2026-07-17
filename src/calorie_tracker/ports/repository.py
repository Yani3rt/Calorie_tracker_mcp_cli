from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from calorie_tracker.domain.errors import ValidationError
from calorie_tracker.domain.models import (
    Confidence,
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


class Repository(Protocol):
    def profile(self) -> Profile: ...

    def set_timezone(self, timezone: str) -> Profile: ...

    def create_meal(
        self, draft: MealDraft, *, idempotency_key: str
    ) -> tuple[Meal, bool]: ...

    def get_meal(self, meal_id: str, *, include_deleted: bool = False) -> Meal: ...

    def list_meals(self, filters: MealFilter) -> Page[Meal]: ...

    def update_meal(
        self, meal_id: str, expected_revision: int, patch: MealPatch
    ) -> Meal: ...

    def delete_meal(self, meal_id: str, expected_revision: int) -> Meal: ...

    def restore_meal(self, meal_id: str, expected_revision: int) -> Meal: ...

    def get_history(
        self, meal_id: str, *, include_snapshots: bool = False
    ) -> tuple[RevisionRecord, ...]: ...
