from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal

from calorie_tracker.domain.models import Goal
from calorie_tracker.ports.repository import Repository


class GoalService:
    def __init__(
        self,
        repository: Repository,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repository = repository
        self._clock = clock or (lambda: datetime.now(UTC))

    def set_goals(
        self,
        effective_from_date: date,
        daily_calorie_target: int,
        daily_protein_g_target: Decimal,
    ) -> Goal:
        goal = Goal(
            effective_from_date=effective_from_date,
            daily_calorie_target=daily_calorie_target,
            daily_protein_g_target=daily_protein_g_target,
            created_at=self._clock(),
        )
        return self._repository.add_goal(goal)

    def get_goals(self, on_date: date) -> Goal | None:
        return self._repository.goal_for_date(on_date)

    def history(self) -> tuple[Goal, ...]:
        return self._repository.list_goal_history()
