import json
import os
import subprocess
from pathlib import Path

CLI = Path(__file__).parents[2] / ".venv" / "bin" / "calorie-tracker"


def run_cli(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(CLI), *args], text=True, capture_output=True, check=False, env=env)


def test_usage_errors_are_json_without_argparse_stderr() -> None:
    result = run_cli("meal", "get")
    assert result.returncode == 2
    assert result.stderr == ""
    assert json.loads(result.stdout)["error"]["code"] == "validation_error"
    assert "Traceback" not in result.stdout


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
