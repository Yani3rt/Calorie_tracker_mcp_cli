from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from calorie_tracker.domain.errors import ValidationError
from calorie_tracker.domain.models import (
    Confidence,
    Goal,
    MealType,
    decimal_to_json_number,
)
from calorie_tracker.ports.repository import AggregateRow, Repository

_ONE_DECIMAL = Decimal("0.1")


def _grams_from_milligrams(value: int) -> Decimal:
    return (Decimal(value) / Decimal(1000)).quantize(_ONE_DECIMAL, rounding=ROUND_HALF_UP)


def _one_decimal(value: Decimal) -> Decimal:
    return value.quantize(_ONE_DECIMAL, rounding=ROUND_HALF_UP)


def _percentage(value: int | Decimal, target: int | Decimal) -> float:
    if target == 0:
        return 0.0
    percentage = (Decimal(value) * Decimal(100) / Decimal(target)).quantize(
        _ONE_DECIMAL, rounding=ROUND_HALF_UP
    )
    return float(percentage)


@dataclass(frozen=True, slots=True)
class NutritionBreakdown:
    meal_count: int
    total_calories: int
    total_protein_g: Decimal
    total_carbohydrate_g: Decimal
    total_fat_g: Decimal
    total_fiber_g: Decimal
    total_sugar_g: Decimal
    total_sodium_mg: int

    @classmethod
    def zero(cls) -> "NutritionBreakdown":
        return cls(
            0,
            0,
            Decimal("0.0"),
            Decimal("0.0"),
            Decimal("0.0"),
            Decimal("0.0"),
            Decimal("0.0"),
            0,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "meal_count": self.meal_count,
            "total_calories": self.total_calories,
            "total_protein_g": decimal_to_json_number(self.total_protein_g),
            "total_carbohydrate_g": decimal_to_json_number(self.total_carbohydrate_g),
            "total_fat_g": decimal_to_json_number(self.total_fat_g),
            "total_fiber_g": decimal_to_json_number(self.total_fiber_g),
            "total_sugar_g": decimal_to_json_number(self.total_sugar_g),
            "total_sodium_mg": self.total_sodium_mg,
        }


@dataclass(frozen=True, slots=True)
class DailySummary:
    local_date: date
    meal_count: int
    total_calories: int
    total_protein_g: Decimal
    total_carbohydrate_g: Decimal
    total_fat_g: Decimal
    total_fiber_g: Decimal
    total_sugar_g: Decimal
    total_sodium_mg: int
    goal: Goal | None
    remaining_calories: int | None
    remaining_protein_g: Decimal | None
    calorie_percentage: float | None
    protein_percentage: float | None
    meal_type_breakdown: dict[MealType, NutritionBreakdown]
    confidence_distribution: dict[Confidence, int]
    confidence_breakdown: dict[Confidence, NutritionBreakdown]

    def to_dict(self) -> dict[str, object]:
        return {
            "local_date": self.local_date.isoformat(),
            "meal_count": self.meal_count,
            "total_calories": self.total_calories,
            "total_protein_g": decimal_to_json_number(self.total_protein_g),
            "total_carbohydrate_g": decimal_to_json_number(self.total_carbohydrate_g),
            "total_fat_g": decimal_to_json_number(self.total_fat_g),
            "total_fiber_g": decimal_to_json_number(self.total_fiber_g),
            "total_sugar_g": decimal_to_json_number(self.total_sugar_g),
            "total_sodium_mg": self.total_sodium_mg,
            "goal": self.goal.to_dict() if self.goal is not None else None,
            "remaining_calories": self.remaining_calories,
            "remaining_protein_g": (
                decimal_to_json_number(self.remaining_protein_g)
                if self.remaining_protein_g is not None
                else None
            ),
            "calorie_percentage": self.calorie_percentage,
            "protein_percentage": self.protein_percentage,
            "meal_type_breakdown": {
                key.value: value.to_dict() for key, value in self.meal_type_breakdown.items()
            },
            "confidence_distribution": {
                key.value: value for key, value in self.confidence_distribution.items()
            },
            "confidence_breakdown": {
                key.value: value.to_dict() for key, value in self.confidence_breakdown.items()
            },
        }


