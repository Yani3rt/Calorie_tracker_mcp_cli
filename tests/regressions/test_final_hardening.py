import json
import os
import sqlite3
import subprocess
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.application.exports import ExportService
from calorie_tracker.application.meals import MealService
from calorie_tracker.application.summaries import SummaryService
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import StorageError, ValidationError
from calorie_tracker.domain.models import (
    Confidence,
    Goal,
    MealDraft,
    MealItemDraft,
    MealPatch,
    MealType,
)
from calorie_tracker.ports.repository import MealFilter

CLI = Path(__file__).parents[2] / ".venv" / "bin" / "calorie-tracker"


def _clock(instant: datetime):
    return lambda: instant


def _item(*, calories: int = 100) -> MealItemDraft:
    return MealItemDraft(
        name="Rice",
        quantity="1 bowl",
        estimated_calories=calories,
        estimated_protein_g=Decimal("5.0"),
        confidence=Confidence.MEDIUM,
        notes=None,
    )


def _draft(
    *,
    local_date: date = date(2026, 7, 17),
    local_time: time | None = time(12, 0),
    calories: int = 100,
) -> MealDraft:
    return MealDraft(
        local_date=local_date,
        local_time=local_time,
        meal_type=MealType.LUNCH,
        meal_label="Rice bowl",
        items=(_item(calories=calories),),
        estimated_total_calories=calories,
        estimated_total_protein_g=Decimal("5.0"),
        confidence=Confidence.MEDIUM,
        raw_text="Rice bowl",
        notes=None,
    )


