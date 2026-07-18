#!/usr/bin/env bash
set -euo pipefail

usage() {
  printf 'Usage: %s /absolute/path/to/calorie_tracker_mcp-VERSION-py3-none-any.whl\n' "$0" >&2
}

if [[ $# -ne 1 ]]; then
  usage
  exit 2
fi

if ! command -v python3 >/dev/null 2>&1; then
  printf 'Error: python3 is required. Install Python 3.12 or newer first.\n' >&2
  exit 1
fi

read -r python_major python_minor < <(
  python3 -c 'import sys; print(sys.version_info.major, sys.version_info.minor)'
)
if ((python_major < 3 || (python_major == 3 && python_minor < 12))); then
  printf 'Error: Python 3.12 or newer is required; found %s.%s.\n' \
    "$python_major" "$python_minor" >&2
  exit 1
fi

wheel_input=$1
if [[ ! -f "$wheel_input" || "$wheel_input" != *.whl ]]; then
  printf 'Error: supply an existing wheel file ending in .whl: %s\n' "$wheel_input" >&2
  exit 2
fi
wheel_dir=$(cd -- "$(dirname -- "$wheel_input")" && pwd -P)
wheel_path="$wheel_dir/$(basename -- "$wheel_input")"

data_root=${XDG_DATA_HOME:-${HOME:?HOME must be set}/.local/share}
if [[ "$data_root" != /* ]]; then
  printf 'Error: XDG_DATA_HOME must be an absolute path.\n' >&2
  exit 2
fi
script_dir=$(cd -- "$(dirname -- "$0")" && pwd -P)
helper="$script_dir/safe_managed.py"
python_command=$(command -v python3)
data_root=${data_root%/}
if [[ -z "$data_root" ]]; then
  data_root=/
fi
if [[ "$data_root" == / ]]; then
  data_dir=/calorie-tracker
else
  data_dir="$data_root/calorie-tracker"
fi
venv_dir="$data_dir/venv"

printf 'Creating managed virtual environment: %s\n' "$venv_dir"
printf 'Installing supplied wheel: %s\n' "$wheel_path"
python3 "$helper" install "$data_root" "$wheel_path" \
  --python-command "$python_command" >/dev/null

cli_path="$venv_dir/bin/calorie-tracker"
mcp_path="$venv_dir/bin/calorie-tracker-mcp"
if [[ ! -x "$cli_path" || ! -x "$mcp_path" ]]; then
  printf 'Error: installation did not create both expected executables.\n' >&2
  exit 1
fi

cat <<EOF
Installation complete.

CLI executable: $cli_path
MCP executable: $mcp_path

Example MCP profile configuration:
{
  "command": "$mcp_path",
  "env": {
    "CALORIE_TRACKER_DB": "$data_dir/profiles/example/calories.db",
    "CALORIE_TRACKER_TIMEZONE": "America/New_York"
  }
}

Use a different CALORIE_TRACKER_DB absolute path for every agent profile.
No shell startup files were changed.
EOF
