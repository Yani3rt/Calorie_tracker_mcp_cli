import json
import logging
import stat
import subprocess
from pathlib import Path

import anyio

from calorie_tracker.interfaces import mcp_server

CLI = Path(__file__).parents[2] / ".venv" / "bin" / "calorie-tracker"


def _run(db: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(CLI), "--db", str(db), *args],
        text=True,
        capture_output=True,
        check=False,
    )


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_personal_data_modes_overwrite_and_meal_logs(tmp_path: Path) -> None:
    secret = "SECRET-PAPAYA-MEAL-9f31"
    profile_dir = tmp_path / "profile"
    db = profile_dir / "calories.db"
    add = _run(
        db,
        "meal",
        "add",
        "--input-json",
        json.dumps(
            {
                "idempotency_key": "privacy-secret-meal",
                "local_date": "2026-07-17",
                "meal_type": "snack",
                "estimated_total_calories": 123,
                "estimated_total_protein_g": 4,
                "confidence": "low",
                "raw_text": secret,
            }
        ),
    )
    assert add.returncode == 0, add.stdout + add.stderr
    assert secret not in add.stderr
    assert _mode(profile_dir) == 0o700
    assert _mode(db) == 0o600

    export_path = tmp_path / "private-exports" / "meals.json"
    first_export = _run(db, "export", "--output-path", str(export_path))
    assert first_export.returncode == 0
    assert _mode(export_path.parent) == 0o700
    assert _mode(export_path) == 0o600
    refused_export = _run(db, "export", "--output-path", str(export_path))
    assert refused_export.returncode == 2
    assert json.loads(refused_export.stdout)["error"]["code"] == "validation_error"
    overwritten_export = _run(db, "export", "--output-path", str(export_path), "--overwrite")
    assert overwritten_export.returncode == 0

    backup_path = tmp_path / "private-backups" / "calories.db"
    first_backup = _run(db, "db", "backup", str(backup_path))
    assert first_backup.returncode == 0
    assert _mode(backup_path.parent) == 0o700
    assert _mode(backup_path) == 0o600
    refused_backup = _run(db, "db", "backup", str(backup_path))
    assert refused_backup.returncode == 2
    assert json.loads(refused_backup.stdout)["error"]["code"] == "validation_error"
    overwritten_backup = _run(db, "db", "backup", str(backup_path), "--overwrite")
    assert overwritten_backup.returncode == 0
    assert secret not in "".join(
        result.stderr
        for result in (
            add,
            first_export,
            refused_export,
            overwritten_export,
            first_backup,
            refused_backup,
            overwritten_backup,
        )
    )


def test_mcp_rejects_any_attempt_to_choose_a_database_path(tmp_path: Path) -> None:
    log_tool = next(tool for tool in mcp_server._REGISTERED_TOOLS if tool.name == "log_meal")
    assert "db" not in log_tool.parameters["properties"]
    assert "db_path" not in log_tool.parameters["properties"]
    forbidden_db = tmp_path / "must-not-exist.db"
    result = anyio.run(
        lambda: log_tool.run(
            {
                "idempotency_key": "mcp-path-rejection",
                "meal_type": "lunch",
                "estimated_total_calories": 500,
                "estimated_total_protein_g": 30,
                "confidence": "medium",
                "raw_text": "ordinary meal",
                "db_path": str(forbidden_db),
            }
        )
    )
    assert result["error"]["code"] == "validation_error"
    assert not forbidden_db.exists()


def test_unexpected_mcp_log_does_not_disclose_meal_text(monkeypatch, caplog) -> None:
    secret = "SECRET-DRAGONFRUIT-MEAL-a6c4"

    def fail_with_meal_text() -> None:
        raise RuntimeError(secret)

    monkeypatch.setattr(mcp_server, "_create_services", fail_with_meal_text)
    with caplog.at_level(logging.ERROR, logger=mcp_server.__name__):
        envelope = mcp_server.log_meal(
            idempotency_key="privacy-log-failure",
            meal_type=mcp_server.MealType.LUNCH,
            estimated_total_calories=500,
            estimated_total_protein_g=mcp_server.Decimal("30"),
            confidence=mcp_server.Confidence.MEDIUM,
            raw_text=secret,
        )

    assert envelope["error"]["code"] == "storage_error"
    assert "Unexpected MCP tool failure" in caplog.text
    assert secret not in caplog.text
