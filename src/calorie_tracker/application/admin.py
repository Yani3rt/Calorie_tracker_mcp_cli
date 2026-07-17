from dataclasses import dataclass
from pathlib import Path

from calorie_tracker.domain.errors import ValidationError
from calorie_tracker.ports.repository import Profile, Repository
from calorie_tracker.private_files import absolute_path


@dataclass(frozen=True, slots=True)
class DoctorReport:
    database_path: Path
    database_mode: str
    sqlite_version: str
    schema_version: int
    migration_count: int
    meal_count: int
    active_meal_count: int
    goal_count: int
    integrity_status: str
    timezone: str
    timezone_valid: bool
    json_supported: bool
    strict_tables_supported: bool
    backup_supported: bool
    database_writable: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "database_path": str(self.database_path),
            "database_mode": self.database_mode,
            "sqlite_version": self.sqlite_version,
            "schema_version": self.schema_version,
            "migration_count": self.migration_count,
            "meal_count": self.meal_count,
            "active_meal_count": self.active_meal_count,
            "goal_count": self.goal_count,
            "integrity_status": self.integrity_status,
            "timezone": self.timezone,
            "timezone_valid": self.timezone_valid,
            "json_supported": self.json_supported,
            "strict_tables_supported": self.strict_tables_supported,
            "backup_supported": self.backup_supported,
            "database_writable": self.database_writable,
        }


@dataclass(frozen=True, slots=True)
class BackupResult:
    output_path: Path
    integrity_status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "output_path": str(self.output_path),
            "integrity_status": self.integrity_status,
        }


class AdminService:
    def __init__(self, repository: Repository) -> None:
        self._repository = repository

    def profile(self) -> Profile:
        return self._repository.profile()

    def set_timezone(self, timezone: str) -> Profile:
        return self._repository.set_timezone(timezone)

    def doctor(self) -> DoctorReport:
        diagnostics = self._repository.diagnostics()
        return DoctorReport(
            database_path=diagnostics.database_path,
            database_mode=f"{diagnostics.database_mode:04o}",
            sqlite_version=diagnostics.sqlite_version,
            schema_version=diagnostics.schema_version,
            migration_count=diagnostics.migration_count,
            meal_count=diagnostics.meal_count,
            active_meal_count=diagnostics.active_meal_count,
            goal_count=diagnostics.goal_count,
            integrity_status=diagnostics.integrity_status,
            timezone=diagnostics.timezone,
            timezone_valid=diagnostics.timezone_valid,
            json_supported=diagnostics.json_supported,
            strict_tables_supported=diagnostics.strict_tables_supported,
            backup_supported=diagnostics.backup_supported,
            database_writable=diagnostics.database_writable,
        )

    def backup(self, output_path: Path, *, overwrite: bool = False) -> BackupResult:
        if not isinstance(output_path, Path):
            raise ValidationError("Backup output path is invalid.")
        if type(overwrite) is not bool:
            raise ValidationError("overwrite must be a boolean.")
        integrity_status = self._repository.backup_database(output_path, overwrite=overwrite)
        return BackupResult(absolute_path(output_path), integrity_status)
