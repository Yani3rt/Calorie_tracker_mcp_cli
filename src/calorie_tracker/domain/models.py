from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import StrEnum
from typing import cast

from calorie_tracker.domain.errors import ValidationError

_PROTEIN_QUANTUM = Decimal("0.1")


class MealType(StrEnum):
    BREAKFAST = "breakfast"
    LUNCH = "lunch"
    DINNER = "dinner"
    SNACK = "snack"
    OTHER = "other"


class Confidence(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class RevisionAction(StrEnum):
    CREATED = "created"
    UPDATED = "updated"
    DELETED = "deleted"
    RESTORED = "restored"


def decimal_to_json_number(value: Decimal) -> float:
    """Return a JSON-compatible numeric representation of a quantized Decimal."""
    return float(value)


def _normalized_grams(value: Decimal, field: str, *, positive: bool = False) -> Decimal:
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be a decimal number.")
    try:
        protein = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValidationError(f"{field} must be a decimal number.") from None
    if not protein.is_finite():
        raise ValidationError(f"{field} must be finite.")
    if protein < 0:
        comparison = "positive" if positive else "non-negative"
        raise ValidationError(f"{field} must be {comparison}.")
    protein = protein.quantize(_PROTEIN_QUANTUM, rounding=ROUND_HALF_UP)
    if positive and protein <= 0:
        raise ValidationError(f"{field} must be positive.")
    return protein


def _optional_grams(value: Decimal | None, field: str) -> Decimal | None:
    return None if value is None else _normalized_grams(value, field)


def _non_negative_calories(value: int, field: str, *, positive: bool = False) -> int:
    if type(value) is not int:  # bool is an int subclass but is never a valid calorie value.
        raise ValidationError(f"{field} must be an integer.")
    if value < 0 or (positive and value <= 0):
        comparison = "positive" if positive else "non-negative"
        raise ValidationError(f"{field} must be {comparison}.")
    return value


def _optional_non_negative_integer(value: int | None, field: str) -> int | None:
    return None if value is None else _non_negative_calories(value, field)


def optional_decimal_to_json_number(value: Decimal | None) -> float | None:
    return decimal_to_json_number(value) if value is not None else None


def _required_text(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field.lower()} is required.")
    return value.strip()


def _optional_text(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{field.lower()} must be a string or null.")
    return value.strip() or None


def _freeform_text(value: str, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field.lower()} must be a string.")
    return value.strip()


def _require_enum(value: object, enum_type: type[StrEnum], field: str) -> None:
    if not isinstance(value, enum_type):
        raise ValidationError(f"{field.lower()} is invalid.")


def _require_date(value: date, field: str) -> None:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValidationError(f"{field} must be a date.")


def _require_local_time(value: time | None) -> None:
    if value is not None and (not isinstance(value, time) or value.tzinfo is not None):
        raise ValidationError("local time must be a naive time or null.")


def _require_utc_datetime(value: datetime | None, field: str) -> None:
    if value is None:
        return
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() != UTC.utcoffset(value)
    ):
        raise ValidationError(f"{field} must be an aware UTC datetime or null.")


def _datetime_to_dict(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


@dataclass(frozen=True, slots=True)
class MealItemDraft:
    name: str
    quantity: str
    estimated_calories: int
    estimated_protein_g: Decimal
    confidence: Confidence
    notes: str | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _required_text(self.name, "Item name"))
        object.__setattr__(self, "quantity", _required_text(self.quantity, "Item quantity"))
        object.__setattr__(
            self,
            "estimated_calories",
            _non_negative_calories(self.estimated_calories, "Item calories"),
        )
        object.__setattr__(
            self,
            "estimated_protein_g",
            _normalized_grams(self.estimated_protein_g, "Item protein"),
        )
        _require_enum(self.confidence, Confidence, "Item confidence")
        object.__setattr__(self, "notes", _optional_text(self.notes, "Item notes"))

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "quantity": self.quantity,
            "estimated_calories": self.estimated_calories,
            "estimated_protein_g": decimal_to_json_number(self.estimated_protein_g),
            "confidence": self.confidence.value,
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class MealDraft:
    local_date: date | None
    local_time: time | None
    meal_type: MealType
    meal_label: str | None
    items: tuple[MealItemDraft, ...]
    estimated_total_calories: int
    estimated_total_protein_g: Decimal
    confidence: Confidence
    raw_text: str
    notes: str | None
    estimated_total_carbohydrate_g: Decimal | None = None
    estimated_total_fat_g: Decimal | None = None
    estimated_total_fiber_g: Decimal | None = None
    estimated_total_sugar_g: Decimal | None = None
    estimated_total_sodium_mg: int | None = None

    def __post_init__(self) -> None:
        if self.local_date is not None:
            _require_date(self.local_date, "Local date")
        _require_local_time(self.local_time)
        _require_enum(self.meal_type, MealType, "Meal type")
        object.__setattr__(self, "meal_label", _optional_text(self.meal_label, "Meal label"))
        items = tuple(self.items)
        if not all(isinstance(item, MealItemDraft) for item in items):
            raise ValidationError("Meal items are invalid.")
        object.__setattr__(self, "items", items)
        object.__setattr__(
            self,
            "estimated_total_calories",
            _non_negative_calories(self.estimated_total_calories, "Meal calories"),
        )
        object.__setattr__(
            self,
            "estimated_total_protein_g",
            _normalized_grams(self.estimated_total_protein_g, "Meal protein"),
        )
        for field_name, label in (
            ("estimated_total_carbohydrate_g", "Meal carbohydrate"),
            ("estimated_total_fat_g", "Meal fat"),
            ("estimated_total_fiber_g", "Meal fiber"),
            ("estimated_total_sugar_g", "Meal sugar"),
        ):
            object.__setattr__(self, field_name, _optional_grams(getattr(self, field_name), label))
        object.__setattr__(
            self,
            "estimated_total_sodium_mg",
            _optional_non_negative_integer(self.estimated_total_sodium_mg, "Meal sodium"),
        )
        _require_enum(self.confidence, Confidence, "Meal confidence")
        object.__setattr__(self, "raw_text", _required_text(self.raw_text, "Raw text"))
        object.__setattr__(self, "notes", _optional_text(self.notes, "Meal notes"))

    def to_dict(self) -> dict[str, object]:
        return {
            "local_date": self.local_date.isoformat() if self.local_date is not None else None,
            "local_time": self.local_time.isoformat() if self.local_time is not None else None,
            "meal_type": self.meal_type.value,
            "meal_label": self.meal_label,
            "items": [item.to_dict() for item in self.items],
            "estimated_total_calories": self.estimated_total_calories,
            "estimated_total_protein_g": decimal_to_json_number(self.estimated_total_protein_g),
            "estimated_total_carbohydrate_g": optional_decimal_to_json_number(
                self.estimated_total_carbohydrate_g
            ),
            "estimated_total_fat_g": optional_decimal_to_json_number(self.estimated_total_fat_g),
            "estimated_total_fiber_g": optional_decimal_to_json_number(
                self.estimated_total_fiber_g
            ),
            "estimated_total_sugar_g": optional_decimal_to_json_number(
                self.estimated_total_sugar_g
            ),
            "estimated_total_sodium_mg": self.estimated_total_sodium_mg,
            "confidence": self.confidence.value,
            "raw_text": self.raw_text,
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class MealItem:
    id: str
    meal_id: str
    position: int
    name: str
    quantity: str
    estimated_calories: int
    estimated_protein_g: Decimal
    confidence: Confidence
    notes: str | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _required_text(self.id, "Item id"))
        object.__setattr__(self, "meal_id", _required_text(self.meal_id, "Meal id"))
        if type(self.position) is not int or self.position < 0:
            raise ValidationError("Item position must be a non-negative integer.")
        object.__setattr__(self, "name", _required_text(self.name, "Item name"))
        object.__setattr__(self, "quantity", _required_text(self.quantity, "Item quantity"))
        object.__setattr__(
            self,
            "estimated_calories",
            _non_negative_calories(self.estimated_calories, "Item calories"),
        )
        object.__setattr__(
            self,
            "estimated_protein_g",
            _normalized_grams(self.estimated_protein_g, "Item protein"),
        )
        _require_enum(self.confidence, Confidence, "Item confidence")
        object.__setattr__(self, "notes", _optional_text(self.notes, "Item notes"))

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "meal_id": self.meal_id,
            "position": self.position,
            "name": self.name,
            "quantity": self.quantity,
            "estimated_calories": self.estimated_calories,
            "estimated_protein_g": decimal_to_json_number(self.estimated_protein_g),
            "confidence": self.confidence.value,
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class Meal:
    id: str
    idempotency_key: str
    local_date: date
    local_time: time | None
    occurred_at_utc: datetime | None
    timezone: str
    meal_type: MealType
    meal_label: str | None
    items: tuple[MealItem, ...]
    estimated_total_calories: int
    estimated_total_protein_g: Decimal
    confidence: Confidence
    raw_text: str
    notes: str | None
    revision: int
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None
    estimated_total_carbohydrate_g: Decimal | None = None
    estimated_total_fat_g: Decimal | None = None
    estimated_total_fiber_g: Decimal | None = None
    estimated_total_sugar_g: Decimal | None = None
    estimated_total_sodium_mg: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _required_text(self.id, "Meal id"))
        object.__setattr__(
            self,
            "idempotency_key",
            _required_text(self.idempotency_key, "Idempotency key"),
        )
        _require_date(self.local_date, "Local date")
        _require_local_time(self.local_time)
        _require_utc_datetime(self.occurred_at_utc, "Occurred at")
        object.__setattr__(self, "timezone", _required_text(self.timezone, "Timezone"))
        _require_enum(self.meal_type, MealType, "Meal type")
        object.__setattr__(self, "meal_label", _optional_text(self.meal_label, "Meal label"))
        items = tuple(self.items)
        if not all(isinstance(item, MealItem) for item in items):
            raise ValidationError("Meal items are invalid.")
        object.__setattr__(self, "items", items)
        object.__setattr__(
            self,
            "estimated_total_calories",
            _non_negative_calories(self.estimated_total_calories, "Meal calories"),
        )
        object.__setattr__(
            self,
            "estimated_total_protein_g",
            _normalized_grams(self.estimated_total_protein_g, "Meal protein"),
        )
        for field_name, label in (
            ("estimated_total_carbohydrate_g", "Meal carbohydrate"),
            ("estimated_total_fat_g", "Meal fat"),
            ("estimated_total_fiber_g", "Meal fiber"),
            ("estimated_total_sugar_g", "Meal sugar"),
        ):
            object.__setattr__(self, field_name, _optional_grams(getattr(self, field_name), label))
        object.__setattr__(
            self,
            "estimated_total_sodium_mg",
            _optional_non_negative_integer(self.estimated_total_sodium_mg, "Meal sodium"),
        )
        _require_enum(self.confidence, Confidence, "Meal confidence")
        object.__setattr__(self, "raw_text", _required_text(self.raw_text, "Raw text"))
        object.__setattr__(self, "notes", _optional_text(self.notes, "Meal notes"))
        if type(self.revision) is not int or self.revision < 1:
            raise ValidationError("Meal revision must be a positive integer.")
        _require_utc_datetime(self.created_at, "Created at")
        _require_utc_datetime(self.updated_at, "Updated at")
        _require_utc_datetime(self.deleted_at, "Deleted at")

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "idempotency_key": self.idempotency_key,
            "local_date": self.local_date.isoformat(),
            "local_time": self.local_time.isoformat() if self.local_time is not None else None,
            "occurred_at_utc": _datetime_to_dict(self.occurred_at_utc),
            "timezone": self.timezone,
            "meal_type": self.meal_type.value,
            "meal_label": self.meal_label,
            "items": [item.to_dict() for item in self.items],
            "estimated_total_calories": self.estimated_total_calories,
            "estimated_total_protein_g": decimal_to_json_number(self.estimated_total_protein_g),
            "estimated_total_carbohydrate_g": optional_decimal_to_json_number(
                self.estimated_total_carbohydrate_g
            ),
            "estimated_total_fat_g": optional_decimal_to_json_number(self.estimated_total_fat_g),
            "estimated_total_fiber_g": optional_decimal_to_json_number(
                self.estimated_total_fiber_g
            ),
            "estimated_total_sugar_g": optional_decimal_to_json_number(
                self.estimated_total_sugar_g
            ),
            "estimated_total_sodium_mg": self.estimated_total_sodium_mg,
            "confidence": self.confidence.value,
            "raw_text": self.raw_text,
            "notes": self.notes,
            "revision": self.revision,
            "created_at": _datetime_to_dict(self.created_at),
            "updated_at": _datetime_to_dict(self.updated_at),
            "deleted_at": _datetime_to_dict(self.deleted_at),
        }


