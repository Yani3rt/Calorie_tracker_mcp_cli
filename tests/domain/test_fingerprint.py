from datetime import date, time
from decimal import Decimal

import pytest

from calorie_tracker.domain.errors import ValidationError
from calorie_tracker.domain.fingerprint import creation_fingerprint
from calorie_tracker.domain.models import Confidence, MealDraft, MealItemDraft, MealType


def make_draft(
    item_values: dict[str, object] | None = None,
    *,
    estimated_total_carbohydrate_g: Decimal | None = None,
) -> MealDraft:
    values: dict[str, object] = {
        "name": "Chicken breast",
        "quantity": "200 g",
        "estimated_calories": 330,
        "estimated_protein_g": Decimal("62.0"),
        "confidence": Confidence.HIGH,
        "notes": None,
    }
    if item_values is not None:
        values = item_values
    item = MealItemDraft(**values)  # type: ignore[arg-type]
    return MealDraft(
        local_date=date(2026, 7, 17),
        local_time=time(12, 30),
        meal_type=MealType.LUNCH,
        meal_label="Post-workout lunch",
        items=(item,),
        estimated_total_calories=380,
        estimated_total_protein_g=Decimal("64.0"),
        estimated_total_carbohydrate_g=estimated_total_carbohydrate_g,
        confidence=Confidence.MEDIUM,
        raw_text="Chicken breast with sauce",
        notes="Sauce included in meal total",
    )


def test_reordered_dictionary_keys_produce_same_sha256_fingerprint() -> None:
    values = {
        "notes": None,
        "confidence": Confidence.HIGH,
        "estimated_protein_g": Decimal("62.0"),
        "estimated_calories": 330,
        "quantity": "200 g",
        "name": "Chicken breast",
    }
    first = creation_fingerprint(make_draft(), "request-1")
    second = creation_fingerprint(make_draft(values), "request-1")

    assert first == second
    assert len(first) == 64
    assert all(character in "0123456789abcdef" for character in first)


def test_changed_nutrition_changes_fingerprint_and_blank_key_is_rejected() -> None:
    original = creation_fingerprint(make_draft(), "request-1")
    changed = MealDraft(
        local_date=date(2026, 7, 17),
        local_time=time(12, 30),
        meal_type=MealType.LUNCH,
        meal_label="Post-workout lunch",
        items=(
            MealItemDraft("Chicken breast", "200 g", 330, Decimal("62.0"), Confidence.HIGH, None),
        ),
        estimated_total_calories=381,
        estimated_total_protein_g=Decimal("64.0"),
        confidence=Confidence.MEDIUM,
        raw_text="Chicken breast with sauce",
        notes="Sauce included in meal total",
    )
    assert creation_fingerprint(changed, "request-1") != original
    with pytest.raises(ValidationError, match="idempotency"):
        creation_fingerprint(make_draft(), " ")


def test_missing_and_zero_nutrients_have_different_fingerprints() -> None:
    missing = creation_fingerprint(make_draft(estimated_total_carbohydrate_g=None), "request-1")
    zero = creation_fingerprint(
        make_draft(estimated_total_carbohydrate_g=Decimal("0.0")), "request-1"
    )

    assert missing != zero
