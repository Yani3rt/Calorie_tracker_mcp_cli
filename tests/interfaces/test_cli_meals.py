import json
import subprocess
from pathlib import Path

import pytest

CLI = Path(__file__).parents[2] / ".venv" / "bin" / "calorie-tracker"


def run_cli(db: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(CLI), "--db", str(db), *args], text=True, capture_output=True, check=False
    )


def add_meal(db: Path, key: str = "meal-lifecycle-1") -> dict[str, object]:
    payload = {
        "idempotency_key": key,
        "local_date": "2026-07-17",
        "local_time": "12:30:00",
        "meal_type": "lunch",
        "meal_label": "Rice bowl",
        "items": [
            {
                "name": "Rice",
                "quantity": "1 bowl",
                "estimated_calories": 400,
                "estimated_protein_g": 10,
                "confidence": "high",
            }
        ],
        "estimated_total_calories": 500,
        "estimated_total_protein_g": 30,
        "confidence": "medium",
        "raw_text": "Rice bowl lunch",
    }
    result = run_cli(db, "meal", "add", "--input-json", json.dumps(payload))
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)["data"]["meal"]


def test_meal_command_lifecycle_and_filters(tmp_path: Path) -> None:
    db = tmp_path / "calories.db"
    meal = add_meal(db)
    meal_id = str(meal["id"])

    get_result = run_cli(db, "meal", "get", meal_id)
    assert json.loads(get_result.stdout)["data"]["meal"]["id"] == meal_id

    list_result = run_cli(
        db,
        "meal",
        "list",
        "--from",
        "2026-07-17",
        "--to",
        "2026-07-17",
        "--meal-type",
        "lunch",
        "--confidence",
        "medium",
        "--search",
        "rice",
        "--limit",
        "1",
    )
    listed = json.loads(list_result.stdout)["data"]
    assert [item["id"] for item in listed["meals"]] == [meal_id]
    assert listed["page"]["limit"] == 1

    missing_revision = run_cli(
        db, "meal", "update", meal_id, "--input-json", '{"meal_label":"Changed"}'
    )
    assert missing_revision.returncode == 2
    assert json.loads(missing_revision.stdout)["error"]["code"] == "validation_error"

    invalid_revision = run_cli(
        db,
        "meal",
        "delete",
        meal_id,
        "--expected-revision",
        "0",
    )
    assert invalid_revision.returncode == 2

    updated = run_cli(
        db,
        "meal",
        "update",
        meal_id,
        "--expected-revision",
        "1",
        "--input-json",
        '{"meal_label":"Changed"}',
    )
    assert json.loads(updated.stdout)["data"]["meal"]["revision"] == 2

    conflict = run_cli(db, "meal", "delete", meal_id, "--expected-revision", "1")
    assert conflict.returncode == 4
    assert json.loads(conflict.stdout)["error"]["code"] == "revision_conflict"

    deleted = run_cli(db, "meal", "delete", meal_id, "--expected-revision", "2")
    assert json.loads(deleted.stdout)["data"]["meal"]["revision"] == 3
    missing = run_cli(db, "meal", "get", meal_id)
    assert missing.returncode == 3

    restored = run_cli(db, "meal", "restore", meal_id, "--expected-revision", "3")
    assert json.loads(restored.stdout)["data"]["meal"]["revision"] == 4
    history = run_cli(db, "meal", "history", meal_id, "--include-snapshots")
    assert [entry["action"] for entry in json.loads(history.stdout)["data"]["history"]] == [
        "created",
        "updated",
        "deleted",
        "restored",
    ]


def test_idempotency_conflict_uses_exit_four(tmp_path: Path) -> None:
    db = tmp_path / "calories.db"
    add_meal(db, "same-key")
    payload = {
        "idempotency_key": "same-key",
        "local_date": "2026-07-17",
        "meal_type": "dinner",
        "estimated_total_calories": 1,
        "estimated_total_protein_g": 1,
        "confidence": "low",
        "raw_text": "Different",
    }
    result = run_cli(db, "meal", "add", "--input-json", json.dumps(payload))
    assert result.returncode == 4
    assert "Traceback" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("command", "extra_arguments"),
    [
        ("get", ()),
        ("update", ("--expected-revision", "1", "--input-json", '{"notes":null}')),
        ("delete", ("--expected-revision", "1")),
        ("restore", ("--expected-revision", "1")),
        ("history", ()),
    ],
)
def test_meal_commands_reject_positional_and_named_ids_before_dispatch(
    tmp_path: Path, command: str, extra_arguments: tuple[str, ...]
) -> None:
    db = tmp_path / "must-not-exist.db"
    result = run_cli(
        db,
        "meal",
        command,
        "positional-id",
        "--id",
        "named-id",
        *extra_arguments,
    )
    assert result.returncode == 2
    assert result.stderr == ""
    assert json.loads(result.stdout)["error"]["code"] == "validation_error"
    assert not db.exists()
