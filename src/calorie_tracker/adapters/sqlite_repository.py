import base64
import binascii
import json
import os
import sqlite3
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import (
    ConfigurationError,
    IdempotencyConflict,
    NotFoundError,
    RevisionConflict,
    StorageError,
    ValidationError,
)
from calorie_tracker.domain.fingerprint import creation_fingerprint
from calorie_tracker.domain.models import (
    Confidence,
    Goal,
    Meal,
    MealDraft,
    MealItem,
    MealItemDraft,
    MealPatch,
    MealType,
    RevisionAction,
)
from calorie_tracker.domain.time import normalize_meal_time, validate_not_future
from calorie_tracker.ports.repository import (
    AggregateRow,
    DatabaseDiagnostics,
    MealFilter,
    MealWriteResult,
    Page,
    Profile,
    RevisionRecord,
    SummaryAggregateRows,
)
from calorie_tracker.private_files import secure_parent

_SCHEMA_VERSION = 2
_INITIAL_MIGRATION_NAME = "002_initial_v2"
_INITIAL_MIGRATION_FILE = "002_initial_v2.sql"


class SQLiteRepository:
    def __init__(
        self,
        connection: sqlite3.Connection,
        settings: Settings,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.connection = connection
        self._settings = settings
        self._clock = clock or self._system_clock
        database_status = os.stat(settings.db_path)
        self._database_identity = (database_status.st_dev, database_status.st_ino)

    @classmethod
    def open(
        cls,
        settings: Settings,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> "SQLiteRepository":
        cls._validate_timezone(settings.initial_timezone)
        connection: sqlite3.Connection | None = None
        try:
            cls._prepare_database_path(settings.db_path)
            connection = sqlite3.connect(settings.db_path, isolation_level=None)
            cls._assert_supported_schema_version(connection)
            connection.row_factory = sqlite3.Row
            connection.create_function(
                "unicode_casefold", 1, cls._unicode_casefold, deterministic=True
            )
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            cls._enable_wal(connection)
            os.chmod(settings.db_path, 0o600)
            repository = cls(connection, settings, clock)
            repository.initialize()
            return repository
        except sqlite3.Error as error:
            cls._close_failed_connection(connection)
            raise StorageError() from error
        except BaseException:
            cls._close_failed_connection(connection)
            raise

    @staticmethod
    def _close_failed_connection(connection: sqlite3.Connection | None) -> None:
        if connection is None:
            return
        with suppress(Exception):
            connection.close()

    @staticmethod
    def _enable_wal(connection: sqlite3.Connection) -> None:
        deadline = monotonic() + 5
        while True:
            try:
                connection.execute("PRAGMA journal_mode = WAL")
                return
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                    raise
                if monotonic() >= deadline:
                    raise
                sleep(0.01)

    @staticmethod
    def _assert_supported_schema_version(connection: sqlite3.Connection) -> None:
        current_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if current_version not in {0, _SCHEMA_VERSION}:
            raise ConfigurationError(
                f"Database schema version {current_version} is incompatible with required "
                f"version {_SCHEMA_VERSION}. Configure CALORIE_TRACKER_DB to a new database path; "
                "the existing database was not modified."
            )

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
    def _system_clock() -> datetime:
        return datetime.now(UTC)

    def _current_instant(self) -> datetime:
        current = self._clock()
        if not isinstance(current, datetime) or current.tzinfo is None:
            raise ValidationError("Clock must return an aware datetime.")
        return current.astimezone(UTC)

    def _now(self) -> str:
        return self._current_instant().isoformat()

    @contextmanager
    def read_snapshot(self) -> Iterator[None]:
        """Keep all statements in one logical read on a single SQLite snapshot."""
        owns_transaction = not self.connection.in_transaction
        try:
            if owns_transaction:
                self.connection.execute("BEGIN")
            yield
            if owns_transaction and self.connection.in_transaction:
                self.connection.execute("COMMIT")
        except sqlite3.Error as error:
            if owns_transaction:
                self._rollback_if_needed()
            raise StorageError() from error
        except BaseException:
            if owns_transaction:
                self._rollback_if_needed()
            raise

    def assert_export_destination_safe(
        self,
        output_path: Path,
        parent_descriptor: int,
        leaf_name: str,
    ) -> None:
        self._assert_protected_storage_destination_safe(
            output_path,
            parent_descriptor,
            leaf_name,
            operation="Export",
        )

    def _assert_protected_storage_destination_safe(
        self,
        output_path: Path,
        parent_descriptor: int,
        leaf_name: str,
        *,
        operation: str,
    ) -> None:
        database_path = Path(os.path.abspath(os.fspath(self._settings.db_path.expanduser())))
        protected_paths = tuple(
            Path(f"{database_path}{suffix}") for suffix in ("", "-wal", "-shm", "-journal")
        )
        if output_path in protected_paths:
            raise ValidationError(
                f"{operation} path must differ from the SQLite database and sidecars."
            )

        try:
            destination_status = os.stat(
                leaf_name,
                dir_fd=parent_descriptor,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            return
        protected_identities = self._protected_storage_identities(protected_paths)
        if (destination_status.st_dev, destination_status.st_ino) in protected_identities:
            raise ValidationError(
                f"{operation} path must differ from the SQLite database and sidecars."
            )

    def assert_export_descriptor_safe(self, descriptor: int) -> None:
        database_path = Path(os.path.abspath(os.fspath(self._settings.db_path.expanduser())))
        protected_paths = tuple(
            Path(f"{database_path}{suffix}") for suffix in ("", "-wal", "-shm", "-journal")
        )
        status = os.fstat(descriptor)
        if (status.st_dev, status.st_ino) in self._protected_storage_identities(protected_paths):
            raise ValidationError("Export path must differ from the SQLite database and sidecars.")

    def _protected_storage_identities(
        self, protected_paths: tuple[Path, ...]
    ) -> set[tuple[int, int]]:
        identities = {self._database_identity}
        for path in protected_paths[1:]:
            try:
                status = os.stat(path, follow_symlinks=False)
            except FileNotFoundError:
                continue
            identities.add((status.st_dev, status.st_ino))
        return identities

    @staticmethod
    def _unicode_casefold(value: str | None) -> str:
        return value.casefold() if value is not None else ""

    @staticmethod
    def _initial_migration_statements() -> tuple[str, ...]:
        migration_path = Path(__file__).with_name("migrations") / _INITIAL_MIGRATION_FILE
        return tuple(
            statement.strip()
            for statement in migration_path.read_text(encoding="utf-8").split(";")
            if statement.strip()
        )

    def initialize(self) -> None:
        try:
            self._assert_supported_schema_version(self.connection)
            current_version = self.connection.execute("PRAGMA user_version").fetchone()[0]
            if current_version == 0:
                self.connection.execute("BEGIN IMMEDIATE")
                try:
                    self._assert_supported_schema_version(self.connection)
                    current_version = self.connection.execute("PRAGMA user_version").fetchone()[0]
                    if current_version == 0:
                        for statement in self._initial_migration_statements():
                            self.connection.execute(statement)
                        self.connection.execute(
                            "INSERT INTO schema_migrations "
                            "(version, name, applied_at) VALUES (?, ?, ?)",
                            (_SCHEMA_VERSION, _INITIAL_MIGRATION_NAME, self._now()),
                        )
                        self.connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
                    self.connection.execute("COMMIT")
                except (ConfigurationError, StorageError, sqlite3.Error):
                    self._rollback_if_needed()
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

    def add_goal(self, goal: Goal) -> Goal:
        try:
            self.connection.execute(
                """
                INSERT INTO goal_history (
                    effective_from_date, daily_calorie_target,
                    daily_protein_target_mg, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    goal.effective_from_date.isoformat(),
                    goal.daily_calorie_target,
                    self._grams_to_milligrams(goal.daily_protein_g_target),
                    goal.created_at.isoformat(),
                ),
            )
        except sqlite3.IntegrityError as error:
            if self._goal_exists(goal.effective_from_date):
                raise ValidationError("Goals already exist for this effective date.") from None
            raise StorageError() from error
        except sqlite3.Error as error:
            raise StorageError() from error
        return goal

    def _goal_exists(self, effective_from_date: date) -> bool:
        try:
            return (
                self.connection.execute(
                    "SELECT 1 FROM goal_history WHERE effective_from_date = ?",
                    (effective_from_date.isoformat(),),
                ).fetchone()
                is not None
            )
        except sqlite3.Error:
            return False

    def goal_for_date(self, on_date: date) -> Goal | None:
        try:
            row = self.connection.execute(
                """
                SELECT * FROM goal_history
                WHERE effective_from_date <= ?
                ORDER BY effective_from_date DESC
                LIMIT 1
                """,
                (on_date.isoformat(),),
            ).fetchone()
        except sqlite3.Error as error:
            raise StorageError() from error
        return self._goal_from_row(row) if row is not None else None

    def list_goal_history(self) -> tuple[Goal, ...]:
        try:
            rows = self.connection.execute(
                "SELECT * FROM goal_history ORDER BY effective_from_date"
            ).fetchall()
        except sqlite3.Error as error:
            raise StorageError() from error
        return tuple(self._goal_from_row(row) for row in rows)

    def summary_aggregates(self, start_date: date, end_date: date) -> SummaryAggregateRows:
        with self.read_snapshot():
            return self._summary_aggregates_in_snapshot(start_date, end_date)

    def _summary_aggregates_in_snapshot(
        self, start_date: date, end_date: date
    ) -> SummaryAggregateRows:
        parameters = (start_date.isoformat(), end_date.isoformat())
        base = "deleted_at IS NULL AND local_date >= ? AND local_date <= ?"
        try:
            daily_rows = self.connection.execute(
                f"""
                SELECT local_date, NULL AS category, COUNT(*) AS meal_count,
                       COALESCE(SUM(estimated_total_calories), 0) AS total_calories,
                       COALESCE(SUM(estimated_total_protein_mg), 0) AS total_protein_mg,
                       COALESCE(SUM(COALESCE(estimated_total_carbohydrate_mg, 0)), 0)
                           AS total_carbohydrate_mg,
                       COALESCE(SUM(COALESCE(estimated_total_fat_mg, 0)), 0)
                           AS total_fat_mg,
                       COALESCE(SUM(COALESCE(estimated_total_fiber_mg, 0)), 0)
                           AS total_fiber_mg,
                       COALESCE(SUM(COALESCE(estimated_total_sugar_mg, 0)), 0)
                           AS total_sugar_mg,
                       COALESCE(SUM(COALESCE(estimated_total_sodium_mg, 0)), 0)
                           AS total_sodium_mg
                FROM meals WHERE {base}
                GROUP BY local_date ORDER BY local_date
                """,  # noqa: S608
                parameters,
            ).fetchall()
            meal_type_rows = self.connection.execute(
                f"""
                SELECT local_date, meal_type AS category, COUNT(*) AS meal_count,
                       COALESCE(SUM(estimated_total_calories), 0) AS total_calories,
                       COALESCE(SUM(estimated_total_protein_mg), 0) AS total_protein_mg,
                       COALESCE(SUM(COALESCE(estimated_total_carbohydrate_mg, 0)), 0)
                           AS total_carbohydrate_mg,
                       COALESCE(SUM(COALESCE(estimated_total_fat_mg, 0)), 0)
                           AS total_fat_mg,
                       COALESCE(SUM(COALESCE(estimated_total_fiber_mg, 0)), 0)
                           AS total_fiber_mg,
                       COALESCE(SUM(COALESCE(estimated_total_sugar_mg, 0)), 0)
                           AS total_sugar_mg,
                       COALESCE(SUM(COALESCE(estimated_total_sodium_mg, 0)), 0)
                           AS total_sodium_mg
                FROM meals WHERE {base}
                GROUP BY local_date, meal_type ORDER BY local_date, meal_type
                """,  # noqa: S608
                parameters,
            ).fetchall()
            confidence_rows = self.connection.execute(
                f"""
                SELECT local_date, confidence AS category, COUNT(*) AS meal_count,
                       COALESCE(SUM(estimated_total_calories), 0) AS total_calories,
                       COALESCE(SUM(estimated_total_protein_mg), 0) AS total_protein_mg,
                       COALESCE(SUM(COALESCE(estimated_total_carbohydrate_mg, 0)), 0)
                           AS total_carbohydrate_mg,
                       COALESCE(SUM(COALESCE(estimated_total_fat_mg, 0)), 0)
                           AS total_fat_mg,
                       COALESCE(SUM(COALESCE(estimated_total_fiber_mg, 0)), 0)
                           AS total_fiber_mg,
                       COALESCE(SUM(COALESCE(estimated_total_sugar_mg, 0)), 0)
                           AS total_sugar_mg,
                       COALESCE(SUM(COALESCE(estimated_total_sodium_mg, 0)), 0)
                           AS total_sodium_mg
                FROM meals WHERE {base}
                GROUP BY local_date, confidence ORDER BY local_date, confidence
                """,  # noqa: S608
                parameters,
            ).fetchall()
        except sqlite3.Error as error:
            raise StorageError() from error
        return SummaryAggregateRows(
            daily=tuple(self._aggregate_from_row(row) for row in daily_rows),
            meal_types=tuple(self._aggregate_from_row(row) for row in meal_type_rows),
            confidences=tuple(self._aggregate_from_row(row) for row in confidence_rows),
        )

    def diagnostics(self) -> DatabaseDiagnostics:
        try:
            schema_version = int(self.connection.execute("PRAGMA user_version").fetchone()[0])
            migration_count = int(
                self.connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
            )
            meal_count = int(self.connection.execute("SELECT COUNT(*) FROM meals").fetchone()[0])
            active_meal_count = int(
                self.connection.execute(
                    "SELECT COUNT(*) FROM meals WHERE deleted_at IS NULL"
                ).fetchone()[0]
            )
            goal_count = int(
                self.connection.execute("SELECT COUNT(*) FROM goal_history").fetchone()[0]
            )
            integrity_status = str(self.connection.execute("PRAGMA integrity_check").fetchone()[0])
            json_supported = self.connection.execute("SELECT json_valid('{}')").fetchone()[0] == 1
            strict_tables_supported = sqlite3.sqlite_version_info >= (3, 37, 0)
            profile = self.profile()
            try:
                ZoneInfo(profile.timezone)
                timezone_valid = True
            except (TypeError, ZoneInfoNotFoundError):
                timezone_valid = False
            database_path = self._settings.db_path.resolve()
            return DatabaseDiagnostics(
                database_path=database_path,
                database_mode=os.stat(database_path).st_mode & 0o777,
                sqlite_version=sqlite3.sqlite_version,
                schema_version=schema_version,
                migration_count=migration_count,
                meal_count=meal_count,
                active_meal_count=active_meal_count,
                goal_count=goal_count,
                integrity_status=integrity_status,
                timezone=profile.timezone,
                timezone_valid=timezone_valid,
                json_supported=bool(json_supported),
                strict_tables_supported=strict_tables_supported,
                backup_supported=hasattr(self.connection, "backup"),
                database_writable=os.access(database_path, os.W_OK),
            )
        except sqlite3.Error as error:
            raise StorageError() from error
        except OSError as error:
            raise StorageError() from error

    def backup_database(self, output_path: Path, *, overwrite: bool) -> str:
        with secure_parent(output_path, operation="Backup") as secured:
            destination = secured.absolute_path
            self._assert_protected_storage_destination_safe(
                destination,
                secured.descriptor,
                secured.leaf_name,
                operation="Backup",
            )
            if self._leaf_exists(secured.descriptor, secured.leaf_name) and not overwrite:
                raise ValidationError("Backup file already exists.")

            staging_name = f".backup-{uuid4().hex}.tmp"
            staging_descriptor = self._reserve_private_file(secured.descriptor, staging_name)
            staging_path = self._sqlite_staging_path(
                secured.descriptor,
                destination.parent,
                staging_name,
            )
            placed = False
            succeeded = False
            try:
                staging_uri = f"{staging_path.as_uri()}?mode=rw&nofollow=1"
                target = sqlite3.connect(staging_uri, uri=True)
                try:
                    self._verify_path_matches_descriptor(staging_path, staging_descriptor)
                    self.connection.backup(target)
                    integrity_status = str(target.execute("PRAGMA integrity_check").fetchone()[0])
                finally:
                    target.close()
                if integrity_status != "ok":
                    raise StorageError()
                self._verify_reserved_file(secured.descriptor, staging_name, staging_descriptor)
                self._verify_public_parent(destination.parent, secured.descriptor)
                os.fsync(staging_descriptor)
                self._assert_protected_storage_destination_safe(
                    destination,
                    secured.descriptor,
                    secured.leaf_name,
                    operation="Backup",
                )
                self._place_backup(
                    secured.descriptor,
                    staging_name,
                    secured.leaf_name,
                    overwrite=overwrite,
                )
                placed = True
                self._verify_placed_file(
                    secured.descriptor,
                    secured.leaf_name,
                    staging_descriptor,
                )
                self._verify_public_parent(destination.parent, secured.descriptor)
                succeeded = True
                return integrity_status
            except ValidationError:
                raise
            except (OSError, sqlite3.Error) as error:
                raise StorageError() from error
            finally:
                if placed and not succeeded:
                    self._remove_if_same_file(
                        secured.descriptor,
                        secured.leaf_name,
                        staging_descriptor,
                    )
                os.close(staging_descriptor)
                self._cleanup_staging_files(secured.descriptor, staging_name)

    @staticmethod
    def _sqlite_staging_path(
        parent_descriptor: int,
        public_parent: Path,
        staging_name: str,
    ) -> Path:
        if sys.platform.startswith("linux"):
            descriptor_root = Path("/proc/self/fd") / str(parent_descriptor)
            if not descriptor_root.is_dir():
                raise StorageError()
            return descriptor_root / staging_name
        return public_parent / staging_name

    @staticmethod
    def _verify_path_matches_descriptor(path: Path, descriptor: int) -> None:
        path_status = os.stat(path, follow_symlinks=False)
        descriptor_status = os.fstat(descriptor)
        if (
            not stat.S_ISREG(path_status.st_mode)
            or path_status.st_dev != descriptor_status.st_dev
            or path_status.st_ino != descriptor_status.st_ino
        ):
            raise StorageError()

    @staticmethod
    def _verify_public_parent(public_parent: Path, parent_descriptor: int) -> None:
        public_status = os.stat(public_parent, follow_symlinks=False)
        descriptor_status = os.fstat(parent_descriptor)
        if (
            not stat.S_ISDIR(public_status.st_mode)
            or public_status.st_dev != descriptor_status.st_dev
            or public_status.st_ino != descriptor_status.st_ino
        ):
            raise StorageError()

    @staticmethod
    def _verify_placed_file(
        parent_descriptor: int,
        leaf_name: str,
        staging_descriptor: int,
    ) -> None:
        placed_status = os.stat(
            leaf_name,
            dir_fd=parent_descriptor,
            follow_symlinks=False,
        )
        staging_status = os.fstat(staging_descriptor)
        if (
            placed_status.st_dev != staging_status.st_dev
            or placed_status.st_ino != staging_status.st_ino
        ):
            raise StorageError()

    @staticmethod
    def _remove_if_same_file(
        parent_descriptor: int,
        leaf_name: str,
        descriptor: int,
    ) -> None:
        try:
            leaf_status = os.stat(
                leaf_name,
                dir_fd=parent_descriptor,
                follow_symlinks=False,
            )
            descriptor_status = os.fstat(descriptor)
            if (
                leaf_status.st_dev == descriptor_status.st_dev
                and leaf_status.st_ino == descriptor_status.st_ino
            ):
                os.unlink(leaf_name, dir_fd=parent_descriptor)
                os.fsync(parent_descriptor)
        except OSError:
            pass

    @staticmethod
    def _leaf_exists(parent_descriptor: int, leaf_name: str) -> bool:
        try:
            os.stat(leaf_name, dir_fd=parent_descriptor, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return True

    @staticmethod
    def _reserve_private_file(parent_descriptor: int, staging_name: str) -> int:
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(
            staging_name,
            flags,
            0o600,
            dir_fd=parent_descriptor,
        )
        try:
            os.fchmod(descriptor, 0o600)
        except OSError:
            os.close(descriptor)
            with suppress(OSError):
                os.unlink(staging_name, dir_fd=parent_descriptor)
            raise
        return descriptor

    @staticmethod
    def _verify_reserved_file(
        parent_descriptor: int, staging_name: str, staging_descriptor: int
    ) -> None:
        reserved_status = os.fstat(staging_descriptor)
        current_status = os.stat(
            staging_name,
            dir_fd=parent_descriptor,
            follow_symlinks=False,
        )
        if (
            not stat.S_ISREG(current_status.st_mode)
            or reserved_status.st_dev != current_status.st_dev
            or reserved_status.st_ino != current_status.st_ino
        ):
            raise StorageError()

    @staticmethod
    def _place_backup(
        parent_descriptor: int,
        staging_name: str,
        leaf_name: str,
        *,
        overwrite: bool,
    ) -> None:
        try:
            if overwrite:
                try:
                    leaf_status = os.stat(
                        leaf_name,
                        dir_fd=parent_descriptor,
                        follow_symlinks=False,
                    )
                except FileNotFoundError:
                    leaf_status = None
                if leaf_status is not None and stat.S_ISLNK(leaf_status.st_mode):
                    raise ValidationError("Backup output path must not contain symbolic links.")
                os.replace(
                    staging_name,
                    leaf_name,
                    src_dir_fd=parent_descriptor,
                    dst_dir_fd=parent_descriptor,
                )
            else:
                os.link(
                    staging_name,
                    leaf_name,
                    src_dir_fd=parent_descriptor,
                    dst_dir_fd=parent_descriptor,
                    follow_symlinks=False,
                )
                os.unlink(staging_name, dir_fd=parent_descriptor)
            os.fsync(parent_descriptor)
        except FileExistsError:
            raise ValidationError("Backup file already exists.") from None

    @staticmethod
    def _cleanup_staging_files(parent_descriptor: int, staging_name: str) -> None:
        for suffix in ("", "-journal", "-wal", "-shm"):
            with suppress(OSError):
                os.unlink(f"{staging_name}{suffix}", dir_fd=parent_descriptor)

    @classmethod
    def _goal_from_row(cls, row: sqlite3.Row) -> Goal:
        return Goal(
            effective_from_date=date.fromisoformat(str(row["effective_from_date"])),
            daily_calorie_target=int(row["daily_calorie_target"]),
            daily_protein_g_target=cls._grams_from_milligrams(
                int(row["daily_protein_target_mg"])
            ),
            created_at=datetime.fromisoformat(str(row["created_at"])),
        )

    @staticmethod
    def _aggregate_from_row(row: sqlite3.Row) -> AggregateRow:
        return AggregateRow(
            local_date=date.fromisoformat(str(row["local_date"])),
            category=str(row["category"]) if row["category"] is not None else None,
            meal_count=int(row["meal_count"]),
            total_calories=int(row["total_calories"]),
            total_protein_mg=int(row["total_protein_mg"]),
            total_carbohydrate_mg=int(row["total_carbohydrate_mg"]),
            total_fat_mg=int(row["total_fat_mg"]),
            total_fiber_mg=int(row["total_fiber_mg"]),
            total_sugar_mg=int(row["total_sugar_mg"]),
            total_sodium_mg=int(row["total_sodium_mg"]),
        )

    @staticmethod
    def _grams_to_milligrams(value: Decimal) -> int:
        return int(value * 1000)

    @classmethod
    def _optional_grams_to_milligrams(cls, value: Decimal | None) -> int | None:
        return None if value is None else cls._grams_to_milligrams(value)

    @staticmethod
    def _grams_from_milligrams(value: int) -> Decimal:
        return Decimal(value) / Decimal(1000)

    @classmethod
    def _optional_grams_from_milligrams(cls, value: int | None) -> Decimal | None:
        return None if value is None else cls._grams_from_milligrams(int(value))

    def create_meal(self, draft: MealDraft, *, idempotency_key: str) -> tuple[Meal, bool]:
        result, replayed = self.create_meal_mutation(draft, idempotency_key=idempotency_key)
        return result.meal, replayed

    def create_meal_mutation(
        self, draft: MealDraft, *, idempotency_key: str
    ) -> tuple[MealWriteResult, bool]:
        fingerprint = creation_fingerprint(draft, idempotency_key)
        key = idempotency_key.strip()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            existing = self.connection.execute(
                "SELECT * FROM meals WHERE idempotency_key = ?", (key,)
            ).fetchone()
            if existing is not None:
                if str(existing["request_fingerprint"]) != fingerprint:
                    raise IdempotencyConflict(key)
                meal = self._meal_from_row(existing)
                self.connection.execute("COMMIT")
                return MealWriteResult(meal), True

            current_instant = self._current_instant()
            time_result = normalize_meal_time(
                draft.local_date,
                draft.local_time,
                self.profile().timezone,
                now=current_instant,
            )
            meal_time = time_result.value
            validate_not_future(
                meal_time.local_date,
                meal_time.timezone,
                current_instant,
            )
            meal_id = str(uuid4())
            changed_at = self._now()
            self.connection.execute(
                """
                INSERT INTO meals (
                    id, idempotency_key, request_fingerprint, local_date, local_time,
                    occurred_at_utc, timezone, meal_type, meal_label,
                    estimated_total_calories, estimated_total_protein_mg,
                    estimated_total_carbohydrate_mg, estimated_total_fat_mg,
                    estimated_total_fiber_mg, estimated_total_sugar_mg,
                    estimated_total_sodium_mg, confidence, raw_text, notes,
                    revision, created_at, updated_at, deleted_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    1, ?, ?, NULL
                )
                """,
                (
                    meal_id,
                    key,
                    fingerprint,
                    meal_time.local_date.isoformat(),
                    meal_time.local_time.isoformat() if meal_time.local_time is not None else None,
                    meal_time.occurred_at_utc.isoformat()
                    if meal_time.occurred_at_utc is not None
                    else None,
                    meal_time.timezone,
                    draft.meal_type.value,
                    draft.meal_label,
                    draft.estimated_total_calories,
                    self._grams_to_milligrams(draft.estimated_total_protein_g),
                    self._optional_grams_to_milligrams(
                        draft.estimated_total_carbohydrate_g
                    ),
                    self._optional_grams_to_milligrams(draft.estimated_total_fat_g),
                    self._optional_grams_to_milligrams(draft.estimated_total_fiber_g),
                    self._optional_grams_to_milligrams(draft.estimated_total_sugar_g),
                    draft.estimated_total_sodium_mg,
                    draft.confidence.value,
                    draft.raw_text,
                    draft.notes,
                    changed_at,
                    changed_at,
                ),
            )
            for position, item in enumerate(draft.items):
                self.connection.execute(
                    """
                    INSERT INTO meal_items (
                        id, meal_id, position, name, quantity, estimated_calories,
                        estimated_protein_mg, confidence, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid4()),
                        meal_id,
                        position,
                        item.name,
                        item.quantity,
                        item.estimated_calories,
                        self._grams_to_milligrams(item.estimated_protein_g),
                        item.confidence.value,
                        item.notes,
                    ),
                )
            inserted = self.connection.execute(
                "SELECT * FROM meals WHERE id = ?", (meal_id,)
            ).fetchone()
            if inserted is None:
                raise sqlite3.IntegrityError("inserted meal could not be loaded")
            meal = self._meal_from_row(inserted)
            snapshot_json = json.dumps(
                meal.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
            self.connection.execute(
                """
                INSERT INTO meal_revisions
                    (meal_id, revision, action, snapshot_json, changed_at)
                VALUES (?, 1, 'created', ?, ?)
                """,
                (meal_id, snapshot_json, changed_at),
            )
            self.connection.execute("COMMIT")
            return MealWriteResult(meal, time_result.warnings), False
        except IdempotencyConflict:
            self._rollback_if_needed()
            raise
        except sqlite3.Error as error:
            self._rollback_if_needed()
            raise StorageError() from error
        except Exception:
            self._rollback_if_needed()
            raise

    def _rollback_if_needed(self) -> None:
        if self.connection.in_transaction:
            self.connection.execute("ROLLBACK")

    def get_meal(self, meal_id: str, *, include_deleted: bool = False) -> Meal:
        with self.read_snapshot():
            return self._get_meal_in_snapshot(meal_id, include_deleted=include_deleted)

    def _get_meal_in_snapshot(self, meal_id: str, *, include_deleted: bool) -> Meal:
        sql = "SELECT * FROM meals WHERE id = ?"
        if not include_deleted:
            sql += " AND deleted_at IS NULL"
        try:
            row = self.connection.execute(sql, (meal_id,)).fetchone()
        except sqlite3.Error as error:
            raise StorageError() from error
        if row is None:
            raise NotFoundError("Meal", meal_id)
        return self._meal_from_row(row)

    def list_meals(self, filters: MealFilter) -> Page[Meal]:
        with self.read_snapshot():
            return self._list_meals_in_snapshot(filters)

    def _list_meals_in_snapshot(self, filters: MealFilter) -> Page[Meal]:
        clauses: list[str] = []
        parameters: list[object] = []
        if not filters.include_deleted:
            clauses.append("m.deleted_at IS NULL")
        if filters.start_date is not None:
            clauses.append("m.local_date >= ?")
            parameters.append(filters.start_date.isoformat())
        if filters.end_date is not None:
            clauses.append("m.local_date <= ?")
            parameters.append(filters.end_date.isoformat())
        if filters.meal_type is not None:
            clauses.append("m.meal_type = ?")
            parameters.append(filters.meal_type.value)
        if filters.confidence is not None:
            clauses.append("m.confidence = ?")
            parameters.append(filters.confidence.value)
        if filters.search is not None:
            clauses.append(
                """(
                    instr(unicode_casefold(m.raw_text), unicode_casefold(?)) > 0
                    OR instr(
                        unicode_casefold(COALESCE(m.meal_label, '')),
                        unicode_casefold(?)
                    ) > 0
                    OR EXISTS (
                        SELECT 1 FROM meal_items search_items
                        WHERE search_items.meal_id = m.id
                          AND instr(
                              unicode_casefold(search_items.name),
                              unicode_casefold(?)
                          ) > 0
                    )
                )"""
            )
            parameters.extend((filters.search, filters.search, filters.search))

        base_where = " AND ".join(clauses) if clauses else "1 = 1"
        cursor_values = self._decode_cursor(filters.cursor) if filters.cursor else None
        page_clauses = list(clauses)
        page_parameters = list(parameters)
        if cursor_values is not None:
            page_clauses.append(
                "(m.local_date, COALESCE(m.local_time, ''), m.created_at, m.id) > (?, ?, ?, ?)"
            )
            page_parameters.extend(cursor_values)
        page_where = " AND ".join(page_clauses) if page_clauses else "1 = 1"

        try:
            total = int(
                self.connection.execute(
                    f"SELECT COUNT(*) FROM meals m WHERE {base_where}",  # noqa: S608
                    parameters,
                ).fetchone()[0]
            )
            rows = self.connection.execute(
                f"""
                SELECT m.* FROM meals m
                WHERE {page_where}
                ORDER BY m.local_date, COALESCE(m.local_time, ''), m.created_at, m.id
                LIMIT ?
                """,  # noqa: S608
                (*page_parameters, filters.limit + 1),
            ).fetchall()
        except sqlite3.Error as error:
            raise StorageError() from error

        has_more = len(rows) > filters.limit
        visible_rows = rows[: filters.limit]
        meals = tuple(self._meal_from_row(row) for row in visible_rows)
        next_cursor = None
        if has_more and visible_rows:
            next_cursor = self._encode_cursor(visible_rows[-1])
        return Page(meals, total, filters.limit, next_cursor)

    @staticmethod
    def _validate_expected_revision(expected_revision: int) -> None:
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValidationError("Expected revision must be a positive integer.")

    @staticmethod
    def _check_revision(meal: Meal, expected_revision: int) -> None:
        if meal.revision != expected_revision:
            raise RevisionConflict(expected_revision, meal.revision)

    def update_meal(self, meal_id: str, expected_revision: int, patch: MealPatch) -> Meal:
        return self.update_meal_mutation(meal_id, expected_revision, patch).meal

    def update_meal_mutation(
        self, meal_id: str, expected_revision: int, patch: MealPatch
    ) -> MealWriteResult:
        self._validate_expected_revision(expected_revision)
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            current = self._current_meal_for_mutation(meal_id)
            self._check_revision(current, expected_revision)
            if current.deleted_at is not None:
                raise ValidationError("Deleted meals cannot be updated.")

            draft = patch.merge(current)
            current_instant = self._current_instant()
            time_result = normalize_meal_time(
                draft.local_date,
                draft.local_time,
                current.timezone,
                now=current_instant,
            )
            meal_time = time_result.value
            validate_not_future(meal_time.local_date, current.timezone, current_instant)
            changed_at = self._now()
            revision = current.revision + 1
            self.connection.execute(
                """
                UPDATE meals SET
                    local_date = ?, local_time = ?, occurred_at_utc = ?,
                    meal_type = ?, meal_label = ?, estimated_total_calories = ?,
                    estimated_total_protein_mg = ?, estimated_total_carbohydrate_mg = ?,
                    estimated_total_fat_mg = ?, estimated_total_fiber_mg = ?,
                    estimated_total_sugar_mg = ?, estimated_total_sodium_mg = ?,
                    confidence = ?, raw_text = ?, notes = ?, revision = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    meal_time.local_date.isoformat(),
                    meal_time.local_time.isoformat() if meal_time.local_time is not None else None,
                    meal_time.occurred_at_utc.isoformat()
                    if meal_time.occurred_at_utc is not None
                    else None,
                    draft.meal_type.value,
                    draft.meal_label,
                    draft.estimated_total_calories,
                    self._grams_to_milligrams(draft.estimated_total_protein_g),
                    self._optional_grams_to_milligrams(
                        draft.estimated_total_carbohydrate_g
                    ),
                    self._optional_grams_to_milligrams(draft.estimated_total_fat_g),
                    self._optional_grams_to_milligrams(draft.estimated_total_fiber_g),
                    self._optional_grams_to_milligrams(draft.estimated_total_sugar_g),
                    draft.estimated_total_sodium_mg,
                    draft.confidence.value,
                    draft.raw_text,
                    draft.notes,
                    revision,
                    changed_at,
                    meal_id,
                ),
            )
            if patch.replaces_items:
                self.connection.execute("DELETE FROM meal_items WHERE meal_id = ?", (meal_id,))
                self._insert_items(meal_id, draft.items)
            updated = self._current_meal_for_mutation(meal_id)
            self._insert_revision(updated, RevisionAction.UPDATED, changed_at)
            self.connection.execute("COMMIT")
            return MealWriteResult(updated, time_result.warnings)
        except sqlite3.Error as error:
            self._rollback_if_needed()
            raise StorageError() from error
        except Exception:
            self._rollback_if_needed()
            raise

    def delete_meal(self, meal_id: str, expected_revision: int) -> Meal:
        return self._set_deleted_state(
            meal_id,
            expected_revision,
            deleted=True,
            action=RevisionAction.DELETED,
        )

    def restore_meal(self, meal_id: str, expected_revision: int) -> Meal:
        return self._set_deleted_state(
            meal_id,
            expected_revision,
            deleted=False,
            action=RevisionAction.RESTORED,
        )

    def _set_deleted_state(
        self,
        meal_id: str,
        expected_revision: int,
        *,
        deleted: bool,
        action: RevisionAction,
    ) -> Meal:
        self._validate_expected_revision(expected_revision)
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            current = self._current_meal_for_mutation(meal_id)
            self._check_revision(current, expected_revision)
            if deleted and current.deleted_at is not None:
                raise ValidationError("Meal is already deleted.")
            if not deleted and current.deleted_at is None:
                raise ValidationError("Meal is not deleted.")

            changed_at = self._now()
            deleted_at = changed_at if deleted else None
            self.connection.execute(
                """
                UPDATE meals
                SET deleted_at = ?, revision = ?, updated_at = ?
                WHERE id = ?
                """,
                (deleted_at, current.revision + 1, changed_at, meal_id),
            )
            updated = self._current_meal_for_mutation(meal_id)
            self._insert_revision(updated, action, changed_at)
            self.connection.execute("COMMIT")
            return updated
        except sqlite3.Error as error:
            self._rollback_if_needed()
            raise StorageError() from error
        except Exception:
            self._rollback_if_needed()
            raise

    def _current_meal_for_mutation(self, meal_id: str) -> Meal:
        row = self.connection.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
        if row is None:
            raise NotFoundError("Meal", meal_id)
        return self._meal_from_row(row)

    def _insert_items(self, meal_id: str, items: tuple[MealItemDraft, ...]) -> None:
        for position, item in enumerate(items):
            self.connection.execute(
                """
                INSERT INTO meal_items (
                    id, meal_id, position, name, quantity, estimated_calories,
                    estimated_protein_mg, confidence, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid4()),
                    meal_id,
                    position,
                    item.name,
                    item.quantity,
                    item.estimated_calories,
                    self._grams_to_milligrams(item.estimated_protein_g),
                    item.confidence.value,
                    item.notes,
                ),
            )

    def _insert_revision(self, meal: Meal, action: RevisionAction, changed_at: str) -> None:
        snapshot_json = json.dumps(
            meal.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        self.connection.execute(
            """
            INSERT INTO meal_revisions
                (meal_id, revision, action, snapshot_json, changed_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (meal.id, meal.revision, action.value, snapshot_json, changed_at),
        )

    def get_history(
        self, meal_id: str, *, include_snapshots: bool = False
    ) -> tuple[RevisionRecord, ...]:
        if not isinstance(include_snapshots, bool):
            raise ValidationError("include_snapshots must be a boolean.")
        try:
            meal_exists = self.connection.execute(
                "SELECT 1 FROM meals WHERE id = ?", (meal_id,)
            ).fetchone()
            if meal_exists is None:
                raise NotFoundError("Meal", meal_id)
            rows = self.connection.execute(
                """
                SELECT meal_id, revision, action, snapshot_json, changed_at
                FROM meal_revisions
                WHERE meal_id = ?
                ORDER BY revision
                """,
                (meal_id,),
            ).fetchall()
            records: list[RevisionRecord] = []
            for row in rows:
                snapshot: dict[str, object] | None = None
                if include_snapshots:
                    parsed = json.loads(str(row["snapshot_json"]))
                    if not isinstance(parsed, dict):
                        raise ValueError("revision snapshot must be an object")
                    snapshot = parsed
                records.append(
                    RevisionRecord(
                        meal_id=str(row["meal_id"]),
                        revision=int(row["revision"]),
                        action=RevisionAction(str(row["action"])),
                        changed_at=datetime.fromisoformat(str(row["changed_at"])),
                        snapshot=snapshot,
                    )
                )
            return tuple(records)
        except NotFoundError:
            raise
        except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError) as error:
            raise StorageError() from error

    @staticmethod
    def _encode_cursor(row: sqlite3.Row) -> str:
        payload = [
            str(row["local_date"]),
            str(row["local_time"] or ""),
            str(row["created_at"]),
            str(row["id"]),
        ]
        encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
        return base64.urlsafe_b64encode(encoded).decode().rstrip("=")

    @staticmethod
    def _decode_cursor(cursor: str) -> tuple[str, str, str, str]:
        try:
            padded = cursor + "=" * (-len(cursor) % 4)
            decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
            payload = json.loads(decoded)
            if (
                not isinstance(payload, list)
                or len(payload) != 4
                or not all(isinstance(value, str) for value in payload)
            ):
                raise ValueError
            date.fromisoformat(payload[0])
            if payload[1]:
                time.fromisoformat(payload[1])
            created_at = datetime.fromisoformat(payload[2])
            if created_at.tzinfo is None or created_at.utcoffset() != UTC.utcoffset(created_at):
                raise ValueError
            UUID(payload[3])
        except (ValueError, TypeError, json.JSONDecodeError, binascii.Error):
            raise ValidationError("Meal list cursor is invalid.") from None
        return payload[0], payload[1], payload[2], payload[3]

    def _meal_from_row(self, row: sqlite3.Row) -> Meal:
        try:
            item_rows = self.connection.execute(
                "SELECT * FROM meal_items WHERE meal_id = ? ORDER BY position",
                (row["id"],),
            ).fetchall()
        except sqlite3.Error as error:
            raise StorageError() from error
        items = tuple(
            MealItem(
                id=str(item["id"]),
                meal_id=str(item["meal_id"]),
                position=int(item["position"]),
                name=str(item["name"]),
                quantity=str(item["quantity"]),
                estimated_calories=int(item["estimated_calories"]),
                estimated_protein_g=self._grams_from_milligrams(
                    int(item["estimated_protein_mg"])
                ),
                confidence=Confidence(str(item["confidence"])),
                notes=str(item["notes"]) if item["notes"] is not None else None,
            )
            for item in item_rows
        )
        return Meal(
            id=str(row["id"]),
            idempotency_key=str(row["idempotency_key"]),
            local_date=date.fromisoformat(str(row["local_date"])),
            local_time=time.fromisoformat(str(row["local_time"]))
            if row["local_time"] is not None
            else None,
            occurred_at_utc=datetime.fromisoformat(str(row["occurred_at_utc"]))
            if row["occurred_at_utc"] is not None
            else None,
            timezone=str(row["timezone"]),
            meal_type=MealType(str(row["meal_type"])),
            meal_label=str(row["meal_label"]) if row["meal_label"] is not None else None,
            items=items,
            estimated_total_calories=int(row["estimated_total_calories"]),
            estimated_total_protein_g=self._grams_from_milligrams(
                int(row["estimated_total_protein_mg"])
            ),
            estimated_total_carbohydrate_g=self._optional_grams_from_milligrams(
                row["estimated_total_carbohydrate_mg"]
            ),
            estimated_total_fat_g=self._optional_grams_from_milligrams(
                row["estimated_total_fat_mg"]
            ),
            estimated_total_fiber_g=self._optional_grams_from_milligrams(
                row["estimated_total_fiber_mg"]
            ),
            estimated_total_sugar_g=self._optional_grams_from_milligrams(
                row["estimated_total_sugar_mg"]
            ),
            estimated_total_sodium_mg=int(row["estimated_total_sodium_mg"])
            if row["estimated_total_sodium_mg"] is not None
            else None,
            confidence=Confidence(str(row["confidence"])),
            raw_text=str(row["raw_text"]),
            notes=str(row["notes"]) if row["notes"] is not None else None,
            revision=int(row["revision"]),
            created_at=datetime.fromisoformat(str(row["created_at"])),
            updated_at=datetime.fromisoformat(str(row["updated_at"])),
            deleted_at=datetime.fromisoformat(str(row["deleted_at"]))
            if row["deleted_at"] is not None
            else None,
        )

    def close(self) -> None:
        self.connection.close()
