import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import StorageError, ValidationError
from calorie_tracker.ports.repository import Profile

_INITIAL_MIGRATION_VERSION = 1
_INITIAL_MIGRATION_NAME = "001_initial"


class SQLiteRepository:
    def __init__(self, connection: sqlite3.Connection, settings: Settings) -> None:
        self.connection = connection
        self._settings = settings

    @classmethod
    def open(cls, settings: Settings) -> "SQLiteRepository":
        cls._validate_timezone(settings.initial_timezone)
        try:
            cls._prepare_database_path(settings.db_path)
            connection = sqlite3.connect(settings.db_path, isolation_level=None)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA busy_timeout = 5000")
            os.chmod(settings.db_path, 0o600)
            repository = cls(connection, settings)
            repository.initialize()
            return repository
        except sqlite3.Error as error:
            raise StorageError() from error

    @staticmethod
    def _prepare_database_path(db_path: Path) -> None:
        db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(db_path.parent, 0o700)

    @staticmethod
    def _validate_timezone(timezone: str) -> None:
        try:
            ZoneInfo(timezone)
        except (TypeError, ZoneInfoNotFoundError):
            raise ValidationError("Timezone is invalid.") from None

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    @staticmethod
    def _initial_migration_statements() -> tuple[str, ...]:
        migration_path = Path(__file__).with_name("migrations") / "001_initial.sql"
        return tuple(
            statement.strip()
            for statement in migration_path.read_text(encoding="utf-8").split(";")
            if statement.strip()
        )

    def initialize(self) -> None:
        try:
            current_version = self.connection.execute("PRAGMA user_version").fetchone()[0]
            if current_version > _INITIAL_MIGRATION_VERSION:
                raise StorageError()
            if current_version == 0:
                self.connection.execute("BEGIN IMMEDIATE")
                try:
                    for statement in self._initial_migration_statements():
                        self.connection.execute(statement)
                    self.connection.execute(
                        "INSERT INTO schema_migrations "
                        "(version, name, applied_at) VALUES (?, ?, ?)",
                        (_INITIAL_MIGRATION_VERSION, _INITIAL_MIGRATION_NAME, self._now()),
                    )
                    self.connection.execute("PRAGMA user_version = 1")
                    self.connection.execute("COMMIT")
                except sqlite3.Error:
                    self.connection.execute("ROLLBACK")
                    raise
            self._ensure_profile()
        except StorageError:
            raise
        except sqlite3.Error as error:
            raise StorageError() from error

    def _ensure_profile(self) -> None:
        now = self._now()
        self.connection.execute(
            """
            INSERT INTO profile_settings (singleton_id, timezone, created_at, updated_at)
            VALUES (1, ?, ?, ?)
            ON CONFLICT(singleton_id) DO NOTHING
            """,
            (self._settings.initial_timezone, now, now),
        )

    def profile(self) -> Profile:
        try:
            row = self.connection.execute(
                "SELECT timezone FROM profile_settings WHERE singleton_id = 1"
            ).fetchone()
        except sqlite3.Error as error:
            raise StorageError() from error
        if row is None:
            raise StorageError()
        return Profile(timezone=str(row["timezone"]))

    def set_timezone(self, timezone: str) -> Profile:
        self._validate_timezone(timezone)
        try:
            updated_at = self._now()
            self.connection.execute(
                "UPDATE profile_settings SET timezone = ?, updated_at = ? WHERE singleton_id = 1",
                (timezone, updated_at),
            )
        except sqlite3.Error as error:
            raise StorageError() from error
        return self.profile()

    def close(self) -> None:
        self.connection.close()
