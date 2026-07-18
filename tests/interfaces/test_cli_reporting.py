import json
import subprocess
from pathlib import Path

CLI = Path(__file__).parents[2] / ".venv" / "bin" / "calorie-tracker"


def run_cli(db: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(CLI), "--db", str(db), *args], text=True, capture_output=True, check=False
    )


def test_goals_summary_profile_and_db_commands(tmp_path: Path) -> None:
    db = tmp_path / "calories.db"
    goal = run_cli(
        db,
        "goals",
        "set",
        "--input-json",
        json.dumps(
            {
                "effective_from_date": "2026-07-01",
                "daily_calorie_target": 2000,
                "daily_protein_g_target": 120,
            }
        ),
    )
    assert goal.returncode == 0
    assert json.loads(goal.stdout)["data"]["goal"]["daily_calorie_target"] == 2000
    assert (
        json.loads(run_cli(db, "goals", "get", "--date", "2026-07-17").stdout)["data"]["goal"]
        is not None
    )
    assert len(json.loads(run_cli(db, "goals", "history").stdout)["data"]["goals"]) == 1

    one_day = run_cli(db, "summary", "--date", "2026-07-17")
    date_range = run_cli(db, "summary", "--from", "2026-07-17", "--to", "2026-07-18")
    assert json.loads(one_day.stdout)["data"]["summary"]["calendar_days"] == 1
    assert json.loads(date_range.stdout)["data"]["summary"]["calendar_days"] == 2
    summary_table = run_cli(db, "summary", "--date", "2026-07-17", "--output", "table")
    assert summary_table.returncode == 0
    assert summary_table.stdout.splitlines()[0].split() == [
        "DATE",
        "MEALS",
        "CALORIES",
        "PROTEIN_G",
        "CARBS_G",
        "FAT_G",
        "FIBER_G",
        "SUGAR_G",
        "SODIUM_MG",
    ]

    profile = run_cli(db, "profile", "show")
    assert json.loads(profile.stdout)["data"]["profile"] == {"timezone": "UTC"}
    changed = run_cli(db, "profile", "set-timezone", "America/New_York")
    assert json.loads(changed.stdout)["data"]["profile"]["timezone"] == "America/New_York"

    for command in (("doctor",), ("db", "info"), ("db", "migrate")):
        result = run_cli(db, *command)
        assert result.returncode == 0
        assert json.loads(result.stdout)["ok"] is True

    backup_path = tmp_path / "backups" / "backup.db"
    backup = run_cli(db, "db", "backup", str(backup_path))
    assert backup.returncode == 0
    assert backup_path.exists()


def test_export_format_is_independent_of_result_output(tmp_path: Path) -> None:
    db = tmp_path / "calories.db"
    export = run_cli(db, "export", "--format", "csv")
    assert export.returncode == 0
    envelope = json.loads(export.stdout)
    assert envelope["data"]["export"]["format"] == "csv"
    assert envelope["data"]["export"]["content"].startswith("id,local_date")

    table = run_cli(db, "meal", "list", "--output", "table")
    assert table.returncode == 0
    assert table.stdout.startswith("ID  DATE")
    unsupported = run_cli(db, "export", "--format", "json", "--output", "table")
    assert unsupported.returncode == 2
    assert json.loads(unsupported.stdout)["error"]["code"] == "validation_error"


def test_profile_rejects_positional_and_named_timezones_before_dispatch(
    tmp_path: Path,
) -> None:
    db = tmp_path / "must-not-exist.db"
    result = run_cli(
        db,
        "profile",
        "set-timezone",
        "UTC",
        "--timezone",
        "America/New_York",
    )
    assert result.returncode == 2
    assert result.stderr == ""
    assert json.loads(result.stdout)["error"]["code"] == "validation_error"
    assert not db.exists()


def test_backup_rejects_positional_and_named_paths_before_dispatch(tmp_path: Path) -> None:
    db = tmp_path / "must-not-exist.db"
    positional = tmp_path / "positional.db"
    named = tmp_path / "named.db"
    result = run_cli(
        db,
        "db",
        "backup",
        str(positional),
        "--output-path",
        str(named),
    )
    assert result.returncode == 2
    assert result.stderr == ""
    assert json.loads(result.stdout)["error"]["code"] == "validation_error"
    assert not db.exists()
    assert not positional.exists()
    assert not named.exists()


def test_export_does_not_accept_an_ambiguous_positional_output_path(tmp_path: Path) -> None:
    db = tmp_path / "must-not-exist.db"
    result = run_cli(
        db,
        "export",
        str(tmp_path / "positional.json"),
        "--output-path",
        str(tmp_path / "named.json"),
    )
    assert result.returncode == 2
    assert result.stderr == ""
    assert json.loads(result.stdout)["error"]["code"] == "validation_error"
    assert not db.exists()
