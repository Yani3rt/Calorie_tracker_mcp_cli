from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import NotFoundError, StorageError, ValidationError
from calorie_tracker.domain.models import (
    Confidence,
    MealDraft,
    MealItemDraft,
    MealPatch,
    MealType,
)


def _repository(tmp_path: Path) -> SQLiteRepository:
    return SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))


def _item(name: str = "Toast") -> MealItemDraft:
    return MealItemDraft(
        name=name,
        quantity="2 slices",
        estimated_calories=180,
        estimated_protein_g=Decimal("6.0"),
        confidence=Confidence.HIGH,
        notes=None,
    )


def _draft() -> MealDraft:
    return MealDraft(
        local_date=date(2026, 7, 17),
        local_time=time(8, 0),
        meal_type=MealType.BREAKFAST,
        meal_label=None,
        items=(_item(),),
        estimated_total_calories=200,
        estimated_total_protein_g=Decimal("7.0"),
        estimated_total_carbohydrate_g=Decimal("42.1"),
        estimated_total_fat_g=Decimal("12.3"),
        estimated_total_fiber_g=Decimal("8.0"),
        estimated_total_sugar_g=Decimal("4.4"),
        estimated_total_sodium_mg=731,
        confidence=Confidence.HIGH,
        raw_text="Toast and butter",
        notes=None,
    )


def test_failed_revision_snapshot_rolls_back_current_meal_and_items(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    original, _ = repository.create_meal(_draft(), idempotency_key="atomic-update")
    original_fingerprint = repository.connection.execute(
        "SELECT request_fingerprint FROM meals WHERE id = ?", (original.id,)
    ).fetchone()[0]
    repository.connection.execute(
        """
        CREATE TRIGGER fail_second_revision
        BEFORE INSERT ON meal_revisions
        WHEN NEW.revision = 2
        BEGIN
            SELECT RAISE(ABORT, 'injected revision failure');
        END
        """
    )

    with pytest.raises(StorageError) as raised:
        repository.update_meal(
            original.id,
            1,
            MealPatch(
                raw_text="Changed",
                items=[_item("Replacement")],
            ),
        )

    persisted = repository.get_meal(original.id)
    assert raised.value.message == "Storage operation failed."
    assert raised.value.details == {}
    assert persisted == original
    assert (
        repository.connection.execute(
            "SELECT COUNT(*) FROM meal_revisions WHERE meal_id = ?", (original.id,)
        ).fetchone()[0]
        == 1
    )
    assert (
        repository.connection.execute(
            "SELECT request_fingerprint FROM meals WHERE id = ?", (original.id,)
        ).fetchone()[0]
        == original_fingerprint
    )


def test_revision_snapshots_replay_persisted_nutrients(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    original, _ = repository.create_meal(_draft(), idempotency_key="nutrient-history")

    updated = repository.update_meal(
        original.id,
        original.revision,
        MealPatch(estimated_total_sugar_g=Decimal("5.5")),
    )
    history = repository.get_history(original.id, include_snapshots=True)

    assert history[0].snapshot is not None
    assert history[0].snapshot["estimated_total_carbohydrate_g"] == 42.1
    assert history[0].snapshot["estimated_total_sugar_g"] == 4.4
    assert history[0].snapshot["estimated_total_sodium_mg"] == 731
    assert history[1].snapshot is not None
    assert history[1].snapshot["estimated_total_sugar_g"] == 5.5
    assert updated.estimated_total_sugar_g == Decimal("5.5")


def test_history_validates_options_and_missing_meals(tmp_path: Path) -> None:
    repository = _repository(tmp_path)

    with pytest.raises(NotFoundError):
        repository.get_history("missing")
    with pytest.raises(ValidationError, match="boolean"):
        repository.get_history("missing", include_snapshots="yes")  # type: ignore[arg-type]
