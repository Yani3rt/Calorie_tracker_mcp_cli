#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
CLI=${CALORIE_TRACKER_SMOKE_CLI:-$ROOT/.venv/bin/calorie-tracker}
PYTEST=${CALORIE_TRACKER_SMOKE_PYTEST:-$ROOT/.venv/bin/pytest}
TMP_ROOT=$(mktemp -d)
trap 'rm -rf -- "$TMP_ROOT"' EXIT

export CALORIE_TRACKER_DB="$TMP_ROOT/calories.db"
export CALORIE_TRACKER_TIMEZONE=America/New_York

"$CLI" doctor
"$CLI" meal add --input-json '{
  "idempotency_key":"fedora-smoke-1",
  "local_date":"2026-07-17",
  "meal_type":"lunch",
  "estimated_total_calories":500,
  "estimated_total_protein_g":35,
  "confidence":"medium",
  "raw_text":"Fedora smoke-test lunch"
}'
"$CLI" summary --date 2026-07-17
"$PYTEST" "$ROOT/tests/interfaces/test_mcp_tools.py" -q
