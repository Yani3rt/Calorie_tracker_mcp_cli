import sqlite3
from pathlib import Path

import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import ConfigurationError


def test_initialize_applies_v2_initial_schema_once(tmp_path: Path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "v2.db", "UTC"))
    try:
        repository.initialize()
        row = repository.connection.execute(
            "SELECT version, name FROM schema_migrations"
        ).fetchone()
        assert tuple(row) == (2, "002_initial_v2")
        assert repository.connection.execute("PRAGMA user_version").fetchone()[0] == 2
    finally:
        repository.close()


def test_v2_refuses_v1_without_mutating_it(tmp_path: Path) -> None:
    db = tmp_path / "v1.db"
    connection = sqlite3.connect(db)
    connection.execute("CREATE TABLE sentinel (value TEXT NOT NULL)")
    connection.execute("INSERT INTO sentinel VALUES ('preserve-me')")
    connection.execute("PRAGMA user_version = 1")
    connection.commit()
    connection.close()
    original_bytes = db.read_bytes()

    with pytest.raises(ConfigurationError, match=r"version 1.*version 2.*new.*path"):
        SQLiteRepository.open(Settings(db, "UTC"))

    assert db.read_bytes() == original_bytes
    assert not any(Path(f"{db}{suffix}").exists() for suffix in ("-wal", "-shm", "-journal"))
    verification = sqlite3.connect(db)
    try:
        assert verification.execute("PRAGMA user_version").fetchone()[0] == 1
        assert verification.execute("SELECT value FROM sentinel").fetchone()[0] == "preserve-me"
        assert verification.execute(
            "SELECT COUNT(*) FROM sqlite_schema WHERE name = 'profile_settings'"
        ).fetchone()[0] == 0
    finally:
        verification.close()
