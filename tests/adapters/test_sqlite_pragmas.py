import stat

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.config import Settings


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
