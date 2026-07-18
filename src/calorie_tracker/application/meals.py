from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from calorie_tracker.domain.calculations import ItemAudit, item_audit
from calorie_tracker.domain.models import Meal, MealDraft, MealPatch, decimal_to_json_number
from calorie_tracker.ports.repository import MealFilter, Page, Repository, RevisionRecord

_IDEMPOTENT_REPLAY_WARNING = "Idempotent replay returned the existing meal."


@dataclass(frozen=True, slots=True)
class NutritionTotals:
    estimated_total_calories: int
    estimated_total_protein_g: Decimal
    estimated_total_carbohydrate_g: Decimal
    estimated_total_fat_g: Decimal
    estimated_total_fiber_g: Decimal
    estimated_total_sugar_g: Decimal
    estimated_total_sodium_mg: int

    def to_dict(self) -> dict[str, object]:
        return {
            "estimated_total_calories": self.estimated_total_calories,
            "estimated_total_protein_g": decimal_to_json_number(self.estimated_total_protein_g),
            "estimated_total_carbohydrate_g": decimal_to_json_number(
                self.estimated_total_carbohydrate_g
            ),
            "estimated_total_fat_g": decimal_to_json_number(self.estimated_total_fat_g),
            "estimated_total_fiber_g": decimal_to_json_number(self.estimated_total_fiber_g),
            "estimated_total_sugar_g": decimal_to_json_number(self.estimated_total_sugar_g),
            "estimated_total_sodium_mg": self.estimated_total_sodium_mg,
        }


@dataclass(frozen=True, slots=True)
class LogMealResult:
    meal: Meal
    audit: ItemAudit
    daily_totals: NutritionTotals
    replayed: bool
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MealMutationResult:
    meal: Meal
    audit: ItemAudit
    warnings: tuple[str, ...]

    def __getattr__(self, name: str) -> Any:
        """Delegate legacy meal attribute access while exposing mutation metadata."""
        return getattr(self.meal, name)


class MealService:
    def __init__(self, repository: Repository) -> None:
        self._repository = repository

    def log_meal(self, idempotency_key: str, draft: MealDraft) -> LogMealResult:
        write_result, replayed = self._repository.create_meal_mutation(
            draft, idempotency_key=idempotency_key
        )
        meal = write_result.meal
        audit = item_audit(meal)
        warnings = write_result.warnings + audit.warnings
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
    ) -> MealMutationResult:
        write_result = self._repository.update_meal_mutation(meal_id, expected_revision, patch)
        audit = item_audit(write_result.meal)
        return MealMutationResult(
            meal=write_result.meal,
            audit=audit,
            warnings=write_result.warnings + audit.warnings,
        )

    def delete_meal(self, meal_id: str, expected_revision: int) -> Meal:
        return self._repository.delete_meal(meal_id, expected_revision)

    def restore_meal(self, meal_id: str, expected_revision: int) -> Meal:
        return self._repository.restore_meal(meal_id, expected_revision)

    def get_history(
        self, meal_id: str, *, include_snapshots: bool = False
    ) -> tuple[RevisionRecord, ...]:
        return self._repository.get_history(meal_id, include_snapshots=include_snapshots)

    def _daily_totals(self, local_date: date) -> NutritionTotals:
        calories = 0
        protein = Decimal("0.0")
        carbohydrate = Decimal("0.0")
        fat = Decimal("0.0")
        fiber = Decimal("0.0")
        sugar = Decimal("0.0")
        sodium = 0
        cursor: str | None = None
        with self._repository.read_snapshot():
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
                carbohydrate += sum(
                    (
                        meal.estimated_total_carbohydrate_g or Decimal("0.0")
                        for meal in page.items
                    ),
                    Decimal("0.0"),
                )
                fat += sum(
                    (meal.estimated_total_fat_g or Decimal("0.0") for meal in page.items),
                    Decimal("0.0"),
                )
                fiber += sum(
                    (meal.estimated_total_fiber_g or Decimal("0.0") for meal in page.items),
                    Decimal("0.0"),
                )
                sugar += sum(
                    (meal.estimated_total_sugar_g or Decimal("0.0") for meal in page.items),
                    Decimal("0.0"),
                )
                sodium += sum(meal.estimated_total_sodium_mg or 0 for meal in page.items)
                if page.next_cursor is None:
                    break
                cursor = page.next_cursor
        return NutritionTotals(calories, protein, carbohydrate, fat, fiber, sugar, sodium)
