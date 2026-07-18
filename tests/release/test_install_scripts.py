import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
INSTALLER = ROOT / "scripts" / "install-fedora.sh"
UNINSTALLER = ROOT / "scripts" / "uninstall-fedora.sh"
README = ROOT / "README.md"
MCP_CONFIG = ROOT / "docs" / "examples" / "mcp-config.json"
FEDORA_SMOKE = ROOT / "tests" / "release" / "test_fedora_smoke.sh"


def _run(script: Path, *args: str | Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(script), *(str(arg) for arg in args)],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


@pytest.fixture()
def fake_python(tmp_path: Path) -> tuple[dict[str, str], Path]:
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    log = tmp_path / "commands.log"
    python = fake_bin / "python3"
    python.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
printf 'python3 %s\\n' "$*" >> "$FAKE_COMMAND_LOG"
if [[ "${1:-}" == "-c" ]]; then
  printf '%s\\n' "${FAKE_PYTHON_VERSION:-3 12}"
  exit 0
fi
if [[ "${1:-}" == "-m" && "${2:-}" == "venv" ]]; then
  target=$3
  mkdir -p "$target/bin"
  cat > "$target/bin/pip" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf 'pip %s\\n' "$*" >> "$FAKE_COMMAND_LOG"
[[ "$1" == "install" ]]
[[ -f "${@: -1}" ]]
touch "$(dirname "$0")/calorie-tracker" "$(dirname "$0")/calorie-tracker-mcp"
chmod +x "$(dirname "$0")/calorie-tracker" "$(dirname "$0")/calorie-tracker-mcp"
EOF
  chmod +x "$target/bin/pip"
  exit 0
