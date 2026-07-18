from datetime import date
from decimal import Decimal

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.application.goals import GoalService
from calorie_tracker.application.summaries import SummaryService
from calorie_tracker.config import Settings
from calorie_tracker.domain.models import Confidence, MealDraft, MealType


def _meal(
    day: date,
    meal_type: MealType,
    calories: int,
    protein: str,
    confidence: Confidence,
    *,
    carbohydrate: str | None = None,
    fat: str | None = None,
    fiber: str | None = None,
    sugar: str | None = None,
    sodium: int | None = None,
):
    return MealDraft(
        local_date=day,
        local_time=None,
        meal_type=meal_type,
        meal_label=None,
        items=(),
        estimated_total_calories=calories,
        estimated_total_protein_g=Decimal(protein),
        estimated_total_carbohydrate_g=(
            Decimal(carbohydrate) if carbohydrate is not None else None
        ),
        estimated_total_fat_g=Decimal(fat) if fat is not None else None,
        estimated_total_fiber_g=Decimal(fiber) if fiber is not None else None,
        estimated_total_sugar_g=Decimal(sugar) if sugar is not None else None,
        estimated_total_sodium_mg=sodium,
        confidence=confidence,
        raw_text=f"private meal {day}",
        notes=None,
    )


def test_summary_includes_empty_days_effective_goals_and_sql_breakdowns(tmp_path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    goals = GoalService(repository)
    try:
        goals.set_goals(date(2026, 7, 1), 2_000, Decimal("100"))
        goals.set_goals(date(2026, 7, 3), 1_000, Decimal("50"))
        repository.create_meal(
            _meal(
                date(2026, 7, 1),
                MealType.BREAKFAST,
                500,
                "20",
                Confidence.HIGH,
                carbohydrate="42.1",
                fat="12.3",
                fiber="8.0",
                sugar="4.4",
                sodium=731,
            ),
            idempotency_key="summary-1",
        )
        second, _ = repository.create_meal(
            _meal(date(2026, 7, 1), MealType.DINNER, 700, "30", Confidence.LOW),
            idempotency_key="summary-2",
        )
        repository.create_meal(
            _meal(date(2026, 7, 3), MealType.DINNER, 750, "40", Confidence.HIGH),
            idempotency_key="summary-3",
        )
        deleted, _ = repository.create_meal(
            _meal(
                date(2026, 7, 2),
                MealType.SNACK,
                9_000,
                "900",
                Confidence.MEDIUM,
                carbohydrate="999.9",
                fat="999.9",
                fiber="999.9",
                sugar="999.9",
                sodium=9999,
            ),
            idempotency_key="summary-deleted",
        )
        repository.delete_meal(deleted.id, deleted.revision)

        summary = SummaryService(repository).get_summary(date(2026, 7, 1), date(2026, 7, 3))

        assert summary.calendar_days == 3
        assert summary.tracked_days == 2
        assert summary.meal_count == 3
        assert summary.total_calories == 1_950
        assert summary.total_protein_g == Decimal("90.0")
        assert summary.total_carbohydrate_g == Decimal("42.1")
        assert summary.total_fat_g == Decimal("12.3")
        assert summary.total_fiber_g == Decimal("8.0")
        assert summary.total_sugar_g == Decimal("4.4")
        assert summary.total_sodium_mg == 731
        assert summary.average_daily_calories == 975.0
        assert summary.average_daily_protein_g == Decimal("45.0")
        assert [daily.local_date for daily in summary.days] == [
            date(2026, 7, 1),
            date(2026, 7, 2),
            date(2026, 7, 3),
        ]
        first, empty, last = summary.days
        assert (first.total_calories, first.remaining_calories, first.calorie_percentage) == (
            1_200,
            800,
            60.0,
        )
        assert first.total_protein_g == Decimal("50.0")
        assert first.remaining_protein_g == Decimal("50.0")
        assert first.protein_percentage == 50.0
        assert empty.meal_count == 0
        assert empty.total_calories == 0
        assert empty.total_carbohydrate_g == Decimal("0.0")
        assert empty.goal is not None
        assert empty.calorie_percentage == 0.0
        assert (last.remaining_calories, last.calorie_percentage) == (250, 75.0)
        assert summary.meal_type_breakdown[MealType.DINNER].meal_count == 2
        assert summary.meal_type_breakdown[MealType.DINNER].total_calories == 1_450
        assert summary.meal_type_breakdown[MealType.BREAKFAST].total_sodium_mg == 731
        assert summary.confidence_distribution == {
            Confidence.LOW: 1,
            Confidence.MEDIUM: 0,
            Confidence.HIGH: 2,
        }
        assert summary.confidence_breakdown[Confidence.HIGH].meal_count == 2
        assert summary.confidence_breakdown[Confidence.HIGH].total_carbohydrate_g == Decimal(
            "42.1"
        )
        assert {
            confidence: breakdown.meal_count
            for confidence, breakdown in summary.confidence_breakdown.items()
        } == summary.confidence_distribution
        serialized = summary.to_dict()
        assert serialized["total_carbohydrate_g"] == 42.1
        assert serialized["total_sodium_mg"] == 731
        assert serialized["confidence_breakdown"]["high"]["total_carbohydrate_g"] == 42.1
        assert repository.get_meal(second.id).raw_text.startswith("private")
    finally:
        repository.close()


def test_summary_is_zero_safe_when_no_meals_or_goals_exist(tmp_path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    try:
        summary = SummaryService(repository).get_summary(date(2026, 7, 1), date(2026, 7, 1))
        assert summary.tracked_days == 0
        assert summary.average_daily_calories == 0.0
        assert summary.average_daily_protein_g == Decimal("0.0")
        assert summary.days[0].goal is None
        assert summary.days[0].calorie_percentage is None
        assert summary.total_carbohydrate_g == Decimal("0.0")
        assert summary.total_fat_g == Decimal("0.0")
        assert summary.total_fiber_g == Decimal("0.0")
        assert summary.total_sugar_g == Decimal("0.0")
        assert summary.total_sodium_mg == 0
    finally:
        repository.close()
