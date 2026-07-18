import json
from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.application.meals import MealService
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import NotFoundError, RevisionConflict, ValidationError
from calorie_tracker.domain.models import (
    Confidence,
    MealDraft,
    MealItemDraft,
    MealPatch,
    MealType,
)
from calorie_tracker.ports.repository import MealFilter


def _service(tmp_path: Path) -> tuple[MealService, SQLiteRepository]:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    return MealService(repository), repository


def _item(name: str = "Rice bowl") -> MealItemDraft:
    return MealItemDraft(
        name=name,
        quantity="1 bowl",
        estimated_calories=300,
        estimated_protein_g=Decimal("12.0"),
        confidence=Confidence.MEDIUM,
        notes=None,
    )


def _draft(*, raw_text: str = "Rice bowl") -> MealDraft:
    return MealDraft(
        local_date=date(2026, 7, 17),
        local_time=time(12, 0),
        meal_type=MealType.LUNCH,
        meal_label="Lunch",
        items=(_item(),),
        estimated_total_calories=320,
        estimated_total_protein_g=Decimal("13.0"),
        estimated_total_fat_g=Decimal("12.3"),
        estimated_total_sodium_mg=731,
        confidence=Confidence.MEDIUM,
        raw_text=raw_text,
        notes="Original note",
    )


def test_patch_uses_optimistic_locking_and_preserves_omitted_items(tmp_path: Path) -> None:
    service, repository = _service(tmp_path)
    original = service.log_meal("stable-creation", _draft()).meal
    original_item_id = original.items[0].id
    original_row = repository.connection.execute(
        "SELECT request_fingerprint FROM meals WHERE id = ?", (original.id,)
    ).fetchone()

    updated = service.update_meal(
        original.id,
        1,
        MealPatch(
            meal_label=None,
            notes=None,
            estimated_total_calories=350,
            estimated_total_protein_g=Decimal("14.0"),
        ),
    )

    assert updated.revision == 2
    assert updated.meal_label is None
    assert updated.notes is None
    assert updated.items[0].id == original_item_id
    assert updated.id == original.id
    assert updated.idempotency_key == original.idempotency_key
    assert updated.created_at == original.created_at
    current_row = repository.connection.execute(
        "SELECT request_fingerprint FROM meals WHERE id = ?", (original.id,)
    ).fetchone()
    assert current_row[0] == original_row[0]

    with pytest.raises(RevisionConflict) as raised:
        service.update_meal(original.id, 1, MealPatch(notes="stale write"))
    assert raised.value.details == {"expected_revision": 1, "current_revision": 2}


def test_explicit_empty_items_replaces_the_complete_item_list(tmp_path: Path) -> None:
    service, _ = _service(tmp_path)
    original = service.log_meal("replace-items", _draft()).meal

    updated = service.update_meal(original.id, original.revision, MealPatch(items=[]))

    assert updated.revision == 2
    assert updated.items == ()


def test_patch_explicitly_clears_fat_and_revises_sodium(tmp_path: Path) -> None:
    service, _ = _service(tmp_path)
    meal = service.log_meal("nutrient-update", _draft()).meal

    updated = service.update_meal(
        meal.id,
        meal.revision,
        MealPatch(estimated_total_fat_g=None, estimated_total_sodium_mg=800),
    )

    assert updated.estimated_total_fat_g is None
    assert updated.estimated_total_sodium_mg == 800
    history = service.get_history(meal.id, include_snapshots=True)
    assert history[-1].snapshot is not None
    assert history[-1].snapshot["estimated_total_fat_g"] is None
    assert history[-1].snapshot["estimated_total_sodium_mg"] == 800


def test_delete_restore_visibility_validation_and_daily_totals(tmp_path: Path) -> None:
    service, _ = _service(tmp_path)
    original = service.log_meal("lifecycle", _draft()).meal
    updated = service.update_meal(original.id, 1, MealPatch(raw_text="Updated rice bowl"))

    deleted = service.delete_meal(original.id, updated.revision)

    assert deleted.revision == 3
    assert deleted.deleted_at is not None
    with pytest.raises(NotFoundError):
        service.get_meal(original.id)
    assert service.list_meals(MealFilter()).items == ()
    with pytest.raises(ValidationError, match="already deleted"):
        service.delete_meal(original.id, deleted.revision)

    other = service.log_meal("visible", _draft(raw_text="Visible meal"))
    assert other.daily_totals.estimated_total_calories == 320

    restored = service.restore_meal(original.id, deleted.revision)

    assert restored.revision == 4
    assert restored.deleted_at is None
    assert service.get_meal(original.id) == restored
    assert {meal.id for meal in service.list_meals(MealFilter()).items} == {
        original.id,
        other.meal.id,
    }
    with pytest.raises(ValidationError, match="not deleted"):
        service.restore_meal(original.id, restored.revision)


def test_history_defaults_to_metadata_and_optionally_returns_complete_snapshots(
    tmp_path: Path,
) -> None:
    service, _ = _service(tmp_path)
    original = service.log_meal("history", _draft()).meal
    updated = service.update_meal(
        original.id,
        1,
        MealPatch(items=[_item("Soup")], notes=None),
    )
    deleted = service.delete_meal(original.id, updated.revision)
    restored = service.restore_meal(original.id, deleted.revision)

    metadata = service.get_history(original.id)
    history = service.get_history(original.id, include_snapshots=True)

    assert [record.revision for record in metadata] == [1, 2, 3, 4]
    assert [record.action.value for record in metadata] == [
        "created",
        "updated",
        "deleted",
        "restored",
    ]
    assert all(record.snapshot is None for record in metadata)
    snapshots = [record.snapshot for record in history]
    assert all(isinstance(snapshot, dict) for snapshot in snapshots)
    assert snapshots[-1] == restored.to_dict()
    assert snapshots[0] == original.to_dict()
    assert snapshots[1] == updated.to_dict()
    assert snapshots[2] == deleted.to_dict()
    assert all("items" in snapshot for snapshot in snapshots if snapshot is not None)
    # History exposes parsed objects rather than leaking the persistence JSON string.
    assert json.dumps(snapshots, sort_keys=True)


def test_mutation_state_and_expected_revision_are_validated(tmp_path: Path) -> None:
    service, _ = _service(tmp_path)
    meal = service.log_meal("validation", _draft()).meal

    with pytest.raises(ValidationError, match="positive integer"):
        service.update_meal(meal.id, 0, MealPatch(notes="invalid"))
    with pytest.raises(ValidationError, match="not deleted"):
        service.restore_meal(meal.id, meal.revision)
    deleted = service.delete_meal(meal.id, meal.revision)
    with pytest.raises(ValidationError, match="Deleted meals"):
        service.update_meal(meal.id, deleted.revision, MealPatch(notes="invalid"))
