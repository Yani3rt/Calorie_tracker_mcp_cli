from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.config import Settings


def test_initialize_applies_initial_schema_once(tmp_path):
    repository = SQLiteRepository.open(
        Settings(db_path=tmp_path / "private" / "calories.db", initial_timezone="America/New_York")
    )
    try:
        repository.initialize()

        migration_count = repository.connection.execute(
            "SELECT COUNT(*) FROM schema_migrations"
        ).fetchone()[0]

        assert migration_count == 1
        assert repository.connection.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        repository.close()
