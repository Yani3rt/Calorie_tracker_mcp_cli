from datetime import UTC, date, datetime, time

import pytest

from calorie_tracker.domain.errors import ValidationError
from calorie_tracker.domain.time import normalize_meal_time


def test_date_without_time_keeps_utc_unknown() -> None:
    result = normalize_meal_time(date(2026, 7, 10), None, "America/New_York")
    assert result.value.local_date == date(2026, 7, 10)
    assert result.value.local_time is None
    assert result.value.occurred_at_utc is None


def test_nonexistent_dst_time_is_rejected() -> None:
    with pytest.raises(ValidationError, match="does not exist"):
        normalize_meal_time(date(2026, 3, 8), time(2, 30), "America/New_York")


def test_ambiguous_dst_time_is_preserved_with_warning() -> None:
    result = normalize_meal_time(date(2026, 11, 1), time(1, 30), "America/New_York")
    assert result.value.occurred_at_utc is None
    assert result.warnings == ("Local time is ambiguous because of daylight saving time.",)


def test_unambiguous_time_resolves_to_utc_and_missing_date_uses_local_now() -> None:
    result = normalize_meal_time(date(2026, 7, 17), time(12, 30), "America/New_York")
    assert result.value.occurred_at_utc == datetime(2026, 7, 17, 16, 30, tzinfo=UTC)

    now = datetime(2026, 7, 18, 2, 15, tzinfo=UTC)
    current = normalize_meal_time(None, None, "America/New_York", now=now)
    assert current.value.local_date == date(2026, 7, 17)
    assert current.value.local_time == time(22, 15)


def test_omitted_values_preserve_known_now_during_fall_back_hour() -> None:
    now = datetime(2026, 11, 1, 6, 30, tzinfo=UTC)

    result = normalize_meal_time(None, None, "America/New_York", now=now)

    assert result.value.local_date == date(2026, 11, 1)
    assert result.value.local_time == time(1, 30)
    assert result.value.occurred_at_utc == now
    assert result.warnings == ()


def test_time_without_date_is_rejected() -> None:
    with pytest.raises(ValidationError, match="date"):
        normalize_meal_time(None, time(12, 30), "America/New_York")
