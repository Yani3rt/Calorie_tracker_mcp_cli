#!/usr/bin/env bash
set -euo pipefail

usage() {
  printf 'Usage: %s [--delete-data]\n' "$0" >&2
}

delete_data=false
case $# in
  0) ;;
  1)
    if [[ "$1" != "--delete-data" ]]; then
      usage
      exit 2
    fi
    delete_data=true
    ;;
  *)
    usage
    exit 2
    ;;
esac

data_root=${XDG_DATA_HOME:-${HOME:?HOME must be set}/.local/share}
if [[ "$data_root" != /* || "$data_root" == *"/../"* || "$data_root" == */.. ]]; then
  printf 'Error: refusing unsafe data root: %s\n' "$data_root" >&2
  exit 2
fi

data_dir="${data_root%/}/calorie-tracker"
if [[ "$data_dir" == "/calorie-tracker" || "$data_dir" == "/" ]]; then
  printf 'Error: refusing unsafe data directory: %s\n' "$data_dir" >&2
  exit 2
fi
script_dir=$(cd -- "$(dirname -- "$0")" && pwd -P)
helper="$script_dir/safe_managed.py"
helper_args=(remove "$data_root")
if [[ "$delete_data" == true ]]; then
  helper_args+=(--delete-data)
  printf 'Deleting data directory: %s\n' "$data_dir"
else
  printf 'Removing managed virtual environment: %s\n' "$data_dir/venv"
fi
removal_output=$(python3 "$helper" "${helper_args[@]}")
removal_status=$(printf '%s\n' "$removal_output" | sed -n '1p')

if [[ "$delete_data" == false ]]; then
  if [[ "$removal_status" == "absent" ]]; then
    printf 'Managed virtual environment is already absent: %s\n' "$data_dir/venv"
  fi
  printf 'Profile data preserved at: %s\n' "$data_dir"
  printf 'Run this script with --delete-data only if you intend to remove that exact path.\n'
fi
