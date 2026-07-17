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

if [[ -d "$data_root" ]]; then
  data_root=$(cd -- "$data_root" && pwd -P)
fi
data_dir="${data_root%/}/calorie-tracker"
if [[ "$data_dir" == "/calorie-tracker" || "$data_dir" == "/" ]]; then
  printf 'Error: refusing unsafe data directory: %s\n' "$data_dir" >&2
  exit 2
fi
venv_dir="$data_dir/venv"

if [[ -e "$venv_dir" || -L "$venv_dir" ]]; then
  printf 'Removing managed virtual environment: %s\n' "$venv_dir"
  rm -rf -- "$venv_dir"
else
  printf 'Managed virtual environment is already absent: %s\n' "$venv_dir"
fi

if [[ "$delete_data" == true ]]; then
  printf 'Deleting data directory: %s\n' "$data_dir"
  rm -rf -- "$data_dir"
else
  printf 'Profile data preserved at: %s\n' "$data_dir"
  printf 'Run this script with --delete-data only if you intend to remove that exact path.\n'
fi
