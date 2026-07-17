from datetime import UTC, date, datetime, time
from decimal import Decimal

from calorie_tracker.domain.calculations import item_audit
from calorie_tracker.domain.models import Confidence, Meal, MealItem, MealType


def test_item_audit_reports_unallocated_difference_and_material_warning() -> None:
    now = datetime(2026, 7, 17, 16, 30, tzinfo=UTC)
    meal = Meal(
        id="meal-1",
        idempotency_key="request-1",
        local_date=date(2026, 7, 17),
        local_time=time(12, 30),
        occurred_at_utc=now,
        timezone="America/New_York",
        meal_type=MealType.LUNCH,
        meal_label="Post-workout lunch",
        items=(
            MealItem(
                id="item-1",
                meal_id="meal-1",
                position=0,
                name="Chicken breast",
                quantity="200 g",
                estimated_calories=330,
                estimated_protein_g=Decimal("62.0"),
                confidence=Confidence.HIGH,
                notes=None,
            ),
        ),
        estimated_total_calories=380,
        estimated_total_protein_g=Decimal("64.0"),
        confidence=Confidence.MEDIUM,
        raw_text="Chicken breast with sauce",
        notes="Sauce included in meal total",
        revision=1,
        created_at=now,
        updated_at=now,
        deleted_at=None,
    )

    audit = item_audit(meal)

    assert audit.item_calories == 330
    assert audit.unallocated_calories == 50
    assert audit.item_protein_g == Decimal("62.0")
    assert audit.unallocated_protein_g == Decimal("2.0")
    assert audit.warnings == ("Meal total differs materially from item subtotals.",)
