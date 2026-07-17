from datetime import date
from decimal import Decimal

import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.application.goals import GoalService
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import ValidationError


def test_goals_are_effective_dated_and_duplicate_dates_are_rejected(tmp_path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    service = GoalService(repository)
    try:
        first = service.set_goals(date(2026, 7, 1), 2_000, Decimal("120"))
        second = service.set_goals(date(2026, 7, 15), 2_200, Decimal("130"))

        assert service.get_goals(date(2026, 6, 30)) is None
        assert service.get_goals(date(2026, 7, 14)) == first
        assert service.get_goals(date(2026, 7, 15)) == second
        assert service.history() == (first, second)
        with pytest.raises(ValidationError, match="already exist"):
            service.set_goals(date(2026, 7, 15), 9_999, Decimal("999"))
        assert service.get_goals(date(2026, 7, 15)) == second
    finally:
        repository.close()