class _Unset:
    """Private marker used to distinguish omitted patch fields from null values."""

    __slots__ = ()


_UNSET = _Unset()


@dataclass(frozen=True, slots=True)
class MealPatch:
    local_date: date | _Unset = _UNSET
    local_time: time | None | _Unset = _UNSET
    meal_type: MealType | _Unset = _UNSET
    meal_label: str | None | _Unset = _UNSET
    items: tuple[MealItemDraft, ...] | list[MealItemDraft] | _Unset = _UNSET
    estimated_total_calories: int | _Unset = _UNSET
    estimated_total_protein_g: Decimal | _Unset = _UNSET
    confidence: Confidence | _Unset = _UNSET
    raw_text: str | _Unset = _UNSET
    notes: str | None | _Unset = _UNSET
    estimated_total_carbohydrate_g: Decimal | None | _Unset = _UNSET
    estimated_total_fat_g: Decimal | None | _Unset = _UNSET
    estimated_total_fiber_g: Decimal | None | _Unset = _UNSET
    estimated_total_sugar_g: Decimal | None | _Unset = _UNSET
    estimated_total_sodium_mg: int | None | _Unset = _UNSET

    def __post_init__(self) -> None:
        if isinstance(self.items, _Unset):
            return
        if not isinstance(self.items, tuple | list) or not all(
            isinstance(item, MealItemDraft) for item in self.items
        ):
            raise ValidationError("Meal items are invalid.")
        object.__setattr__(self, "items", tuple(self.items))

    @property
    def replaces_items(self) -> bool:
        return not isinstance(self.items, _Unset)

    def merge(self, meal: Meal) -> MealDraft:
        local_date = self._value(self.local_date, meal.local_date)
        if local_date is None:
            raise ValidationError("Local date cannot be null when updating a meal.")
        items = self.items
        if isinstance(items, _Unset):
            merged_items = tuple(
                MealItemDraft(
                    name=item.name,
                    quantity=item.quantity,
                    estimated_calories=item.estimated_calories,
                    estimated_protein_g=item.estimated_protein_g,
                    confidence=item.confidence,
                    notes=item.notes,
                )
                for item in meal.items
            )
        else:
            merged_items = tuple(items)
        return MealDraft(
            local_date=cast(date, local_date),
            local_time=cast(time | None, self._value(self.local_time, meal.local_time)),
            meal_type=cast(MealType, self._value(self.meal_type, meal.meal_type)),
            meal_label=cast(str | None, self._value(self.meal_label, meal.meal_label)),
            items=merged_items,
            estimated_total_calories=cast(
                int,
                self._value(self.estimated_total_calories, meal.estimated_total_calories),
            ),
            estimated_total_protein_g=cast(
                Decimal,
                self._value(self.estimated_total_protein_g, meal.estimated_total_protein_g),
            ),
            estimated_total_carbohydrate_g=cast(
                Decimal | None,
                self._value(
                    self.estimated_total_carbohydrate_g,
                    meal.estimated_total_carbohydrate_g,
                ),
            ),
            estimated_total_fat_g=cast(
                Decimal | None,
                self._value(self.estimated_total_fat_g, meal.estimated_total_fat_g),
            ),
            estimated_total_fiber_g=cast(
                Decimal | None,
                self._value(self.estimated_total_fiber_g, meal.estimated_total_fiber_g),
            ),
            estimated_total_sugar_g=cast(
                Decimal | None,
                self._value(self.estimated_total_sugar_g, meal.estimated_total_sugar_g),
            ),
            estimated_total_sodium_mg=cast(
                int | None,
                self._value(self.estimated_total_sodium_mg, meal.estimated_total_sodium_mg),
            ),
            confidence=cast(Confidence, self._value(self.confidence, meal.confidence)),
            raw_text=cast(str, self._value(self.raw_text, meal.raw_text)),
            notes=cast(str | None, self._value(self.notes, meal.notes)),
        )

    @staticmethod
    def _value(value: object, current: object) -> object:
        return current if isinstance(value, _Unset) else value


