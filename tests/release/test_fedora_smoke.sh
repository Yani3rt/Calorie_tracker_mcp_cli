#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)

usage() {
  printf 'Usage: %s [WHEEL]\n' "$0" >&2
}

case $# in
  0)
    shopt -s nullglob
    wheels=("$ROOT"/dist/calorie_tracker_mcp-*.whl)
    shopt -u nullglob
    if ((${#wheels[@]} != 1)); then
      printf 'Expected exactly one wheel in %s/dist; found %s.\n' \
        "$ROOT" "${#wheels[@]}" >&2
      exit 2
    fi
    wheel_input=${wheels[0]}
    ;;
  1)
    wheel_input=$1
    ;;
  *)
    usage
    exit 2
    ;;
esac

if [[ ! -f "$wheel_input" || "$wheel_input" != *.whl ]]; then
  printf 'Wheel does not exist or does not end in .whl: %s\n' "$wheel_input" >&2
  exit 2
fi
wheel_dir=$(cd -- "$(dirname -- "$wheel_input")" && pwd -P)
wheel_path="$wheel_dir/$(basename -- "$wheel_input")"

python_command=${CALORIE_TRACKER_SMOKE_PYTHON:-python3}
if ! command -v "$python_command" >/dev/null 2>&1; then
  printf 'Python command not found: %s\n' "$python_command" >&2
  exit 1
fi

tmp_parent=${TMPDIR:-/tmp}
tmp_root=$(mktemp -d "${tmp_parent%/}/calorie tracker smoke.XXXXXX")
trap 'rm -rf -- "$tmp_root"' EXIT
venv_dir="$tmp_root/wheel venv"
work_dir="$tmp_root/work directory"
mkdir -p -- "$work_dir"

"$python_command" -m venv "$venv_dir"
"$venv_dir/bin/pip" install "$wheel_path"

# Prevent the checkout or a caller-provided Python path from shadowing the wheel.
unset PYTHONPATH
unset PYTHONHOME
cd -- "$work_dir"

"$venv_dir/bin/python" - "$ROOT" <<'PY'
from pathlib import Path
import site
import sys

import calorie_tracker

origin = Path(calorie_tracker.__file__).resolve()
site_packages = tuple(Path(path).resolve() for path in site.getsitepackages())
repo_src = (Path(sys.argv[1]) / "src").resolve()

if not any(origin.is_relative_to(path) for path in site_packages):
    raise SystemExit(f"calorie_tracker did not import from venv site-packages: {origin}")
if origin.is_relative_to(repo_src):
    raise SystemExit(f"calorie_tracker imported from checkout source: {origin}")
print(f"Installed package origin: {origin}")
PY

export CALORIE_TRACKER_DB="$tmp_root/profile data/calories.db"
export CALORIE_TRACKER_TIMEZONE=America/New_York

"$venv_dir/bin/calorie-tracker" doctor >"$tmp_root/doctor.json"
"$venv_dir/bin/calorie-tracker" meal add --input-json '{
  "idempotency_key":"fedora-smoke-1",
  "local_date":"2026-07-17",
  "meal_type":"lunch",
  "estimated_total_calories":500,
  "estimated_total_protein_g":35,
  "estimated_total_carbohydrate_g":42.3,
  "confidence":"medium",
  "raw_text":"Fedora smoke-test lunch"
}' >"$tmp_root/meal.json"
"$venv_dir/bin/calorie-tracker" summary --date 2026-07-17 >"$tmp_root/summary.json"

"$venv_dir/bin/python" - \
  "$tmp_root/doctor.json" "$tmp_root/meal.json" "$tmp_root/summary.json" <<'PY'
import json
from pathlib import Path
import sys

doctor, meal, summary = (
    json.loads(Path(path).read_text(encoding="utf-8")) for path in sys.argv[1:]
)
assert doctor["ok"] is True
assert doctor["data"]["doctor"]["schema_version"] == 2
assert meal["ok"] is True
assert meal["data"]["meal"]["idempotency_key"] == "fedora-smoke-1"
assert meal["data"]["meal"]["estimated_total_carbohydrate_g"] == 42.3
assert summary["ok"] is True
assert summary["data"]["summary"]["meal_count"] == 1
PY

"$venv_dir/bin/python" - "$venv_dir/bin/calorie-tracker-mcp" <<'PY'
import os
import sys
import tempfile

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

expected_tools = {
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


async def discover() -> set[str]:
    parameters = StdioServerParameters(command=sys.argv[1], env=dict(os.environ))
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr:
        async with (
            stdio_client(parameters, errlog=stderr) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            result = await session.list_tools()
        stderr.seek(0)
        diagnostics = stderr.read()
    if "Traceback" in diagnostics:
        raise AssertionError(diagnostics)
    return {tool.name for tool in result.tools}


tools = anyio.run(discover)
assert tools == expected_tools
print(f"MCP tool discovery passed: {len(tools)} tools")
PY

printf 'Fedora release smoke passed using wheel: %s\n' "$wheel_path"
