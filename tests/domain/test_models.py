from datetime import UTC, date, datetime, time
from decimal import Decimal

import pytest

from calorie_tracker.domain.errors import ValidationError
from calorie_tracker.domain.models import (
    Confidence,
    Goal,
    Meal,
    MealItem,
    MealItemDraft,
    MealType,
)


def make_item() -> MealItemDraft:
    return MealItemDraft(
        name="Chicken breast",
        quantity="200 g",
        estimated_calories=330,
        estimated_protein_g=Decimal("62.04"),
        confidence=Confidence.HIGH,
        notes=None,
    )


def make_meal(*, idempotency_key: str = "request-1") -> Meal:
    item = MealItem(
        id="item-1",
        meal_id="meal-1",
        position=0,
        name="Chicken breast",
        quantity="200 g",
        estimated_calories=330,
        estimated_protein_g=Decimal("62.0"),
        confidence=Confidence.HIGH,
        notes=None,
    )
    now = datetime(2026, 7, 17, 16, 30, tzinfo=UTC)
    return Meal(
        id="meal-1",
        idempotency_key=idempotency_key,
        local_date=date(2026, 7, 17),
        local_time=time(12, 30),
        occurred_at_utc=now,
        timezone="America/New_York",
        meal_type=MealType.LUNCH,
        meal_label="Post-workout lunch",
        items=(item,),
        estimated_total_calories=380,
        estimated_total_protein_g=Decimal("64.04"),
        confidence=Confidence.MEDIUM,
        raw_text="Chicken breast with sauce",
        notes="Sauce included in meal total",
        revision=1,
        created_at=now,
        updated_at=now,
        deleted_at=None,
    )


def test_valid_nutrition_is_quantized_and_serialized_as_json_numbers() -> None:
    item = make_item()
    meal = make_meal()

    assert item.estimated_calories == 330
    assert item.estimated_protein_g == Decimal("62.0")
    assert meal.estimated_total_calories == 380
    assert meal.estimated_total_protein_g == Decimal("64.0")
    assert meal.to_dict()["estimated_total_protein_g"] == 64.0


@pytest.mark.parametrize(
    ("factory", "message"),
    [
        (lambda: MealItemDraft(" ", "200 g", 1, Decimal("1"), Confidence.LOW, None), "name"),
        (
            lambda: MealItemDraft("Chicken", "200 g", -1, Decimal("1"), Confidence.LOW, None),
            "calories",
        ),
        (
            lambda: MealItemDraft("Chicken", "200 g", 1, Decimal("-1"), Confidence.LOW, None),
            "protein",
        ),
        (
            lambda: MealItemDraft("Chicken", "200 g", 1, Decimal("1"), "high", None),  # type: ignore[arg-type]
            "confidence",
        ),
    ],
)
def test_invalid_item_values_raise_validation_error(factory: object, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        factory()  # type: ignore[operator]


def test_blank_raw_text_and_invalid_meal_type_raise_validation_error() -> None:
    item = make_item()
    with pytest.raises(ValidationError, match="raw text"):
        from calorie_tracker.domain.models import MealDraft

        MealDraft(
            local_date=date(2026, 7, 17),
            local_time=time(12, 30),
            meal_type=MealType.LUNCH,
            meal_label=None,
            items=(item,),
            estimated_total_calories=380,
            estimated_total_protein_g=Decimal("64"),
            confidence=Confidence.MEDIUM,
            raw_text=" ",
            notes=None,
        )
    with pytest.raises(ValidationError, match="meal type"):
        from calorie_tracker.domain.models import MealDraft

        MealDraft(
            local_date=date(2026, 7, 17),
            local_time=time(12, 30),
            meal_type="lunch",  # type: ignore[arg-type]
            meal_label=None,
            items=(item,),
            estimated_total_calories=380,
            estimated_total_protein_g=Decimal("64"),
            confidence=Confidence.MEDIUM,
            raw_text="Chicken breast",
            notes=None,
        )


def test_empty_idempotency_key_and_non_positive_goal_raise_validation_error() -> None:
    with pytest.raises(ValidationError, match="idempotency"):
        make_meal(idempotency_key=" ")
    with pytest.raises(ValidationError, match="calorie target"):
        Goal(date(2026, 7, 17), 0, Decimal("100"), datetime.now(UTC))


@pytest.mark.parametrize("quantity", ["", "   "])
def test_item_quantity_is_required_at_the_domain_boundary(quantity: str) -> None:
    with pytest.raises(ValidationError, match="quantity.*required"):
        MealItemDraft(
            name="Rice",
            quantity=quantity,
            estimated_calories=100,
            estimated_protein_g=Decimal("2.0"),
            confidence=Confidence.MEDIUM,
            notes=None,
        )
