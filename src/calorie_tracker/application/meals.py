from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from calorie_tracker.domain.calculations import ItemAudit, item_audit
from calorie_tracker.domain.models import Meal, MealDraft, MealPatch, decimal_to_json_number
from calorie_tracker.domain.time import normalize_meal_time
from calorie_tracker.ports.repository import MealFilter, Page, Repository, RevisionRecord

_IDEMPOTENT_REPLAY_WARNING = "Idempotent replay returned the existing meal."


@dataclass(frozen=True, slots=True)
class NutritionTotals:
    estimated_total_calories: int
    estimated_total_protein_g: Decimal

    def to_dict(self) -> dict[str, object]:
        return {
            "estimated_total_calories": self.estimated_total_calories,
            "estimated_total_protein_g": decimal_to_json_number(
                self.estimated_total_protein_g
            ),
        }


@dataclass(frozen=True, slots=True)
class LogMealResult:
    meal: Meal
    audit: ItemAudit
    daily_totals: NutritionTotals
    replayed: bool
    warnings: tuple[str, ...]


class MealService:
    def __init__(self, repository: Repository) -> None:
        self._repository = repository

    def log_meal(self, idempotency_key: str, draft: MealDraft) -> LogMealResult:
        time_result = normalize_meal_time(
            draft.local_date,
            draft.local_time,
            self._repository.profile().timezone,
        )
        meal, replayed = self._repository.create_meal(
            draft, idempotency_key=idempotency_key
        )
        audit = item_audit(meal)
        warnings = time_result.warnings + audit.warnings
        if replayed:
            warnings += (_IDEMPOTENT_REPLAY_WARNING,)
        return LogMealResult(
            meal=meal,
            audit=audit,
            daily_totals=self._daily_totals(meal.local_date),
            replayed=replayed,
            warnings=warnings,
        )

    def get_meal(self, meal_id: str, include_deleted: bool = False) -> Meal:
        return self._repository.get_meal(meal_id, include_deleted=include_deleted)

    def list_meals(self, filters: MealFilter) -> Page[Meal]:
        return self._repository.list_meals(filters)

    def update_meal(
        self, meal_id: str, expected_revision: int, patch: MealPatch
    ) -> Meal:
        return self._repository.update_meal(meal_id, expected_revision, patch)

    def delete_meal(self, meal_id: str, expected_revision: int) -> Meal:
        return self._repository.delete_meal(meal_id, expected_revision)

    def restore_meal(self, meal_id: str, expected_revision: int) -> Meal:
        return self._repository.restore_meal(meal_id, expected_revision)

    def get_history(
        self, meal_id: str, *, include_snapshots: bool = False
    ) -> tuple[RevisionRecord, ...]:
        return self._repository.get_history(
            meal_id, include_snapshots=include_snapshots
        )

    def _daily_totals(self, local_date: date) -> NutritionTotals:
        calories = 0
        protein = Decimal("0.0")
        cursor: str | None = None
        while True:
            page = self._repository.list_meals(
                MealFilter(
                    start_date=local_date,
                    end_date=local_date,
                    limit=200,
                    cursor=cursor,
                )
            )
            calories += sum(meal.estimated_total_calories for meal in page.items)
            protein += sum(
                (meal.estimated_total_protein_g for meal in page.items), Decimal("0.0")
            )
            if page.next_cursor is None:
                break
            cursor = page.next_cursor
        return NutritionTotals(calories, protein)
