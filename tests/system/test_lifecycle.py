import csv
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

CLI = Path(__file__).parents[2] / ".venv" / "bin" / "calorie-tracker"


def _run_cli(db: Path, *args: str) -> dict:
    result = subprocess.run(
        [str(CLI), "--db", str(db), *args],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr == ""
    envelope = json.loads(result.stdout)
    assert envelope["ok"] is True
    return envelope["data"]


def _add(db: Path, payload: dict[str, object]) -> dict:
    return _run_cli(db, "meal", "add", "--input-json", json.dumps(payload))["meal"]


def test_complete_empty_database_cli_lifecycle(tmp_path: Path) -> None:
    db = tmp_path / "profile" / "calories.db"
    today = datetime.now(UTC).date()
    historical_date = today - timedelta(days=2)

    doctor = _run_cli(db, "doctor")["doctor"]
    assert doctor["meal_count"] == 0
    assert doctor["integrity_status"] == "ok"

    historical = _add(
        db,
        {
            "idempotency_key": "lifecycle-historical",
            "local_date": historical_date.isoformat(),
            "meal_type": "breakfast",
            "meal_label": "Historical oats",
            "estimated_total_calories": 410,
            "estimated_total_protein_g": 18,
            "confidence": "medium",
            "raw_text": "Historical oats without invented time",
        },
    )
    assert historical["local_time"] is None
    assert historical["occurred_at_utc"] is None

    current = _add(
        db,
        {
            "idempotency_key": "lifecycle-current",
            "meal_type": "dinner",
            "meal_label": "Current grain bowl",
            "items": [
                {
                    "name": "Rice",
                    "quantity": "1 bowl",
                    "estimated_calories": 420,
                    "estimated_protein_g": 9,
                    "confidence": "high",
                },
                {
                    "name": "Tofu",
                    "quantity": "150 g",
                    "estimated_calories": 240,
                    "estimated_protein_g": 25,
                    "confidence": "medium",
                },
            ],
            "estimated_total_calories": 700,
            "estimated_total_protein_g": 38,
            "confidence": "medium",
            "raw_text": "Current grain bowl with tofu",
        },
    )
    assert current["local_date"] == today.isoformat()
    assert current["local_time"] is not None
    assert len(current["items"]) == 2

    for effective_date, calories, protein in (
        (historical_date, 1_900, 100),
        (today, 2_200, 130),
    ):
        _run_cli(
            db,
            "goals",
            "set",
            "--input-json",
            json.dumps(
                {
                    "effective_from_date": effective_date.isoformat(),
                    "daily_calorie_target": calories,
                    "daily_protein_g_target": protein,
                }
            ),
        )
    goals = _run_cli(db, "goals", "history")["goals"]
    assert [goal["daily_calorie_target"] for goal in goals] == [1_900, 2_200]

    daily = _run_cli(db, "summary", "--date", today.isoformat())["summary"]
    period = _run_cli(
        db,
        "summary",
        "--from",
        historical_date.isoformat(),
        "--to",
        today.isoformat(),
    )["summary"]
    assert (daily["meal_count"], daily["total_calories"]) == (1, 700)
    assert daily["days"][0]["goal"] == goals[1]
    assert daily["days"][0]["remaining_calories"] == 1_500
    assert daily["days"][0]["remaining_protein_g"] == 92
    assert daily["days"][0]["calorie_percentage"] == 31.8
    assert daily["days"][0]["protein_percentage"] == 29.2
    assert (period["tracked_days"], period["meal_count"], period["total_calories"]) == (
        2,
        2,
        1_110,
    )
    period_days = {day["local_date"]: day for day in period["days"]}
    historical_day = period_days[historical_date.isoformat()]
    current_day = period_days[today.isoformat()]
    assert historical_day["goal"] == goals[0]
    assert historical_day["remaining_calories"] == 1_490
    assert historical_day["remaining_protein_g"] == 82
    assert historical_day["calorie_percentage"] == 21.6
    assert historical_day["protein_percentage"] == 18.0
    assert current_day["goal"] == goals[1]
    assert current_day["remaining_calories"] == 1_500
    assert current_day["remaining_protein_g"] == 92
    assert current_day["calorie_percentage"] == 31.8
    assert current_day["protein_percentage"] == 29.2

    current_id = current["id"]
    updated = _run_cli(
        db,
        "meal",
        "update",
        current_id,
        "--expected-revision",
        "1",
        "--input-json",
        json.dumps({"meal_label": "Corrected grain bowl", "estimated_total_calories": 720}),
    )["meal"]
    assert (updated["revision"], updated["meal_label"]) == (2, "Corrected grain bowl")
    history = _run_cli(db, "meal", "history", current_id, "--include-snapshots")["history"]
    assert [entry["action"] for entry in history] == ["created", "updated"]
    assert history[-1]["snapshot"]["estimated_total_calories"] == 720

    deleted = _run_cli(db, "meal", "delete", current_id, "--expected-revision", "2")["meal"]
    assert deleted["revision"] == 3
    after_delete = _run_cli(db, "summary", "--date", today.isoformat())["summary"]
    assert (after_delete["meal_count"], after_delete["total_calories"]) == (0, 0)

    restored = _run_cli(db, "meal", "restore", current_id, "--expected-revision", "3")["meal"]
    assert restored["revision"] == 4
    history = _run_cli(db, "meal", "history", current_id)["history"]
    assert [entry["action"] for entry in history] == [
        "created",
        "updated",
        "deleted",
        "restored",
    ]

    json_path = tmp_path / "exports" / "meals.json"
    csv_path = tmp_path / "exports" / "meals.csv"
    json_export = _run_cli(db, "export", "--format", "json", "--output-path", str(json_path))[
        "export"
    ]
    csv_export = _run_cli(db, "export", "--format", "csv", "--output-path", str(csv_path))["export"]
    assert json_export["row_count"] == csv_export["row_count"] == 2
    assert len(json.loads(json_path.read_text(encoding="utf-8"))) == 2
    with csv_path.open(encoding="utf-8", newline="") as file:
        assert len(list(csv.DictReader(file))) == 2

    backup = tmp_path / "backups" / "calories.db"
    backup_result = _run_cli(db, "db", "backup", str(backup))["backup"]
    assert backup_result["integrity_status"] == "ok"
    source_meals = _run_cli(db, "meal", "list", "--limit", "200")["meals"]
    backup_meals = _run_cli(backup, "meal", "list", "--limit", "200")["meals"]
    assert backup_meals == source_meals
