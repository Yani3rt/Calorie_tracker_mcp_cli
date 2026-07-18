import csv
import json
import stat
from datetime import date, time
from decimal import Decimal

import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.application.exports import CSV_COLUMNS, ExportService
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import ValidationError
from calorie_tracker.domain.models import Confidence, MealDraft, MealItemDraft, MealType
from calorie_tracker.ports.repository import MealFilter


def _draft(index: int) -> MealDraft:
    return MealDraft(
        local_date=date(2026, 7, 1),
        local_time=time(8, index),
        meal_type=MealType.BREAKFAST,
        meal_label=f"Meal {index}",
        items=(
            MealItemDraft(
                name="egg, large",
                quantity='1 "large"',
                estimated_calories=70,
                estimated_protein_g=Decimal("6.3"),
                confidence=Confidence.HIGH,
                notes=None,
            ),
        ),
        estimated_total_calories=100 + index,
        estimated_total_protein_g=Decimal("10.0"),
        confidence=Confidence.HIGH,
        raw_text=f"private, meal {index}\nsecond line",
        notes='doctor must not show "this"',
        estimated_total_carbohydrate_g=Decimal("20.2"),
        estimated_total_fat_g=None,
        estimated_total_fiber_g=Decimal("3.4"),
        estimated_total_sugar_g=None,
        estimated_total_sodium_mg=250,
    )


def test_json_export_is_canonical_bounded_private_and_overwrite_safe(tmp_path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    try:
        meals = [
            repository.create_meal(_draft(i), idempotency_key=f"export-{i}")[0] for i in range(3)
        ]
        output = tmp_path / "private" / "meals.json"
        result = ExportService(repository).export_meals(
            "json", MealFilter(limit=2), output, overwrite=False
        )
        assert result.row_count == 2
        assert result.output_path == output
        assert result.content is None
        payload = json.loads(output.read_text())
        assert payload == [meal.to_dict() for meal in meals[:2]]
        assert payload[0]["estimated_total_fat_g"] is None
        assert payload[0]["estimated_total_sugar_g"] is None
        assert stat.S_IMODE(output.stat().st_mode) == 0o600
        with pytest.raises(ValidationError, match="already exists"):
            ExportService(repository).export_meals(
                "json", MealFilter(limit=2), output, overwrite=False
            )
        overwritten = ExportService(repository).export_meals(
            "json", MealFilter(limit=1), output, overwrite=True
        )
        assert overwritten.row_count == 1
    finally:
        repository.close()


def test_inline_csv_has_fixed_columns_rfc4180_quoting_and_canonical_items(tmp_path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    try:
        meal, _ = repository.create_meal(_draft(0), idempotency_key="csv-0")
        result = ExportService(repository).export_meals(
            "csv", MealFilter(limit=10), None, overwrite=False
        )
        assert result.content is not None
        assert result.content.endswith("\r\n")
        rows = list(csv.DictReader(result.content.splitlines(keepends=True)))
        assert tuple(rows[0]) == CSV_COLUMNS
        assert rows[0]["raw_text"] == meal.raw_text
        assert json.loads(rows[0]["items"]) == [item.to_dict() for item in meal.items]
        assert rows[0]["estimated_total_protein_g"] == "10.0"
        assert list(rows[0])[7:13] == [
            "estimated_total_protein_g",
            "estimated_total_carbohydrate_g",
            "estimated_total_fat_g",
            "estimated_total_fiber_g",
            "estimated_total_sugar_g",
            "estimated_total_sodium_mg",
        ]
        assert rows[0]["estimated_total_carbohydrate_g"] == "20.2"
        assert rows[0]["estimated_total_fat_g"] == ""
        assert rows[0]["estimated_total_fiber_g"] == "3.4"
        assert rows[0]["estimated_total_sugar_g"] == ""
        assert rows[0]["estimated_total_sodium_mg"] == "250"
    finally:
        repository.close()


@pytest.mark.parametrize("symlink_kind", ["leaf", "parent"])
def test_export_rejects_dangling_leaf_and_symlink_parent(tmp_path, symlink_kind) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    try:
        repository.create_meal(_draft(0), idempotency_key=f"symlink-{symlink_kind}")
        redirected = tmp_path / "redirected"
        if symlink_kind == "leaf":
            output = tmp_path / "meals.json"
            output.symlink_to(redirected)
        else:
            real_parent = tmp_path / "real-parent"
            real_parent.mkdir()
            linked_parent = tmp_path / "linked-parent"
            linked_parent.symlink_to(real_parent, target_is_directory=True)
            output = linked_parent / "meals.json"
        with pytest.raises(ValidationError, match="symbolic link"):
            ExportService(repository).export_meals(
                "json", MealFilter(limit=1), output, overwrite=False
            )
        assert not redirected.exists()
        if symlink_kind == "parent":
            assert not (real_parent / "meals.json").exists()
    finally:
        repository.close()


def test_export_preserves_existing_parent_mode(tmp_path) -> None:
    repository = SQLiteRepository.open(Settings(tmp_path / "calories.db", "UTC"))
    try:
        parent = tmp_path / "shared"
        parent.mkdir(mode=0o755)
        parent.chmod(0o755)
        output = parent / "meals.json"
        ExportService(repository).export_meals("json", MealFilter(limit=1), output, overwrite=False)
        assert stat.S_IMODE(parent.stat().st_mode) == 0o755
        assert stat.S_IMODE(output.stat().st_mode) == 0o600
    finally:
        repository.close()
