from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol, TypeVar

from calorie_tracker.domain.models import Meal, MealDraft, MealType, RevisionAction

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class MealFilter:
    start_date: date | None = None
    end_date: date | None = None
    meal_type: MealType | None = None
    include_deleted: bool = False


@dataclass(frozen=True, slots=True)
class Page[T]:
    items: tuple[T, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class RevisionRecord:
    meal_id: str
    revision: int
    action: RevisionAction
    snapshot_json: str
    changed_at: datetime


@dataclass(frozen=True, slots=True)
class Profile:
    timezone: str


class Repository(Protocol):
    def profile(self) -> Profile: ...

    def set_timezone(self, timezone: str) -> Profile: ...

    def create_meal(self, draft: MealDraft, *, idempotency_key: str) -> Meal: ...
