import sqlite3
import stat
from datetime import date
from decimal import Decimal

import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.application.admin import AdminService
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import ValidationError
from calorie_tracker.domain.models import Confidence, MealDraft, MealType


def _secret_meal() -> MealDraft:
    return MealDraft(
        local_date=date(2026, 7, 17),
        local_time=None,
        meal_type=MealType.OTHER,
        meal_label="SECRET-LABEL-19",
        items=(),
        estimated_total_calories=123,
        estimated_total_protein_g=Decimal("4.5"),
        confidence=Confidence.LOW,
        raw_text="SECRET-MEAL-TEXT-19",
        notes="SECRET-NOTES-19",
    )


def test_profile_timezone_change_preserves_historical_meal_snapshot(tmp_path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "America/New_York"))
    admin = AdminService(repository)
    try:
        meal, _ = repository.create_meal(_secret_meal(), idempotency_key="admin-secret")
        assert admin.profile().timezone == "America/New_York"
        assert admin.set_timezone("Europe/London").timezone == "Europe/London"
        assert repository.get_meal(meal.id).timezone == "America/New_York"
    finally:
        repository.close()


def test_doctor_is_healthy_and_does_not_disclose_meal_content(tmp_path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    try:
        repository.create_meal(_secret_meal(), idempotency_key="doctor-secret")
        report = AdminService(repository).doctor()
        rendered = str(report.to_dict())
        assert report.integrity_status == "ok"
        assert report.timezone_valid is True
        assert report.json_supported is True
        assert report.backup_supported is True
        assert report.meal_count == 1
        assert "SECRET-" not in rendered
    finally:
        repository.close()


def test_backup_is_consistent_integrity_checked_private_and_overwrite_safe(tmp_path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    try:
        repository.create_meal(_secret_meal(), idempotency_key="backup-secret")
        backup = tmp_path / "snapshots" / "calories.db"
        result = AdminService(repository).backup(backup, overwrite=False)
        assert result.integrity_status == "ok"
        assert result.output_path == backup
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600
        connection = sqlite3.connect(backup)
        try:
            assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert connection.execute("SELECT COUNT(*) FROM meals").fetchone()[0] == 1
        finally:
            connection.close()
        with pytest.raises(ValidationError, match="already exists"):
            AdminService(repository).backup(backup, overwrite=False)
    finally:
        repository.close()