@dataclass(frozen=True, slots=True)
class PeriodSummary:
    start_date: date
    end_date: date
    calendar_days: int
    tracked_days: int
    meal_count: int
    total_calories: int
    total_protein_g: Decimal
    total_carbohydrate_g: Decimal
    total_fat_g: Decimal
    total_fiber_g: Decimal
    total_sugar_g: Decimal
    total_sodium_mg: int
    average_daily_calories: float
    average_daily_protein_g: Decimal
    meal_type_breakdown: dict[MealType, NutritionBreakdown]
    confidence_distribution: dict[Confidence, int]
    confidence_breakdown: dict[Confidence, NutritionBreakdown]
    days: tuple[DailySummary, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "calendar_days": self.calendar_days,
            "tracked_days": self.tracked_days,
            "meal_count": self.meal_count,
            "total_calories": self.total_calories,
            "total_protein_g": decimal_to_json_number(self.total_protein_g),
            "total_carbohydrate_g": decimal_to_json_number(self.total_carbohydrate_g),
            "total_fat_g": decimal_to_json_number(self.total_fat_g),
            "total_fiber_g": decimal_to_json_number(self.total_fiber_g),
            "total_sugar_g": decimal_to_json_number(self.total_sugar_g),
            "total_sodium_mg": self.total_sodium_mg,
            "average_daily_calories": self.average_daily_calories,
            "average_daily_protein_g": decimal_to_json_number(self.average_daily_protein_g),
            "meal_type_breakdown": {
                key.value: value.to_dict() for key, value in self.meal_type_breakdown.items()
            },
            "confidence_distribution": {
                key.value: value for key, value in self.confidence_distribution.items()
            },
            "confidence_breakdown": {
                key.value: value.to_dict() for key, value in self.confidence_breakdown.items()
            },
            "days": [day.to_dict() for day in self.days],
        }


