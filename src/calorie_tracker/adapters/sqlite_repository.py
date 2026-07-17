import base64
import binascii
import json
import os
import sqlite3
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import (
    IdempotencyConflict,
    NotFoundError,
    RevisionConflict,
    StorageError,
    ValidationError,
)
from calorie_tracker.domain.fingerprint import creation_fingerprint
from calorie_tracker.domain.models import (
    Confidence,
    Meal,
    MealDraft,
    MealItem,
    MealItemDraft,
    MealPatch,
    MealType,
    RevisionAction,
)
from calorie_tracker.domain.time import normalize_meal_time
from calorie_tracker.ports.repository import (
    MealFilter,
    Page,
    Profile,
    RevisionRecord,
)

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
            connection.create_function(
                "unicode_casefold", 1, cls._unicode_casefold, deterministic=True
            )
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
    def _unicode_casefold(value: str | None) -> str:
        return value.casefold() if value is not None else ""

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

    @staticmethod
    def _protein_to_milligrams(value: Decimal) -> int:
        return int(value * 1000)

    @staticmethod
    def _protein_from_milligrams(value: int) -> Decimal:
        return Decimal(value) / Decimal(1000)

    def create_meal(
        self, draft: MealDraft, *, idempotency_key: str
    ) -> tuple[Meal, bool]:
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
                return meal, True

            meal_time = normalize_meal_time(
                draft.local_date,
                draft.local_time,
                self.profile().timezone,
            ).value
            meal_id = str(uuid4())
            changed_at = self._now()
            self.connection.execute(
                """
                INSERT INTO meals (
                    id, idempotency_key, request_fingerprint, local_date, local_time,
                    occurred_at_utc, timezone, meal_type, meal_label,
                    estimated_total_calories, estimated_total_protein_mg, confidence,
                    raw_text, notes, revision, created_at, updated_at, deleted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, NULL)
                """,
                (
                    meal_id,
                    key,
                    fingerprint,
                    meal_time.local_date.isoformat(),
                    meal_time.local_time.isoformat()
                    if meal_time.local_time is not None
                    else None,
                    meal_time.occurred_at_utc.isoformat()
                    if meal_time.occurred_at_utc is not None
                    else None,
                    meal_time.timezone,
                    draft.meal_type.value,
                    draft.meal_label,
                    draft.estimated_total_calories,
                    self._protein_to_milligrams(draft.estimated_total_protein_g),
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
                        self._protein_to_milligrams(item.estimated_protein_g),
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
            return meal, False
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
                "(m.local_date, COALESCE(m.local_time, ''), m.created_at, m.id) "
                "> (?, ?, ?, ?)"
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

    def update_meal(
        self, meal_id: str, expected_revision: int, patch: MealPatch
    ) -> Meal:
        self._validate_expected_revision(expected_revision)
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            current = self._current_meal_for_mutation(meal_id)
            self._check_revision(current, expected_revision)
            if current.deleted_at is not None:
                raise ValidationError("Deleted meals cannot be updated.")

            draft = patch.merge(current)
            meal_time = normalize_meal_time(
                draft.local_date, draft.local_time, current.timezone
            ).value
            changed_at = self._now()
            revision = current.revision + 1
            self.connection.execute(
                """
                UPDATE meals SET
                    local_date = ?, local_time = ?, occurred_at_utc = ?,
                    meal_type = ?, meal_label = ?, estimated_total_calories = ?,
                    estimated_total_protein_mg = ?, confidence = ?, raw_text = ?,
                    notes = ?, revision = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    meal_time.local_date.isoformat(),
                    meal_time.local_time.isoformat()
                    if meal_time.local_time is not None
                    else None,
                    meal_time.occurred_at_utc.isoformat()
                    if meal_time.occurred_at_utc is not None
                    else None,
                    draft.meal_type.value,
                    draft.meal_label,
                    draft.estimated_total_calories,
                    self._protein_to_milligrams(draft.estimated_total_protein_g),
                    draft.confidence.value,
                    draft.raw_text,
                    draft.notes,
                    revision,
                    changed_at,
                    meal_id,
                ),
            )
            if patch.replaces_items:
                self.connection.execute(
                    "DELETE FROM meal_items WHERE meal_id = ?", (meal_id,)
                )
                self._insert_items(meal_id, draft.items)
            updated = self._current_meal_for_mutation(meal_id)
            self._insert_revision(updated, RevisionAction.UPDATED, changed_at)
            self.connection.execute("COMMIT")
            return updated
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
        row = self.connection.execute(
            "SELECT * FROM meals WHERE id = ?", (meal_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError("Meal", meal_id)
        return self._meal_from_row(row)

    def _insert_items(
        self, meal_id: str, items: tuple[MealItemDraft, ...]
    ) -> None:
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
                    self._protein_to_milligrams(item.estimated_protein_g),
                    item.confidence.value,
                    item.notes,
                ),
            )

    def _insert_revision(
        self, meal: Meal, action: RevisionAction, changed_at: str
    ) -> None:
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
                estimated_protein_g=self._protein_from_milligrams(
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
            estimated_total_protein_g=self._protein_from_milligrams(
                int(row["estimated_total_protein_mg"])
            ),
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
