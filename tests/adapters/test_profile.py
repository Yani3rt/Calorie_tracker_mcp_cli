import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import ValidationError


def test_profile_uses_initial_timezone_and_timezone_changes_preserve_meal_snapshot(tmp_path):
    repository = SQLiteRepository.open(
        Settings(db_path=tmp_path / "calories.db", initial_timezone="America/New_York")
    )
    try:
        assert repository.profile().timezone == "America/New_York"
        repository.connection.execute(
            """
            INSERT INTO meals (
                id, idempotency_key, request_fingerprint, local_date, local_time, occurred_at_utc,
                timezone, meal_type, meal_label, estimated_total_calories,
                estimated_total_protein_mg, confidence, raw_text, notes, revision, created_at,
                updated_at, deleted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "meal-1",
                "key-1",
                "fingerprint",
                "2026-07-17",
                None,
                None,
                "America/New_York",
                "lunch",
                None,
                1,
                0,
                "medium",
                "test meal",
                None,
                1,
                "2026-07-17T12:00:00+00:00",
                "2026-07-17T12:00:00+00:00",
                None,
            ),
        )

        repository.set_timezone("Europe/London")

        assert repository.profile().timezone == "Europe/London"
        assert (
            repository.connection.execute(
                "SELECT timezone FROM meals WHERE id = 'meal-1'"
            ).fetchone()[0]
            == "America/New_York"
        )
    finally:
        repository.close()


def test_set_timezone_rejects_unknown_timezone(tmp_path):
    repository = SQLiteRepository.open(
        Settings(db_path=tmp_path / "calories.db", initial_timezone="UTC")
    )
    try:
        with pytest.raises(ValidationError, match="[Tt]imezone"):
            repository.set_timezone("Not/A_Timezone")
    finally:
        repository.close()
