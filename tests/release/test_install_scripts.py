import json
import os
import shutil
import subprocess
import sys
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
if [[ "${1:-}" == *"safe_managed.py" ]]; then
  exec "$REAL_PYTHON" "$@"
fi
if [[ "${1:-}" == "-m" && "${2:-}" == "venv" ]]; then
  target=$3
  if [[ -n "${FAKE_SWAP_MANAGED:-}" ]]; then
    mv -- "$FAKE_MANAGED_PATH" "$FAKE_DISPLACED_MANAGED_PATH"
    ln -s -- "$FAKE_VICTIM_PATH" "$FAKE_MANAGED_PATH"
  fi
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
        "REAL_PYTHON": sys.executable,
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
    assert "-m venv " in commands
    assert f"-m venv {managed / 'venv'}" not in commands
    assert f"pip install {wheel.resolve()}" in commands
    assert "pip install calorie-tracker-mcp" not in commands
    assert not (Path(env["HOME"]) / ".bashrc").exists()


def test_installer_never_writes_replacement_target_during_venv_creation(
    tmp_path: Path, fake_python: tuple[dict[str, str], Path]
) -> None:
    env, _ = fake_python
    wheel = tmp_path / "package.whl"
    wheel.touch()
    managed = Path(env["XDG_DATA_HOME"]) / "calorie-tracker"
    displaced = tmp_path / "displaced-managed"
    victim = tmp_path / "victim"
    victim.mkdir()
    env.update(
        {
            "FAKE_SWAP_MANAGED": "1",
            "FAKE_MANAGED_PATH": str(managed),
            "FAKE_DISPLACED_MANAGED_PATH": str(displaced),
            "FAKE_VICTIM_PATH": str(victim),
        }
    )

    result = _run(INSTALLER, wheel, env=env)

    assert result.returncode != 0
    assert not (victim / "venv").exists()
    assert not any(victim.iterdir())


def test_staged_path_rewrite_handles_canonicalized_temporary_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util

    helper_path = ROOT / "scripts" / "safe_managed.py"
    spec = importlib.util.spec_from_file_location("safe_managed_staged_path", helper_path)
    assert spec is not None and spec.loader is not None
    helper = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "safe_managed_staged_path", helper)
    spec.loader.exec_module(helper)

    real_parent = tmp_path / "real"
    staged_venv = real_parent / "venv"
    (staged_venv / "bin").mkdir(parents=True)
    alias_parent = tmp_path / "alias"
    alias_parent.symlink_to(real_parent, target_is_directory=True)
    entrypoint = staged_venv / "bin" / "calorie-tracker"
    entrypoint.write_text(
        f"#!{staged_venv.resolve()}/bin/python\n",
        encoding="utf-8",
    )
    logical_venv = tmp_path / "managed" / "venv"

    helper._rewrite_staged_paths(alias_parent / "venv", logical_venv)

    assert entrypoint.read_text(encoding="utf-8") == f"#!{logical_venv}/bin/python\n"


@pytest.mark.parametrize("script", [INSTALLER, UNINSTALLER])
def test_fedora_scripts_reject_a_symlinked_managed_root_without_touching_target(
    tmp_path: Path, fake_python: tuple[dict[str, str], Path], script: Path
) -> None:
    env, _ = fake_python
    data_home = Path(env["XDG_DATA_HOME"])
    data_home.mkdir()
    victim = tmp_path / "victim"
    (victim / "venv").mkdir(parents=True)
    marker = victim / "venv" / "keep"
    marker.write_text("safe", encoding="utf-8")
    (data_home / "calorie-tracker").symlink_to(victim, target_is_directory=True)
    arguments = (tmp_path / "package.whl",) if script == INSTALLER else ()
    if arguments:
        arguments[0].touch()

    result = _run(script, *arguments, env=env)

    assert result.returncode != 0
    assert "symbolic link" in result.stderr.lower()
    assert marker.read_text(encoding="utf-8") == "safe"


@pytest.mark.parametrize("script", [INSTALLER, UNINSTALLER])
def test_fedora_scripts_reject_symlinks_in_xdg_path_components(
    tmp_path: Path, fake_python: tuple[dict[str, str], Path], script: Path
) -> None:
    env, _ = fake_python
    real_root = tmp_path / "real-xdg"
    real_root.mkdir()
    linked_root = tmp_path / "linked-xdg"
    linked_root.symlink_to(real_root, target_is_directory=True)
    env["XDG_DATA_HOME"] = str(linked_root / "nested")
    arguments = (tmp_path / "package.whl",) if script == INSTALLER else ()
    if arguments:
        arguments[0].touch()

    result = _run(script, *arguments, env=env)

    assert result.returncode != 0
    assert "symbolic link" in result.stderr.lower()
    assert not (real_root / "nested" / "calorie-tracker").exists()


