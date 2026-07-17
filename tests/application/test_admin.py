import sqlite3
import stat
from datetime import date
from decimal import Decimal

import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.application.admin import AdminService
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import StorageError, ValidationError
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


@pytest.mark.parametrize("symlink_kind", ["leaf", "parent"])
def test_backup_rejects_dangling_leaf_and_symlink_parent(tmp_path, symlink_kind) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    try:
        redirected = tmp_path / "redirected.db"
        if symlink_kind == "leaf":
            backup = tmp_path / "backup.db"
            backup.symlink_to(redirected)
        else:
            real_parent = tmp_path / "real-parent"
            real_parent.mkdir()
            linked_parent = tmp_path / "linked-parent"
            linked_parent.symlink_to(real_parent, target_is_directory=True)
            backup = linked_parent / "backup.db"
        with pytest.raises(ValidationError, match="symbolic link"):
            AdminService(repository).backup(backup, overwrite=False)
        assert not redirected.exists()
        if symlink_kind == "parent":
            assert not (real_parent / "backup.db").exists()
    finally:
        repository.close()


def test_backup_preserves_existing_parent_mode(tmp_path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    try:
        parent = tmp_path / "shared"
        parent.mkdir(mode=0o755)
        parent.chmod(0o755)
        backup = parent / "backup.db"
        AdminService(repository).backup(backup)
        assert stat.S_IMODE(parent.stat().st_mode) == 0o755
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    finally:
        repository.close()


def test_backup_no_overwrite_is_atomic_against_competing_destination(tmp_path, monkeypatch) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    backup = tmp_path / "backup.db"
    real_connect = sqlite3.connect
    raced = False

    def racing_connect(path, *args, **kwargs):
        nonlocal raced
        if not raced:
            backup.write_text("competing owner", encoding="utf-8")
            raced = True
        return real_connect(path, *args, **kwargs)

    try:
        monkeypatch.setattr(
            "calorie_tracker.adapters.sqlite_repository.sqlite3.connect",
            racing_connect,
        )
        with pytest.raises(ValidationError, match="already exists"):
            AdminService(repository).backup(backup, overwrite=False)
        assert backup.read_text(encoding="utf-8") == "competing owner"
        assert not list(tmp_path.glob(".*backup*.tmp"))
    finally:
        repository.close()


def test_backup_validates_path_and_explicit_overwrite_flag(tmp_path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    admin = AdminService(repository)
    try:
        with pytest.raises(ValidationError, match="path"):
            admin.backup("backup.db")  # type: ignore[arg-type]
        with pytest.raises(ValidationError, match="overwrite"):
            admin.backup(tmp_path / "backup.db", overwrite="no")  # type: ignore[arg-type]
        assert not (tmp_path / "backup.db").exists()
    finally:
        repository.close()


def test_backup_failure_cleans_staging_file(tmp_path, monkeypatch) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    real_connect = sqlite3.connect

    def failing_connect(path, *args, **kwargs):
        if ".backup-" in str(path):
            raise sqlite3.OperationalError("private database failure details")
        return real_connect(path, *args, **kwargs)

    try:
        monkeypatch.setattr(
            "calorie_tracker.adapters.sqlite_repository.sqlite3.connect",
            failing_connect,
        )
        with pytest.raises(StorageError, match="Storage operation failed"):
            AdminService(repository).backup(tmp_path / "backup.db")
        assert not list(tmp_path.glob(".backup-*.tmp"))
        assert not (tmp_path / "backup.db").exists()
    finally:
        repository.close()


def test_backup_reservation_failure_cleans_staging_file(tmp_path, monkeypatch) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))

    def failing_fchmod(descriptor, mode):
        raise OSError("private chmod failure details")

    try:
        monkeypatch.setattr(
            "calorie_tracker.adapters.sqlite_repository.os.fchmod",
            failing_fchmod,
        )
        with pytest.raises(StorageError, match="Storage operation failed"):
            AdminService(repository).backup(tmp_path / "backup.db")
        assert not list(tmp_path.glob(".backup-*.tmp"))
        assert not (tmp_path / "backup.db").exists()
    finally:
        repository.close()
