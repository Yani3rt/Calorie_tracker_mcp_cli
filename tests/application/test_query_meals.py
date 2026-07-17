from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.application.meals import MealService
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import NotFoundError, ValidationError
from calorie_tracker.domain.models import Confidence, MealDraft, MealItemDraft, MealType
from calorie_tracker.ports.repository import MealFilter


def _service(tmp_path: Path) -> tuple[MealService, SQLiteRepository]:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    return MealService(repository), repository


def _draft(
    day: int,
    meal_type: MealType,
    raw_text: str,
    *,
    label: str | None = None,
    item_name: str = "Food",
    confidence: Confidence = Confidence.MEDIUM,
) -> MealDraft:
    return MealDraft(
        local_date=date(2026, 7, day),
        local_time=time(day, 15),
        meal_type=meal_type,
        meal_label=label,
        items=(
            MealItemDraft(
                name=item_name,
                quantity="1 serving",
                estimated_calories=100,
                estimated_protein_g=Decimal("10.1"),
                confidence=confidence,
                notes=None,
            ),
        ),
        estimated_total_calories=100,
        estimated_total_protein_g=Decimal("10.1"),
        confidence=confidence,
        raw_text=raw_text,
        notes=None,
    )


def _seed(tmp_path: Path) -> tuple[MealService, SQLiteRepository, tuple[str, str, str]]:
    service, repository = _service(tmp_path)
    breakfast = service.log_meal(
        "breakfast", _draft(10, MealType.BREAKFAST, "Morning OATS", confidence=Confidence.HIGH)
    ).meal
    lunch = service.log_meal(
        "lunch",
        _draft(
            11,
            MealType.LUNCH,
            "green bowl",
            label="Power LUNCH",
            item_name="Roasted CHICKPEAS",
            confidence=Confidence.MEDIUM,
        ),
    ).meal
    dinner = service.log_meal(
        "dinner", _draft(12, MealType.DINNER, "evening pasta", confidence=Confidence.LOW)
    ).meal
    repository.connection.execute(
        "UPDATE meals SET deleted_at = updated_at WHERE id = ?", (dinner.id,)
    )
    return service, repository, (breakfast.id, lunch.id, dinner.id)


def test_list_filters_are_inclusive_and_allowlisted(tmp_path: Path) -> None:
    service, _, (breakfast_id, lunch_id, _) = _seed(tmp_path)

    ranged = service.list_meals(
        MealFilter(start_date=date(2026, 7, 10), end_date=date(2026, 7, 11))
    )
    assert [meal.id for meal in ranged.items] == [breakfast_id, lunch_id]
    lunch_page = service.list_meals(MealFilter(meal_type=MealType.LUNCH))
    high_page = service.list_meals(MealFilter(confidence=Confidence.HIGH))
    assert [meal.id for meal in lunch_page.items] == [lunch_id]
    assert [meal.id for meal in high_page.items] == [breakfast_id]


@pytest.mark.parametrize("query", ["oats", "power lunch", "chickpeas"])
def test_search_is_case_insensitive_across_raw_text_label_and_item_name(
    tmp_path: Path, query: str
) -> None:
    service, _, ids = _seed(tmp_path)
    expected = ids[0] if query == "oats" else ids[1]

    page = service.list_meals(MealFilter(search=query))

    assert [meal.id for meal in page.items] == [expected]


@pytest.mark.parametrize("query", ["café", "crème brûlée", "piñata"])
def test_search_casefolds_non_ascii_raw_text_label_and_item_name(
    tmp_path: Path, query: str
) -> None:
    service, _ = _service(tmp_path)
    meal = service.log_meal(
        "unicode",
        _draft(
            11,
            MealType.LUNCH,
            "CAFÉ au lait",
            label="CRÈME BRÛLÉE",
            item_name="PIÑATA fruit",
        ),
    ).meal

    page = service.list_meals(MealFilter(search=query))

    assert [result.id for result in page.items] == [meal.id]


def test_deleted_meals_are_hidden_by_default_but_can_be_included(tmp_path: Path) -> None:
    service, _, (breakfast_id, lunch_id, dinner_id) = _seed(tmp_path)

    assert [meal.id for meal in service.list_meals(MealFilter()).items] == [breakfast_id, lunch_id]
    assert [meal.id for meal in service.list_meals(MealFilter(include_deleted=True)).items] == [
        breakfast_id,
        lunch_id,
        dinner_id,
    ]
    with pytest.raises(NotFoundError):
        service.get_meal(dinner_id)
    assert service.get_meal(dinner_id, include_deleted=True).id == dinner_id


def test_cursor_pages_are_chronological_opaque_and_have_no_duplicates(tmp_path: Path) -> None:
    service, _, ids = _seed(tmp_path)
    first = service.list_meals(MealFilter(include_deleted=True, limit=1))
    assert first.limit == 1
    assert first.total == 3
    assert [meal.id for meal in first.items] == [ids[0]]
    assert first.next_cursor is not None
    assert ids[0] not in first.next_cursor

    second = service.list_meals(
        MealFilter(include_deleted=True, limit=1, cursor=first.next_cursor)
    )
    third = service.list_meals(
        MealFilter(include_deleted=True, limit=1, cursor=second.next_cursor)
    )

    assert [first.items[0].id, second.items[0].id, third.items[0].id] == list(ids)
    assert third.next_cursor is None


def test_filter_limit_defaults_to_50_and_caps_at_200() -> None:
    assert MealFilter().limit == 50
    assert MealFilter(limit=200).limit == 200
    with pytest.raises(ValidationError, match="200"):
        MealFilter(limit=201)


@pytest.mark.parametrize("cursor", ["not-a-valid-cursor", "é", "_w"])
def test_malformed_cursor_is_rejected(tmp_path: Path, cursor: str) -> None:
    service, _, _ = _seed(tmp_path)
    with pytest.raises(ValidationError, match="cursor"):
        service.list_meals(MealFilter(cursor=cursor))