fi
exit 64
""",
        encoding="utf-8",
    )
    python.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    data_home = tmp_path / "xdg-data"
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "HOME": str(home),
        "XDG_DATA_HOME": str(data_home),
        "FAKE_COMMAND_LOG": str(log),
    }
    return env, log


def test_fedora_scripts_are_strict_unprivileged_and_do_not_edit_shell_files() -> None:
    for script in (INSTALLER, UNINSTALLER):
        text = script.read_text(encoding="utf-8")
        assert "set -euo pipefail" in text
        assert "sudo" not in text
        assert ".bashrc" not in text
        assert ".zshrc" not in text


def test_fedora_smoke_uses_only_a_fresh_wheel_environment() -> None:
    text = FEDORA_SMOKE.read_text(encoding="utf-8")

    assert "$ROOT/.venv" not in text
    assert "pytest" not in text
    assert "tests/interfaces" not in text
    assert '"$venv_dir/bin/pip" install "$wheel_path"' in text
    assert '"$venv_dir/bin/calorie-tracker"' in text
    assert '"$venv_dir/bin/calorie-tracker-mcp"' in text
    assert "calorie_tracker.__file__" in text
    assert "site.getsitepackages()" in text
    assert "repo_src" in text


def _copied_smoke_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "release project with spaces"
    smoke = project / "tests" / "release" / FEDORA_SMOKE.name
    smoke.parent.mkdir(parents=True)
    shutil.copy2(FEDORA_SMOKE, smoke)
    (project / "dist").mkdir()
    return project, smoke


def test_fedora_smoke_rejects_missing_default_wheel(tmp_path: Path) -> None:
    project, smoke = _copied_smoke_project(tmp_path)

    result = subprocess.run(
        ["bash", str(smoke)],
        cwd=project,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 2
    assert "Expected exactly one wheel in" in result.stderr
    assert "found 0" in result.stderr


def test_fedora_smoke_rejects_ambiguous_default_wheels(tmp_path: Path) -> None:
    project, smoke = _copied_smoke_project(tmp_path)
    for version in ("0.1.0", "0.2.0"):
        (project / "dist" / f"calorie_tracker_mcp-{version}-py3-none-any.whl").touch()

    result = subprocess.run(
        ["bash", str(smoke)],
        cwd=project,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 2
    assert "Expected exactly one wheel in" in result.stderr
    assert "found 2" in result.stderr


def test_installer_requires_python_312_before_creating_a_venv(
    tmp_path: Path, fake_python: tuple[dict[str, str], Path]
) -> None:
    env, _ = fake_python
    wheel = tmp_path / "package.whl"
    wheel.touch()
    env["FAKE_PYTHON_VERSION"] = "3 11"
    result = _run(INSTALLER, wheel, env=env)
    assert result.returncode != 0
    assert "Python 3.12 or newer is required" in result.stderr
    assert not (Path(env["XDG_DATA_HOME"]) / "calorie-tracker" / "venv").exists()


def test_installer_uses_the_supplied_wheel_and_prints_exact_executable_paths(
    tmp_path: Path, fake_python: tuple[dict[str, str], Path]
) -> None:
    env, log = fake_python
    wheel = tmp_path / "calorie_tracker_mcp-0.1.0-py3-none-any.whl"
    wheel.touch()
    result = _run(INSTALLER, wheel, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    managed = Path(env["XDG_DATA_HOME"]) / "calorie-tracker"
    cli = managed / "venv" / "bin" / "calorie-tracker"
    mcp = managed / "venv" / "bin" / "calorie-tracker-mcp"
    assert cli.is_file()
    assert mcp.is_file()
    assert str(cli) in result.stdout
    assert str(mcp) in result.stdout
    assert "CALORIE_TRACKER_DB" in result.stdout
    commands = log.read_text(encoding="utf-8")
    assert f"-m venv {managed / 'venv'}" in commands
    assert f"pip install {wheel.resolve()}" in commands
    assert "pip install calorie-tracker-mcp" not in commands
    assert not (Path(env["HOME"]) / ".bashrc").exists()


def test_uninstall_preserves_profile_data_by_default(
    fake_python: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_python
    managed = Path(env["XDG_DATA_HOME"]) / "calorie-tracker"
    (managed / "venv" / "bin").mkdir(parents=True)
    database = managed / "profiles" / "alex" / "calories.db"
    database.parent.mkdir(parents=True)
    database.write_text("private data", encoding="utf-8")
    result = _run(UNINSTALLER, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (managed / "venv").exists()
    assert database.read_text(encoding="utf-8") == "private data"
    assert "preserved" in result.stdout.lower()
    assert str(managed) in result.stdout


def test_delete_data_prints_exact_path_then_removes_only_managed_directory(
    fake_python: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_python
    data_home = Path(env["XDG_DATA_HOME"])
    managed = data_home / "calorie-tracker"
    managed.mkdir(parents=True)
    (managed / "calories.db").write_text("private data", encoding="utf-8")
    sibling = data_home / "keep-me"
    sibling.write_text("safe", encoding="utf-8")
    result = _run(UNINSTALLER, "--delete-data", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Deleting data directory: {managed}" in result.stdout
    assert not managed.exists()
    assert sibling.read_text(encoding="utf-8") == "safe"


@pytest.mark.parametrize("argument", ["--force", "--delete-data=yes", "unexpected"])
def test_uninstaller_rejects_unknown_arguments(
    argument: str, fake_python: tuple[dict[str, str], Path]
) -> None:
    env, _ = fake_python
    result = _run(UNINSTALLER, argument, env=env)
    assert result.returncode != 0
    assert "Usage:" in result.stderr


def test_mcp_example_uses_absolute_executables_and_distinct_profile_databases() -> None:
    config = json.loads(MCP_CONFIG.read_text(encoding="utf-8"))
    servers = config["mcpServers"]
    assert len(servers) >= 2
    commands = [Path(server["command"]) for server in servers.values()]
    databases = [Path(server["env"]["CALORIE_TRACKER_DB"]) for server in servers.values()]
    assert all(command.is_absolute() for command in commands)
    assert all(database.is_absolute() for database in databases)
    assert len(set(databases)) == len(databases)
    assert all(server["env"]["CALORIE_TRACKER_TIMEZONE"] for server in servers.values())


def test_readme_covers_the_complete_operator_contract() -> None:
    text = README.read_text(encoding="utf-8").lower()
    for topic in (
        "prerequisites",
        "install",
        "separate agent profiles",
        "mcp configuration",
        "cli examples",
        "past dates",
        "idempotency",
        "revisions",
        "goals",
        "summaries",
        "export",
        "backup",
        "upgrades",
        "removal",
        "privacy",
        "troubleshooting",
    ):
        assert topic in text
    assert "unique `calorie_tracker_db`" in text
