import json
import os
import shutil
import site
import subprocess
import sys
import tarfile
import tempfile
import venv
import zipfile
from collections.abc import Iterator
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).parents[2]
EXPECTED_TOOLS = {
    "delete_meal",
    "export_meals",
    "get_goals",
    "get_meal",
    "get_meal_history",
    "get_summary",
    "list_meals",
    "log_meal",
    "restore_meal",
    "set_goals",
    "update_meal",
}


def _run(*args: str | Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(arg) for arg in args],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


@pytest.fixture(scope="session")
def wheel_path() -> Path:
    shutil.rmtree(ROOT / "dist", ignore_errors=True)
    result = _run(
        sys.executable,
        "-m",
        "build",
        "--no-isolation",
        "--wheel",
        "--outdir",
        ROOT / "dist",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    wheels = list((ROOT / "dist").glob("calorie_tracker_mcp-*.whl"))
    assert len(wheels) == 1
    return wheels[0]


@pytest.fixture()
def installed_wheel(tmp_path: Path, wheel_path: Path) -> Iterator[Path]:
    environment = tmp_path / "wheel-venv"
    venv.EnvBuilder(with_pip=True).create(environment)
    python = environment / "bin" / "python"
    result = _run(python, "-m", "pip", "install", "--no-deps", wheel_path)
    assert result.returncode == 0, result.stdout + result.stderr

    # Release tests are intentionally offline. The wheel under test is isolated in the
    # temporary venv; only its already-approved runtime dependencies are bridged from
    # the development environment.
    dependency_bridge = (
        Path(
            _run(
                python,
                "-c",
                "import site; print(site.getsitepackages()[0])",
            ).stdout.strip()
        )
        / "release-test-dependencies.pth"
    )
    dependency_bridge.write_text(site.getsitepackages()[0] + "\n", encoding="utf-8")
    yield environment


def test_wheel_contains_sql_migrations(wheel_path: Path) -> None:
    with zipfile.ZipFile(wheel_path) as wheel:
        members = set(wheel.namelist())
    assert "calorie_tracker/adapters/migrations/002_initial_v2.sql" in members
    assert "calorie_tracker/adapters/migrations/001_initial.sql" not in members


def test_wheel_identifies_as_v2_release(wheel_path: Path) -> None:
    assert wheel_path.name == "calorie_tracker_mcp-0.2.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel_path) as wheel:
        metadata = wheel.read("calorie_tracker_mcp-0.2.0.dist-info/METADATA").decode()
        package_init = wheel.read("calorie_tracker/__init__.py").decode()
    assert "Version: 0.2.0\n" in metadata
    assert '__version__ = "0.2.0"' in package_init


@pytest.fixture(scope="session")
def sdist_path() -> Path:
    result = _run(
        sys.executable,
        "-m",
        "build",
        "--no-isolation",
        "--sdist",
        "--outdir",
        ROOT / "dist",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    sdists = list((ROOT / "dist").glob("calorie_tracker_mcp-*.tar.gz"))
    assert len(sdists) == 1
    return sdists[0]


def test_sdist_contains_fedora_operations_and_mcp_example(sdist_path: Path) -> None:
    with tarfile.open(sdist_path, "r:gz") as archive:
        members = {Path(name).as_posix() for name in archive.getnames()}

    required_suffixes = {
        "scripts/install-fedora.sh",
        "scripts/uninstall-fedora.sh",
        "scripts/safe_managed.py",
        "docs/examples/mcp-config.json",
    }
    for suffix in required_suffixes:
        assert any(member.endswith(suffix) for member in members), suffix


def test_readme_release_commands_reference_assets_shipped_in_sdist(sdist_path: Path) -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "./scripts/install-fedora.sh" in text
    assert "./scripts/uninstall-fedora.sh" in text
    assert "quantity" in text.lower()
    assert "future" in text.lower()


def test_readme_documents_v2_nutrient_and_database_contract() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    normalized = " ".join(text.split())
    assert "calorie_tracker_mcp-0.2.0-py3-none-any.whl" in text
    for field in (
        "estimated_total_carbohydrate_g",
        "estimated_total_fat_g",
        "estimated_total_fiber_g",
        "estimated_total_sugar_g",
        "estimated_total_sodium_mg",
    ):
        assert field in text
    assert "all five estimates are optional" in normalized.lower()
    assert "missing summary values count as zero" in normalized.lower()
    assert "gram values use one decimal place" in normalized.lower()
    assert "sodium uses whole milligrams" in normalized.lower()
    assert "meal items remain calorie/protein-only" in normalized.lower()
    assert "Back up and retain the V1 database" in normalized
    assert "configure CALORIE_TRACKER_DB to a new path" in normalized
    assert "V2 never migrates, resets, or overwrites a V1 database." in normalized


def test_readme_documents_v1_to_v2_operational_upgrade() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    normalized = " ".join(text.split())

    assert "## Upgrade from V1 to V2" in text
    assert 'V1_DB="$HOME/.local/share/calorie-tracker/profiles/alex/calories.db"' in text
    assert 'V2_DB="$HOME/.local/share/calorie-tracker/profiles/alex-v2/calories.db"' in text
    assert (
        'V1_WHEEL="$HOME/private/calorie_tracker_mcp-0.1.0-py3-none-any.whl"' in text
    )
    assert 'V2_WHEEL="$PWD/dist/calorie_tracker_mcp-0.2.0-py3-none-any.whl"' in text
    assert 'CALORIE_TRACKER_DB="$V1_DB" "$CLI" db backup "$V1_BACKUP"' in text
    assert './scripts/install-fedora.sh "$V2_WHEEL"' in text
    assert 'export CALORIE_TRACKER_DB="$V2_DB"' in text
    assert '"$CLI" doctor --pretty' in text
    assert (
        '"command": "/home/alex/.local/share/calorie-tracker/venv/bin/'
        'calorie-tracker-mcp"' in text
    )
    assert (
        '"CALORIE_TRACKER_DB": "/home/alex/.local/share/calorie-tracker/'
        'profiles/alex-v2/calories.db"' in text
    )
    assert "restart the mcp client" in normalized.lower()
    assert "does not import or migrate V1 meal data" in normalized
    assert './scripts/install-fedora.sh "$V1_WHEEL"' in text


def test_wheel_installs_package_and_both_console_scripts(installed_wheel: Path) -> None:
    python = installed_wheel / "bin" / "python"
    result = _run(
        python,
        "-c",
        "import calorie_tracker; print(calorie_tracker.__file__)",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert str(installed_wheel) in result.stdout
    assert (installed_wheel / "bin" / "calorie-tracker").is_file()
    assert (installed_wheel / "bin" / "calorie-tracker-mcp").is_file()


def test_installed_cli_runs_migrations_and_doctor(installed_wheel: Path, tmp_path: Path) -> None:
    database = tmp_path / "profile" / "calories.db"
    env = {
        **os.environ,
        "CALORIE_TRACKER_DB": str(database),
        "CALORIE_TRACKER_TIMEZONE": "America/New_York",
    }
    result = _run(installed_wheel / "bin" / "calorie-tracker", "doctor", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr == ""
    envelope = json.loads(result.stdout)
    assert envelope["ok"] is True
    assert envelope["data"]["doctor"]["schema_version"] == 2
    assert envelope["data"]["doctor"]["integrity_status"] == "ok"
    assert database.is_file()


def test_installed_mcp_executable_supports_official_tool_discovery(
    installed_wheel: Path, tmp_path: Path
) -> None:
    async def discover() -> set[str]:
        parameters = StdioServerParameters(
            command=str(installed_wheel / "bin" / "calorie-tracker-mcp"),
            env={
                **os.environ,
                "CALORIE_TRACKER_DB": str(tmp_path / "mcp.db"),
                "CALORIE_TRACKER_TIMEZONE": "America/New_York",
            },
        )
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr:
            async with (
                stdio_client(parameters, errlog=stderr) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                result = await session.list_tools()
            stderr.seek(0)
            assert "Traceback" not in stderr.read()
            return {tool.name for tool in result.tools}

    assert anyio.run(discover) == EXPECTED_TOOLS