@pytest.mark.parametrize("delete_data", [False, True])
def test_pinned_removal_does_not_follow_managed_parent_replacement(
    tmp_path: Path, delete_data: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util

    helper_path = ROOT / "scripts" / "safe_managed.py"
    spec = importlib.util.spec_from_file_location("safe_managed", helper_path)
    assert spec is not None and spec.loader is not None
    helper = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "safe_managed", helper)
    spec.loader.exec_module(helper)

    data_root = tmp_path / "xdg"
    managed = data_root / "calorie-tracker"
    (managed / "venv").mkdir(parents=True)
    (managed / "profiles").mkdir()
    victim = tmp_path / "victim"
    (victim / "venv").mkdir(parents=True)
    victim_marker = victim / "venv" / "keep"
    victim_marker.write_text("safe", encoding="utf-8")
    displaced = tmp_path / "displaced-managed"
    original = helper._remove_tree_contents if delete_data else helper._remove_entry
    raced = False

    def racing_remove(*args, **kwargs):
        nonlocal raced
        if not raced:
            managed.rename(displaced)
            managed.symlink_to(victim, target_is_directory=True)
            raced = True
        return original(*args, **kwargs)

    target = "_remove_tree_contents" if delete_data else "_remove_entry"
    monkeypatch.setattr(helper, target, racing_remove)

    with pytest.raises(helper.UnsafeManagedPathError):
        helper.remove_managed(data_root, delete_data=delete_data)

    assert victim_marker.read_text(encoding="utf-8") == "safe"
    assert victim.is_dir()


def test_delete_data_final_leaf_swap_preserves_replacement_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util

    helper_path = ROOT / "scripts" / "safe_managed.py"
    spec = importlib.util.spec_from_file_location("safe_managed_final_swap", helper_path)
    assert spec is not None and spec.loader is not None
    helper = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "safe_managed_final_swap", helper)
    spec.loader.exec_module(helper)

    data_root = tmp_path / "xdg"
    managed = data_root / "calorie-tracker"
    managed.mkdir(parents=True)
    (managed / "private.db").write_text("managed data", encoding="utf-8")
    displaced = tmp_path / "displaced-managed"
    original_verify = helper._verify_pinned_binding
    verification_count = 0
    replacement_identity: tuple[int, int] | None = None

    def swap_after_final_validation(*args, **kwargs):
        nonlocal verification_count, replacement_identity
        original_verify(*args, **kwargs)
        verification_count += 1
        if verification_count == 2:
            managed.rename(displaced)
            managed.mkdir()
            status = managed.stat()
            replacement_identity = (status.st_dev, status.st_ino)

    monkeypatch.setattr(helper, "_verify_pinned_binding", swap_after_final_validation)

    with pytest.raises(helper.UnsafeManagedPathError):
        helper.remove_managed(data_root, delete_data=True)

    assert replacement_identity is not None
    status = managed.stat()
    assert (status.st_dev, status.st_ino) == replacement_identity


def test_delete_data_never_removes_a_replacement_at_the_private_tombstone_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util

    helper_path = ROOT / "scripts" / "safe_managed.py"
    spec = importlib.util.spec_from_file_location("safe_managed_tombstone_swap", helper_path)
    assert spec is not None and spec.loader is not None
    helper = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "safe_managed_tombstone_swap", helper)
    spec.loader.exec_module(helper)

    data_root = tmp_path / "xdg"
    managed = data_root / "calorie-tracker"
    managed.mkdir(parents=True)
    (managed / "private.db").write_text("private data", encoding="utf-8")
    displaced = tmp_path / "displaced-empty-tombstone"
    original_remove = helper._remove_tree_contents
    replacement: Path | None = None
    replacement_identity: tuple[int, int] | None = None

    def swap_tombstone_after_secure_erasure(directory_fd: int) -> None:
        nonlocal replacement, replacement_identity
        original_remove(directory_fd)
        tombstones = list(data_root.glob(".calorie-tracker-deleted-*"))
        assert len(tombstones) == 1
        tombstones[0].rename(displaced)
        replacement = tombstones[0]
        replacement.mkdir(mode=0o700)
        status = replacement.stat()
        replacement_identity = (status.st_dev, status.st_ino)

    monkeypatch.setattr(helper, "_remove_tree_contents", swap_tombstone_after_secure_erasure)

    result = helper.remove_managed(data_root, delete_data=True)

    assert result.existed is True
    assert not managed.exists()
    assert replacement is not None and replacement.is_dir()
    assert replacement_identity is not None
    status = replacement.stat()
    assert (status.st_dev, status.st_ino) == replacement_identity
    assert displaced.is_dir()
    assert not any(displaced.iterdir())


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
    tombstones = list(data_home.glob(".calorie-tracker-deleted-*"))
    assert len(tombstones) == 1
    assert tombstones[0].stat().st_mode & 0o777 == 0o700
    assert not any(tombstones[0].iterdir())

    wheel = data_home / "package.whl"
    wheel.touch()
    install = _run(INSTALLER, wheel, env=env)
    assert install.returncode == 0, install.stdout + install.stderr
    assert tombstones[0].is_dir()
    assert (managed / "venv").is_dir()
    uninstall = _run(UNINSTALLER, env=env)
    assert uninstall.returncode == 0, uninstall.stdout + uninstall.stderr
    assert tombstones[0].is_dir()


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
