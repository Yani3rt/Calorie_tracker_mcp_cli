import json
import os
import subprocess
from pathlib import Path

from mcp.types import CallToolResult
from test_mcp_tools import call_tool

CLI = Path(__file__).parents[2] / ".venv" / "bin" / "calorie-tracker"


def cli(db: Path, *arguments: str) -> dict[str, object]:
    completed = subprocess.run(
        [str(CLI), "--db", str(db), *arguments],
        text=True,
        capture_output=True,
        check=False,
        env={**os.environ, "CALORIE_TRACKER_TIMEZONE": "America/New_York"},
    )
    assert completed.stderr == ""
    return json.loads(completed.stdout)


def envelope(result: CallToolResult) -> dict[str, object]:
    assert result.structuredContent is not None
    return result.structuredContent


def meal_payload(key: str = "parity-key") -> dict[str, object]:
    return {
        "idempotency_key": key,
        "local_date": "2026-07-17",
        "meal_type": "lunch",
        "estimated_total_calories": 500,
        "estimated_total_protein_g": 35,
        "confidence": "medium",
        "raw_text": "Parity lunch",
    }


def comparable(value: dict[str, object]) -> dict[str, object]:
    selected = {key: value[key] for key in ("ok", "data", "warnings", "error") if key in value}
    data = selected.get("data")
    if isinstance(data, dict):
        meal = data.get("meal")
        if isinstance(meal, dict):
            for field in ("id", "created_at", "updated_at", "occurred_at_utc"):
                meal.pop(field, None)
    return selected


def test_create_replay_conflict_and_summary_match_cli(tmp_path: Path) -> None:
    cli_db = tmp_path / "cli.db"
    mcp_db = tmp_path / "mcp.db"
    payload = meal_payload()

    created_cli = cli(cli_db, "meal", "add", "--input-json", json.dumps(payload))
    created_mcp = envelope(call_tool(mcp_db, "log_meal", payload))
    assert comparable(created_mcp) == comparable(created_cli)

    replay_cli = cli(cli_db, "meal", "add", "--input-json", json.dumps(payload))
    replay_mcp = envelope(call_tool(mcp_db, "log_meal", payload))
    assert comparable(replay_mcp) == comparable(replay_cli)

    changed = {**payload, "estimated_total_calories": 501}
    conflict_cli = cli(cli_db, "meal", "add", "--input-json", json.dumps(changed))
    conflict_mcp = envelope(call_tool(mcp_db, "log_meal", changed))
    assert comparable(conflict_mcp) == comparable(conflict_cli)

    summary_cli = cli(cli_db, "summary", "--date", "2026-07-17")
    summary_mcp = envelope(call_tool(mcp_db, "get_summary", {"date": "2026-07-17"}))
    assert comparable(summary_mcp) == comparable(summary_cli)


def test_delete_restore_and_export_match_cli(tmp_path: Path) -> None:
    cli_db = tmp_path / "cli.db"
    mcp_db = tmp_path / "mcp.db"
    payload = meal_payload("mutation-key")
    cli_created = cli(cli_db, "meal", "add", "--input-json", json.dumps(payload))
    mcp_created = envelope(call_tool(mcp_db, "log_meal", payload))
    cli_id = cli_created["data"]["meal"]["id"]  # type: ignore[index]
    mcp_id = mcp_created["data"]["meal"]["id"]  # type: ignore[index]

    deleted_cli = cli(cli_db, "meal", "delete", str(cli_id), "--expected-revision", "1")
    deleted_mcp = envelope(
        call_tool(
            mcp_db,
            "delete_meal",
            {"meal_id": mcp_id, "expected_revision": 1},
        )
    )
    assert deleted_mcp["data"]["meal"]["deleted_at"] is not None  # type: ignore[index]
    assert deleted_mcp["data"]["meal"]["revision"] == deleted_cli["data"]["meal"]["revision"]  # type: ignore[index]

    restored_cli = cli(cli_db, "meal", "restore", str(cli_id), "--expected-revision", "2")
    restored_mcp = envelope(
        call_tool(
            mcp_db,
            "restore_meal",
            {"meal_id": mcp_id, "expected_revision": 2},
        )
    )
    for field in ("revision", "deleted_at", "raw_text"):
        assert restored_mcp["data"]["meal"][field] == restored_cli["data"]["meal"][field]  # type: ignore[index]

    export_cli = cli(cli_db, "export", "--format", "csv")
    export_mcp = envelope(call_tool(mcp_db, "export_meals", {"format": "csv"}))
    for field in ("format", "row_count", "output_path"):
        assert export_mcp["data"]["export"][field] == export_cli["data"]["export"][field]  # type: ignore[index]


def test_update_audit_and_warnings_match_between_cli_and_mcp(tmp_path: Path) -> None:
    cli_db = tmp_path / "cli.db"
    mcp_db = tmp_path / "mcp.db"
    payload = meal_payload("update-warning-parity")
    cli_created = cli(cli_db, "meal", "add", "--input-json", json.dumps(payload))
    mcp_created = envelope(call_tool(mcp_db, "log_meal", payload))
    cli_id = cli_created["data"]["meal"]["id"]  # type: ignore[index]
    mcp_id = mcp_created["data"]["meal"]["id"]  # type: ignore[index]
    patch = {
        "local_date": "2025-11-02",
        "local_time": "01:30:00",
        "items": [
            {
                "name": "Rice",
                "quantity": "1 spoon",
                "estimated_calories": 1,
                "estimated_protein_g": 1,
                "confidence": "low",
            }
        ],
    }

    updated_cli = cli(
        cli_db,
        "meal",
        "update",
        str(cli_id),
        "--expected-revision",
        "1",
        "--input-json",
        json.dumps(patch),
    )
    updated_mcp = envelope(
        call_tool(
            mcp_db,
            "update_meal",
            {"meal_id": mcp_id, "expected_revision": 1, "patch": patch},
        )
    )

    assert updated_mcp["warnings"] == updated_cli["warnings"]
    assert updated_mcp["data"]["audit"] == updated_cli["data"]["audit"]  # type: ignore[index]
