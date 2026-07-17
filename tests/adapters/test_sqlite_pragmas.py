import sqlite3
import stat

import pytest

from calorie_tracker.adapters import sqlite_repository
from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import StorageError


def test_open_configures_sqlite_and_private_storage(tmp_path):
    db_path = tmp_path / "private" / "calories.db"
    repository = SQLiteRepository.open(Settings(db_path=db_path, initial_timezone="UTC"))
    try:
        connection = repository.connection

        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert stat.S_IMODE(db_path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
    finally:
        repository.close()


@pytest.mark.parametrize("close_raises", [False, True])
def test_failed_open_closes_once_without_masking_original_error(
    tmp_path, monkeypatch, close_raises: bool
) -> None:
    original_connect = sqlite3.connect

    class TrackingConnection(sqlite3.Connection):
        close_calls = 0

        def close(self) -> None:
            self.close_calls += 1
            super().close()
            if close_raises:
                raise RuntimeError("close failure must not mask WAL failure")

    connections: list[TrackingConnection] = []

    def tracked_connect(*args, **kwargs) -> TrackingConnection:
        connection = original_connect(*args, **kwargs, factory=TrackingConnection)
        connections.append(connection)
        return connection

    def fail_wal(_connection: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("primary WAL failure")

    monkeypatch.setattr(sqlite_repository.sqlite3, "connect", tracked_connect)
    monkeypatch.setattr(SQLiteRepository, "_enable_wal", staticmethod(fail_wal))

    with pytest.raises(StorageError) as raised:
        SQLiteRepository.open(Settings(tmp_path / "failed.db", "UTC"))

    assert isinstance(raised.value.__cause__, sqlite3.OperationalError)
    assert str(raised.value.__cause__) == "primary WAL failure"
    assert len(connections) == 1
    assert connections[0].close_calls == 1