@dataclass(frozen=True, slots=True)
class Goal:
    effective_from_date: date
    daily_calorie_target: int
    daily_protein_g_target: Decimal
    created_at: datetime

    def __post_init__(self) -> None:
        _require_date(self.effective_from_date, "Effective from date")
        object.__setattr__(
            self,
            "daily_calorie_target",
            _non_negative_calories(
                self.daily_calorie_target, "Daily calorie target", positive=True
            ),
        )
        object.__setattr__(
            self,
            "daily_protein_g_target",
            _normalized_grams(self.daily_protein_g_target, "Daily protein target", positive=True),
        )
        _require_utc_datetime(self.created_at, "Created at")

    def to_dict(self) -> dict[str, object]:
        return {
            "effective_from_date": self.effective_from_date.isoformat(),
            "daily_calorie_target": self.daily_calorie_target,
            "daily_protein_g_target": decimal_to_json_number(self.daily_protein_g_target),
            "created_at": _datetime_to_dict(self.created_at),
        }


@dataclass(frozen=True, slots=True)
class MealTime:
    local_date: date
    local_time: time | None
    timezone: str
    occurred_at_utc: datetime | None

    def __post_init__(self) -> None:
        _require_date(self.local_date, "Local date")
        _require_local_time(self.local_time)
        object.__setattr__(self, "timezone", _required_text(self.timezone, "Timezone"))
        _require_utc_datetime(self.occurred_at_utc, "Occurred at")

    def to_dict(self) -> dict[str, object]:
        return {
            "local_date": self.local_date.isoformat(),
            "local_time": self.local_time.isoformat() if self.local_time is not None else None,
            "timezone": self.timezone,
            "occurred_at_utc": _datetime_to_dict(self.occurred_at_utc),
        }
