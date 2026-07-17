from datetime import date
from decimal import Decimal

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.application.goals import GoalService
from calorie_tracker.application.summaries import SummaryService
from calorie_tracker.config import Settings
from calorie_tracker.domain.models import Confidence, MealDraft, MealType


def _meal(day: date, meal_type: MealType, calories: int, protein: str, confidence: Confidence):
    return MealDraft(
        local_date=day,
        local_time=None,
        meal_type=meal_type,
        meal_label=None,
        items=(),
        estimated_total_calories=calories,
        estimated_total_protein_g=Decimal(protein),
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
            _meal(date(2026, 7, 1), MealType.BREAKFAST, 500, "20", Confidence.HIGH),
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
            _meal(date(2026, 7, 2), MealType.SNACK, 9_000, "900", Confidence.MEDIUM),
            idempotency_key="summary-deleted",
        )
        repository.delete_meal(deleted.id, deleted.revision)

        summary = SummaryService(repository).get_summary(date(2026, 7, 1), date(2026, 7, 3))

        assert summary.calendar_days == 3
        assert summary.tracked_days == 2
        assert summary.meal_count == 3
        assert summary.total_calories == 1_950
        assert summary.total_protein_g == Decimal("90.0")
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
        assert empty.goal is not None
        assert empty.calorie_percentage == 0.0
        assert (last.remaining_calories, last.calorie_percentage) == (250, 75.0)
        assert summary.meal_type_breakdown[MealType.DINNER].meal_count == 2
        assert summary.meal_type_breakdown[MealType.DINNER].total_calories == 1_450
        assert summary.confidence_distribution == {
            Confidence.LOW: 1,
            Confidence.MEDIUM: 0,
            Confidence.HIGH: 2,
        }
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
    finally:
        repository.close()
