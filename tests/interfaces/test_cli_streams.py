import json
import os
import subprocess
from pathlib import Path

import pytest

CLI = Path(__file__).parents[2] / ".venv" / "bin" / "calorie-tracker"


def run_cli(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(CLI), *args], text=True, capture_output=True, check=False, env=env)


def test_usage_errors_are_json_without_argparse_stderr() -> None:
    result = run_cli("meal", "get")
    assert result.returncode == 2
    assert result.stderr == ""
    assert json.loads(result.stdout)["error"]["code"] == "validation_error"
    assert "Traceback" not in result.stdout


@pytest.mark.parametrize(
    "arguments",
    [
        ("--help",),
        ("meal", "--help"),
        ("meal", "add", "--help"),
        ("doctor", "--help"),
    ],
)
def test_help_at_every_parser_level_is_a_success_envelope(arguments: tuple[str, ...]) -> None:
    result = run_cli(*arguments)
    assert result.returncode == 0
    assert result.stderr == ""
    envelope = json.loads(result.stdout)
    assert envelope["ok"] is True
    assert envelope["warnings"] == []
    assert envelope["meta"] == {"schema_version": 2}
    assert envelope["data"]["help"]["usage"].startswith("usage: calorie-tracker")
    assert envelope["data"]["help"]["text"]
    assert "Traceback" not in result.stdout


def test_help_honors_pretty_but_stays_json_when_table_is_requested() -> None:
    pretty = run_cli("meal", "get", "--help", "--pretty")
    assert pretty.returncode == 0
    assert '\n  "data"' in pretty.stdout
    assert pretty.stderr == ""

    table = run_cli("--output", "table", "profile", "--help")
    assert table.returncode == 0
    assert json.loads(table.stdout)["ok"] is True
    assert table.stderr == ""


def test_configuration_and_storage_exit_codes_are_stable(tmp_path: Path) -> None:
    bad_timezone_env = dict(os.environ, CALORIE_TRACKER_TIMEZONE="Not/AZone")
    configuration = run_cli("--db", str(tmp_path / "config.db"), "doctor", env=bad_timezone_env)
    assert configuration.returncode == 5
    assert json.loads(configuration.stdout)["error"]["code"] == "configuration_error"

    database_directory = tmp_path / "is-a-directory"
    database_directory.mkdir()
    storage = run_cli("--db", str(database_directory), "doctor")
    assert storage.returncode == 6
    assert json.loads(storage.stdout)["error"]["code"] == "storage_error"
    assert "Traceback" not in storage.stdout + storage.stderr