class SummaryService:
    def __init__(self, repository: Repository) -> None:
        self._repository = repository

    def get_summary(self, start_date: date, end_date: date) -> PeriodSummary:
        self._validate_range(start_date, end_date)
        with self._repository.read_snapshot():
            return self._summary_in_snapshot(start_date, end_date)

    def _summary_in_snapshot(self, start_date: date, end_date: date) -> PeriodSummary:
        aggregates = self._repository.summary_aggregates(start_date, end_date)
        daily_rows = {row.local_date: row for row in aggregates.daily}
        meal_type_rows = {
            (row.local_date, MealType(row.category)): row
            for row in aggregates.meal_types
            if row.category is not None
        }
        confidence_rows = {
            (row.local_date, Confidence(row.category)): row
            for row in aggregates.confidences
            if row.category is not None
        }

        days: list[DailySummary] = []
        current = start_date
        while current <= end_date:
            row = daily_rows.get(current)
            meal_count = row.meal_count if row is not None else 0
            total_calories = row.total_calories if row is not None else 0
            total_protein_g = _grams_from_milligrams(
                row.total_protein_mg if row is not None else 0
            )
            total_carbohydrate_g = _grams_from_milligrams(
                row.total_carbohydrate_mg if row is not None else 0
            )
            total_fat_g = _grams_from_milligrams(row.total_fat_mg if row is not None else 0)
            total_fiber_g = _grams_from_milligrams(
                row.total_fiber_mg if row is not None else 0
            )
            total_sugar_g = _grams_from_milligrams(
                row.total_sugar_mg if row is not None else 0
            )
            total_sodium_mg = row.total_sodium_mg if row is not None else 0
            goal = self._repository.goal_for_date(current)
            meal_breakdown = {
                meal_type: self._breakdown(meal_type_rows.get((current, meal_type)))
                for meal_type in MealType
            }
            confidence_distribution = {
                confidence: (
                    confidence_rows[(current, confidence)].meal_count
                    if (current, confidence) in confidence_rows
                    else 0
                )
                for confidence in Confidence
            }
            confidence_breakdown = {
                confidence: self._breakdown(confidence_rows.get((current, confidence)))
                for confidence in Confidence
            }
            days.append(
                DailySummary(
                    local_date=current,
                    meal_count=meal_count,
                    total_calories=total_calories,
                    total_protein_g=total_protein_g,
                    total_carbohydrate_g=total_carbohydrate_g,
                    total_fat_g=total_fat_g,
                    total_fiber_g=total_fiber_g,
                    total_sugar_g=total_sugar_g,
                    total_sodium_mg=total_sodium_mg,
                    goal=goal,
                    remaining_calories=(
                        goal.daily_calorie_target - total_calories if goal is not None else None
                    ),
                    remaining_protein_g=(
                        _one_decimal(goal.daily_protein_g_target - total_protein_g)
                        if goal is not None
                        else None
                    ),
                    calorie_percentage=(
                        _percentage(total_calories, goal.daily_calorie_target)
                        if goal is not None
                        else None
                    ),
                    protein_percentage=(
                        _percentage(total_protein_g, goal.daily_protein_g_target)
                        if goal is not None
                        else None
                    ),
                    meal_type_breakdown=meal_breakdown,
                    confidence_distribution=confidence_distribution,
                    confidence_breakdown=confidence_breakdown,
                )
            )
            current += timedelta(days=1)

        tracked_days = sum(day.meal_count > 0 for day in days)
        meal_count = sum(day.meal_count for day in days)
        total_calories = sum(day.total_calories for day in days)
        total_protein_g = _one_decimal(sum((day.total_protein_g for day in days), Decimal("0.0")))
        total_carbohydrate_g = _one_decimal(
            sum((day.total_carbohydrate_g for day in days), Decimal("0.0"))
        )
        total_fat_g = _one_decimal(sum((day.total_fat_g for day in days), Decimal("0.0")))
        total_fiber_g = _one_decimal(
            sum((day.total_fiber_g for day in days), Decimal("0.0"))
        )
        total_sugar_g = _one_decimal(
            sum((day.total_sugar_g for day in days), Decimal("0.0"))
        )
        total_sodium_mg = sum(day.total_sodium_mg for day in days)
        return PeriodSummary(
            start_date=start_date,
            end_date=end_date,
            calendar_days=len(days),
            tracked_days=tracked_days,
            meal_count=meal_count,
            total_calories=total_calories,
            total_protein_g=total_protein_g,
            total_carbohydrate_g=total_carbohydrate_g,
            total_fat_g=total_fat_g,
            total_fiber_g=total_fiber_g,
            total_sugar_g=total_sugar_g,
            total_sodium_mg=total_sodium_mg,
            average_daily_calories=(
                float(
                    (Decimal(total_calories) / tracked_days).quantize(
                        _ONE_DECIMAL, rounding=ROUND_HALF_UP
                    )
                )
                if tracked_days
                else 0.0
            ),
            average_daily_protein_g=(
                _one_decimal(total_protein_g / tracked_days) if tracked_days else Decimal("0.0")
            ),
            meal_type_breakdown={
                meal_type: self._sum_breakdowns(
                    [day.meal_type_breakdown[meal_type] for day in days]
                )
                for meal_type in MealType
            },
            confidence_distribution={
                confidence: sum(day.confidence_distribution[confidence] for day in days)
                for confidence in Confidence
            },
            confidence_breakdown={
                confidence: self._sum_breakdowns(
                    [day.confidence_breakdown[confidence] for day in days]
                )
                for confidence in Confidence
            },
            days=tuple(days),
        )

    @staticmethod
    def _validate_range(start_date: date, end_date: date) -> None:
        if (
            not isinstance(start_date, date)
            or isinstance(start_date, datetime)
            or not isinstance(end_date, date)
            or isinstance(end_date, datetime)
        ):
            raise ValidationError("Summary dates must be dates.")
        if start_date > end_date:
            raise ValidationError("Start date must not be after end date.")

    @staticmethod
    def _breakdown(row: AggregateRow | None) -> NutritionBreakdown:
        if row is None:
            return NutritionBreakdown.zero()
        return NutritionBreakdown(
            meal_count=row.meal_count,
            total_calories=row.total_calories,
            total_protein_g=_grams_from_milligrams(row.total_protein_mg),
            total_carbohydrate_g=_grams_from_milligrams(row.total_carbohydrate_mg),
            total_fat_g=_grams_from_milligrams(row.total_fat_mg),
            total_fiber_g=_grams_from_milligrams(row.total_fiber_mg),
            total_sugar_g=_grams_from_milligrams(row.total_sugar_mg),
            total_sodium_mg=row.total_sodium_mg,
        )

    @staticmethod
    def _sum_breakdowns(values: list[NutritionBreakdown]) -> NutritionBreakdown:
        return NutritionBreakdown(
            meal_count=sum(value.meal_count for value in values),
            total_calories=sum(value.total_calories for value in values),
            total_protein_g=_one_decimal(
                sum((value.total_protein_g for value in values), Decimal("0.0"))
            ),
            total_carbohydrate_g=_one_decimal(
                sum((value.total_carbohydrate_g for value in values), Decimal("0.0"))
            ),
            total_fat_g=_one_decimal(
                sum((value.total_fat_g for value in values), Decimal("0.0"))
            ),
            total_fiber_g=_one_decimal(
                sum((value.total_fiber_g for value in values), Decimal("0.0"))
            ),
            total_sugar_g=_one_decimal(
                sum((value.total_sugar_g for value in values), Decimal("0.0"))
            ),
            total_sodium_mg=sum(value.total_sodium_mg for value in values),
        )
