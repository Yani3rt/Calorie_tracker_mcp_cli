from datetime import date, time
from decimal import Decimal
from pathlib import Path

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.config import Settings
from calorie_tracker.domain.models import Confidence, MealDraft, MealItemDraft, MealType


def test_protein_is_persisted_as_integer_milligrams_and_mapped_back(tmp_path: Path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    draft = MealDraft(
        local_date=date(2026, 7, 17),
        local_time=time(8, 0),
        meal_type=MealType.BREAKFAST,
        meal_label=None,
        items=(
            MealItemDraft(
                name="Eggs",
                quantity="3",
                estimated_calories=210,
                estimated_protein_g=Decimal("18.7"),
                confidence=Confidence.HIGH,
                notes=None,
            ),
        ),
        estimated_total_calories=240,
        estimated_total_protein_g=Decimal("19.3"),
        confidence=Confidence.HIGH,
        raw_text="Three eggs with oil",
        notes=None,
    )

    meal, replayed = repository.create_meal(draft, idempotency_key="eggs")

    meal_row = repository.connection.execute(
        "SELECT estimated_total_protein_mg FROM meals WHERE id = ?", (meal.id,)
    ).fetchone()
    item_row = repository.connection.execute(
        "SELECT estimated_protein_mg FROM meal_items WHERE meal_id = ?", (meal.id,)
    ).fetchone()
    assert replayed is False
    assert meal_row[0] == 19_300
    assert item_row[0] == 18_700
    assert repository.get_meal(meal.id).estimated_total_protein_g == Decimal("19.3")
    assert repository.get_meal(meal.id).items[0].estimated_protein_g == Decimal("18.7")
