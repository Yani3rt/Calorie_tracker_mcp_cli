import json
from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.application.meals import MealService
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import IdempotencyConflict, StorageError
from calorie_tracker.domain.models import Confidence, MealDraft, MealItemDraft, MealType


def _repository(tmp_path: Path) -> SQLiteRepository:
    return SQLiteRepository.open(Settings(tmp_path / "calories.db", "America/New_York"))


def _draft(*, calories: int = 380) -> MealDraft:
    return MealDraft(
        local_date=date(2026, 7, 17),
        local_time=time(12, 30),
        meal_type=MealType.LUNCH,
        meal_label="Post-workout lunch",
        items=(
            MealItemDraft(
                name="Chicken breast",
                quantity="200 g",
                estimated_calories=330,
                estimated_protein_g=Decimal("62.3"),
                confidence=Confidence.HIGH,
                notes=None,
            ),
        ),
        estimated_total_calories=calories,
        estimated_total_protein_g=Decimal("64.0"),
        confidence=Confidence.MEDIUM,
        raw_text="Chicken breast with sauce",
        notes="Sauce included in total",
    )


def _row_counts(repository: SQLiteRepository) -> tuple[int, int, int]:
    return tuple(
        repository.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("meals", "meal_items", "meal_revisions")
    )


def test_new_key_creates_revision_snapshot_audit_and_daily_totals(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    result = MealService(repository).log_meal("meal-2026-07-17-lunch", _draft())

    assert result.meal.revision == 1
    assert result.replayed is False
    assert result.audit.item_calories == 330
    assert result.audit.unallocated_calories == 50
    assert result.daily_totals.estimated_total_calories == 380
    assert result.daily_totals.estimated_total_protein_g == Decimal("64.0")
    assert _row_counts(repository) == (1, 1, 1)

    revision = repository.connection.execute(
        "SELECT revision, action, snapshot_json FROM meal_revisions"
    ).fetchone()
    assert (revision["revision"], revision["action"]) == (1, "created")
    assert json.loads(revision["snapshot_json"]) == result.meal.to_dict()


def test_same_key_and_fingerprint_replays_without_creating_rows(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    service = MealService(repository)
    first = service.log_meal("stable-key", _draft())
    before = _row_counts(repository)

    replay = service.log_meal("stable-key", _draft())

    assert replay.meal == first.meal
    assert replay.replayed is True
    assert "Idempotent replay returned the existing meal." in replay.warnings
    assert _row_counts(repository) == before


def test_same_key_with_changed_calories_conflicts(tmp_path: Path) -> None:
    service = MealService(_repository(tmp_path))
    service.log_meal("stable-key", _draft())

    with pytest.raises(IdempotencyConflict):
        service.log_meal("stable-key", _draft(calories=381))


def test_failed_item_insert_rolls_back_meal_and_revision(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    repository.connection.execute(
        """
        CREATE TRIGGER fail_item_insert
        BEFORE INSERT ON meal_items
        BEGIN
            SELECT RAISE(ABORT, 'injected item failure');
        END
        """
    )

    with pytest.raises(StorageError):
        MealService(repository).log_meal("will-roll-back", _draft())

    assert _row_counts(repository) == (0, 0, 0)
