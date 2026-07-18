import json
from collections.abc import Mapping, Sequence
from typing import Any

from calorie_tracker.domain.errors import CalorieTrackerError, ValidationError

EXIT_CODES = {
    "validation_error": 2,
    "not_found": 3,
    "revision_conflict": 4,
    "idempotency_conflict": 4,
    "configuration_error": 5,
    "storage_error": 6,
}


def exit_code(error: CalorieTrackerError) -> int:
    return EXIT_CODES.get(error.code, 6)


def render_json(envelope: Mapping[str, Any], *, pretty: bool = False) -> str:
    if pretty:
        return json.dumps(envelope, ensure_ascii=False, indent=2) + "\n"
    return json.dumps(envelope, ensure_ascii=False, separators=(",", ":")) + "\n"


def render_table(kind: str, data: Mapping[str, Any]) -> str:
    if kind == "meal-list":
        meals = _sequence(data.get("meals"))
        meal_rows = [
            (
                str(meal.get("id", "")),
                str(meal.get("local_date", "")),
                str(meal.get("meal_type", "")),
                str(meal.get("estimated_total_calories", "")),
                str(meal.get("estimated_total_protein_g", "")),
                _display(meal.get("estimated_total_carbohydrate_g")),
                _display(meal.get("estimated_total_fat_g")),
                _display(meal.get("estimated_total_fiber_g")),
                _display(meal.get("estimated_total_sugar_g")),
                _display(meal.get("estimated_total_sodium_mg")),
            )
            for meal in map(_mapping, meals)
        ]
        return _table(
            (
                "ID",
                "DATE",
                "TYPE",
                "CALORIES",
                "PROTEIN_G",
                "CARBS_G",
                "FAT_G",
                "FIBER_G",
                "SUGAR_G",
                "SODIUM_MG",
            ),
            meal_rows,
        )
    if kind in {"goal", "goals"}:
        raw_goals = data.get("goals")
        goals = _sequence(raw_goals) if raw_goals is not None else (data.get("goal"),)
        goal_rows = [
            (
                str(goal.get("effective_from_date", "")),
                str(goal.get("daily_calorie_target", "")),
                str(goal.get("daily_protein_g_target", "")),
            )
            for goal in map(_mapping, (item for item in goals if item is not None))
        ]
        return _table(("EFFECTIVE_FROM", "CALORIES", "PROTEIN_G"), goal_rows)
    if kind == "summary":
        summary = _mapping(data.get("summary"))
        summary_rows = [
            (
                str(day.get("local_date", "")),
                str(day.get("meal_count", "")),
                str(day.get("total_calories", "")),
                str(day.get("total_protein_g", "")),
                str(day.get("total_carbohydrate_g", "")),
                str(day.get("total_fat_g", "")),
                str(day.get("total_fiber_g", "")),
                str(day.get("total_sugar_g", "")),
                str(day.get("total_sodium_mg", "")),
            )
            for day in map(_mapping, _sequence(summary.get("days")))
        ]
        return _table(
            (
                "DATE",
                "MEALS",
                "CALORIES",
                "PROTEIN_G",
                "CARBS_G",
                "FAT_G",
                "FIBER_G",
                "SUGAR_G",
                "SODIUM_MG",
            ),
            summary_rows,
        )
    if kind in {"doctor", "db-info"}:
        report = _mapping(data.get("doctor", data.get("database", data)))
        return _key_value_table(report)
    if kind == "profile":
        return _key_value_table(_mapping(data.get("profile")))
    raise ValidationError("Table output is not supported for this command.")


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sequence(value: object) -> Sequence[object]:
    return value if isinstance(value, list | tuple) else ()


def _key_value_table(values: Mapping[str, Any]) -> str:
    rows = [(str(key), _display(value)) for key, value in values.items()]
    return _table(("FIELD", "VALUE"), rows)


def _display(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def _table(headers: tuple[str, ...], rows: Sequence[tuple[str, ...]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, value in enumerate(row):
            widths[index] = max(widths[index], len(value))
    lines = ["  ".join(header.ljust(widths[index]) for index, header in enumerate(headers))]
    lines.extend(
        "  ".join(value.ljust(widths[index]) for index, value in enumerate(row)).rstrip()
        for row in rows
    )
    return "\n".join(lines) + "\n"
