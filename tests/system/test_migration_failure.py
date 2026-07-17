import sqlite3
from pathlib import Path

import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import StorageError


def test_failing_migration_rolls_back_version_record_and_schema(
    tmp_path: Path, monkeypatch
) -> None:
    db = tmp_path / "migration-failure.db"
    connection = sqlite3.connect(db, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        ) STRICT
        """
    )
    repository = SQLiteRepository(connection, Settings(db, "UTC"))
    monkeypatch.setattr(
        SQLiteRepository,
        "_initial_migration_statements",
        staticmethod(
            lambda: (
                "CREATE TABLE partial_feature (id INTEGER PRIMARY KEY) STRICT",
                "PRAGMA user_version = 1",
                "INSERT INTO table_that_does_not_exist VALUES (1)",
            )
        ),
    )

    with pytest.raises(StorageError):
        repository.initialize()

    assert connection.in_transaction is False
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 0
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM sqlite_schema WHERE name = 'partial_feature'"
        ).fetchone()[0]
        == 0
    )
    repository.close()