@pytest.mark.parametrize("target_kind", ["direct", "hardlink", "wal", "shm"])
def test_export_rejects_database_and_live_storage_aliases_without_changing_bytes(
    tmp_path: Path, target_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "calories.db"
    repository = SQLiteRepository.open(Settings(database, "UTC"))
    repository.create_meal(_draft(), idempotency_key="protected-export")
    repository.connection.execute("PRAGMA wal_checkpoint(FULL)")

    if target_kind == "direct":
        output = database
    elif target_kind == "hardlink":
        output = tmp_path / "database-alias.json"
        os.link(database, output)
    else:
        sidecar = Path(f"{database}-{target_kind}")
        assert sidecar.exists()
        output = sidecar

    def fail_if_write_is_reached(*args, **kwargs):
        raise AssertionError("export reached its write path for protected SQLite storage")

    monkeypatch.setattr(ExportService, "_write_private", fail_if_write_is_reached)
    before = database.read_bytes()
    with pytest.raises(ValidationError, match="database|SQLite"):
        ExportService(repository).export_meals("json", MealFilter(limit=10), output, overwrite=True)
    assert database.read_bytes() == before
    assert repository.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


@pytest.mark.parametrize("target_kind", ["direct", "hardlink"])
def test_cli_export_rejects_database_alias_without_changing_database_bytes(
    tmp_path: Path, target_kind: str
) -> None:
    database = tmp_path / "calories.db"
    repository = SQLiteRepository.open(Settings(database, "UTC"))
    repository.create_meal(_draft(), idempotency_key="cli-protected-export")
    repository.connection.execute("PRAGMA wal_checkpoint(FULL)")
    repository.close()
    output = database
    if target_kind == "hardlink":
        output = tmp_path / "alias.json"
        os.link(database, output)
    before = database.read_bytes()

    completed = subprocess.run(
        [
            str(CLI),
            "--db",
            str(database),
            "export",
            "--output-path",
            str(output),
            "--overwrite",
        ],
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 2
    assert json.loads(completed.stdout)["error"]["code"] == "validation_error"
    assert database.read_bytes() == before
    with sqlite3.connect(database) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("SELECT COUNT(*) FROM meals").fetchone()[0] == 1


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
@pytest.mark.parametrize("use_hardlink_alias", [False, True], ids=["direct", "hardlink"])
def test_backup_rejects_all_live_sqlite_storage_destinations(
    tmp_path: Path,
    suffix: str,
    use_hardlink_alias: bool,
) -> None:
    database = tmp_path / "calories.db"
    repository = SQLiteRepository.open(Settings(database, "UTC"))
    repository.create_meal(_draft(), idempotency_key=f"protected-backup-{suffix}")
    protected = Path(f"{database}{suffix}")
    if suffix == "-journal":
        repository.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        repository.connection.execute("PRAGMA journal_mode = DELETE")
        database_before = database.read_bytes()
        repository.connection.execute("BEGIN IMMEDIATE")
        repository.connection.execute(
            "UPDATE profile_settings SET timezone = ?",
            ("Etc/UTC",),
        )
    else:
        database_before = database.read_bytes()
    assert protected.exists()
    output = protected
    if use_hardlink_alias:
        output = tmp_path / f"alias-{suffix.removeprefix('-') or 'database'}.db"
        os.link(protected, output)

    if suffix == "-journal":
        with pytest.raises(ValidationError, match="database|SQLite"):
            repository.backup_database(output, overwrite=True)
        repository.connection.execute("ROLLBACK")
    else:
        completed = subprocess.run(
            [
                str(CLI),
                "--db",
                str(database),
                "db",
                "backup",
                str(output),
                "--overwrite",
            ],
            text=True,
            capture_output=True,
            check=False,
        )

        assert completed.returncode == 2
        assert json.loads(completed.stdout)["error"]["code"] == "validation_error"
    assert database.read_bytes() == database_before
    assert repository.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert repository.connection.execute("SELECT COUNT(*) FROM meals").fetchone()[0] == 1
    with sqlite3.connect(database) as reader:
        assert reader.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert reader.execute("SELECT COUNT(*) FROM meals").fetchone()[0] == 1


def test_backup_rechecks_sidecar_alias_immediately_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "calories.db"
    repository = SQLiteRepository.open(Settings(database, "UTC"))
    repository.create_meal(_draft(), idempotency_key="backup-sidecar-publication-race")
    wal = Path(f"{database}-wal")
    assert wal.exists()
    output = tmp_path / "backup.db"
    original_verify = repository._verify_reserved_file

    def create_protected_alias_after_staging(*args, **kwargs) -> None:
        original_verify(*args, **kwargs)
        os.link(wal, output)

    monkeypatch.setattr(repository, "_verify_reserved_file", create_protected_alias_after_staging)

    with pytest.raises(ValidationError, match="database|SQLite"):
        repository.backup_database(output, overwrite=True)

    assert os.path.samefile(output, wal)
    assert repository.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    with sqlite3.connect(database) as reader:
        assert reader.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert reader.execute("SELECT COUNT(*) FROM meals").fetchone()[0] == 1


def test_backup_fails_if_public_parent_is_replaced_during_sqlite_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    repository.create_meal(_draft(), idempotency_key="backup-parent-race")
    parent = tmp_path / "snapshots"
    output = parent / "backup.db"
    displaced = tmp_path / "displaced"
    real_connect = sqlite3.connect
    raced = False

    def racing_connect(path, *args, **kwargs):
        nonlocal raced
        if not raced and ".backup-" in str(path):
            parent.rename(displaced)
            parent.mkdir()
            parsed = urlparse(str(path))
            replacement_staging = Path(unquote(parsed.path))
            replacement_staging.touch()
            raced = True
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr(
        "calorie_tracker.adapters.sqlite_repository.sqlite3.connect", racing_connect
    )
    with pytest.raises(StorageError):
        repository.backup_database(output, overwrite=False)

    assert not output.exists()
    assert not (displaced / "backup.db").exists()
    assert not list(displaced.glob(".backup-*.tmp"))


def test_meal_hydration_uses_one_read_snapshot_across_parent_and_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(tmp_path / "calories.db", "UTC")
    reader = SQLiteRepository.open(settings)
    writer = SQLiteRepository.open(settings)
    original, _ = reader.create_meal(_draft(), idempotency_key="snapshot-meal")
    original_mapper = reader._meal_from_row
    raced = False

    def race_after_parent(row):
        nonlocal raced
        if not raced:
            raced = True
            writer.update_meal(
                original.id,
                original.revision,
                MealPatch(
                    items=(_item(calories=200),),
                    estimated_total_calories=200,
                ),
            )
        return original_mapper(row)

    monkeypatch.setattr(reader, "_meal_from_row", race_after_parent)
    observed = reader.get_meal(original.id)

    assert observed.revision == 1
    assert observed.estimated_total_calories == 100
    assert observed.items[0].estimated_calories == 100
    assert reader.connection.in_transaction is False


def test_summary_goals_and_aggregates_share_one_read_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(tmp_path / "calories.db", "UTC")
    reader = SQLiteRepository.open(settings)
    writer = SQLiteRepository.open(settings)
    day = date(2026, 7, 17)
    reader.create_meal(_draft(local_date=day), idempotency_key="summary-snapshot")
    original_goal_lookup = reader.goal_for_date
    raced = False

    def race_before_goal(on_date: date):
        nonlocal raced
        if not raced:
            raced = True
            writer.add_goal(
                Goal(
                    day,
                    2_000,
                    Decimal("100.0"),
                    datetime(2026, 7, 17, tzinfo=UTC),
                )
            )
        return original_goal_lookup(on_date)

    monkeypatch.setattr(reader, "goal_for_date", race_before_goal)
    summary = SummaryService(reader).get_summary(day, day)

    assert summary.days[0].meal_count == 1
    assert summary.days[0].goal is None
    assert reader.connection.in_transaction is False


def test_idempotent_replay_precedes_timezone_and_future_date_validation(tmp_path: Path) -> None:
    database = tmp_path / "calories.db"
    late_clock = _clock(datetime(2026, 7, 20, tzinfo=UTC))
    repository = SQLiteRepository.open(Settings(database, "UTC"), clock=late_clock)
    service = MealService(repository)
    draft = _draft(local_date=date(2026, 3, 8), local_time=time(2, 30))
    original = service.log_meal("timezone-replay", draft)
    repository.set_timezone("America/New_York")

    replay = service.log_meal("timezone-replay", draft)

    assert replay.meal == original.meal
    assert replay.replayed is True
    assert replay.warnings == ("Idempotent replay returned the existing meal.",)


def test_profile_local_future_date_validation_handles_timezone_midnight_edges(
    tmp_path: Path,
) -> None:
    instant = datetime(2026, 7, 18, 1, 0, tzinfo=UTC)
    los_angeles = SQLiteRepository.open(
        Settings(tmp_path / "la.db", "America/Los_Angeles"), clock=_clock(instant)
    )
    tokyo = SQLiteRepository.open(
        Settings(tmp_path / "tokyo.db", "Asia/Tokyo"), clock=_clock(instant)
    )

    MealService(los_angeles).log_meal(
        "la-current", _draft(local_date=date(2026, 7, 17), local_time=None)
    )
    with pytest.raises(ValidationError, match="future"):
        MealService(los_angeles).log_meal(
            "la-future", _draft(local_date=date(2026, 7, 18), local_time=None)
        )
    tokyo_result = MealService(tokyo).log_meal(
        "tokyo-current", _draft(local_date=date(2026, 7, 18), local_time=None)
    )
    assert tokyo_result.meal.local_date == date(2026, 7, 18)


def test_update_rejects_future_date_but_existing_future_creation_can_replay(
    tmp_path: Path,
) -> None:
    database = tmp_path / "calories.db"
    later = SQLiteRepository.open(
        Settings(database, "UTC"), clock=_clock(datetime(2026, 7, 21, tzinfo=UTC))
    )
    draft = _draft(local_date=date(2026, 7, 20), local_time=None)
    created = MealService(later).log_meal("future-row", draft)
    later.close()
    earlier = SQLiteRepository.open(
        Settings(database, "UTC"), clock=_clock(datetime(2026, 7, 18, tzinfo=UTC))
    )

    replay = MealService(earlier).log_meal("future-row", draft)
    assert replay.meal == created.meal
    with pytest.raises(ValidationError, match="future"):
        MealService(earlier).update_meal(
            created.meal.id,
            created.meal.revision,
            MealPatch(local_date=date(2026, 7, 19)),
        )
