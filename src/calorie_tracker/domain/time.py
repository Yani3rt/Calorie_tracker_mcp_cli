from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from calorie_tracker.domain.errors import ValidationError
from calorie_tracker.domain.models import MealTime


@dataclass(frozen=True, slots=True)
class TimeResult:
    value: MealTime
    warnings: tuple[str, ...] = ()


def normalize_meal_time(
    local_date: date | None,
    local_time: time | None,
    timezone: str,
    now: datetime | None = None,
) -> TimeResult:
    """Resolve a profile-local meal time while preserving historical uncertainty."""
    try:
        zone = ZoneInfo(timezone)
    except (TypeError, ZoneInfoNotFoundError):
        raise ValidationError("Timezone must be a valid IANA timezone.") from None

    if local_date is None:
        if local_time is not None:
            raise ValidationError("A local date is required when local time is provided.")
        current = datetime.now(zone) if now is None else _local_now(now, zone)
        return TimeResult(
            MealTime(
                current.date(),
                current.time().replace(tzinfo=None),
                timezone,
                current.astimezone(UTC),
            )
        )

    if not isinstance(local_date, date) or isinstance(local_date, datetime):
        raise ValidationError("Local date must be a date or null.")
    if local_time is None:
        return TimeResult(MealTime(local_date, None, timezone, None))
    if not isinstance(local_time, time) or local_time.tzinfo is not None:
        raise ValidationError("Local time must be a naive time or null.")

    naive = datetime.combine(local_date, local_time)
    candidates = _valid_candidates(naive, zone)
    if not candidates:
        raise ValidationError("The local time does not exist because of daylight saving time.")
    if len(candidates) == 2 and candidates[0][1] != candidates[1][1]:
        return TimeResult(
            MealTime(local_date, local_time, timezone, None),
            ("Local time is ambiguous because of daylight saving time.",),
        )
    return TimeResult(MealTime(local_date, local_time, timezone, candidates[0][0]))


def validate_not_future(local_date: date, timezone: str, now: datetime) -> None:
    """Reject dates after the current profile-local calendar date."""
    try:
        zone = ZoneInfo(timezone)
    except (TypeError, ZoneInfoNotFoundError):
        raise ValidationError("Timezone must be a valid IANA timezone.") from None
    current = _local_now(now, zone)
    if local_date > current.date():
        raise ValidationError("Meal date must not be in the future.")


def _local_now(now: datetime, zone: ZoneInfo) -> datetime:
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValidationError("now must be an aware datetime.")
    return now.astimezone(zone)


def _valid_candidates(naive: datetime, zone: ZoneInfo) -> list[tuple[datetime, object]]:
    candidates: list[tuple[datetime, object]] = []
    for fold in (0, 1):
        candidate = naive.replace(tzinfo=zone, fold=fold)
        utc_value = candidate.astimezone(UTC)
        round_trip = utc_value.astimezone(zone)
        if round_trip.replace(tzinfo=None) == naive:
            offset = candidate.utcoffset()
            is_new_offset = all(existing_offset != offset for _, existing_offset in candidates)
            if offset is not None and is_new_offset:
                candidates.append((utc_value, offset))
    return candidates
