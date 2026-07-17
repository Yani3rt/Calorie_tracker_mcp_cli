import json
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError as PydanticValidationError

from calorie_tracker.interfaces.contracts import LogMealRequest, MealFilterRequest

CLI = Path(__file__).parents[2] / ".venv" / "bin" / "calorie-tracker"


def run_cli(*args: str, input: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(CLI), *args], input=input, text=True, capture_output=True, check=False
    )


def meal_payload(key: str = "cli-contract-1") -> dict[str, object]:
    return {
        "idempotency_key": key,
        "local_date": "2026-07-17",
        "meal_type": "lunch",
        "estimated_total_calories": 500,
        "estimated_total_protein_g": 35,
        "confidence": "medium",
        "raw_text": "CLI contract lunch",
    }


def test_contracts_forbid_unknown_fields() -> None:
    with pytest.raises(PydanticValidationError, match="extra_forbidden"):
        LogMealRequest.model_validate({**meal_payload(), "surprise": True})
    with pytest.raises(PydanticValidationError, match="extra_forbidden"):
        MealFilterRequest.model_validate({"unknown_filter": "value"})


def test_contracts_do_not_coerce_boolean_or_string_calories() -> None:
    with pytest.raises(PydanticValidationError, match="int_type"):
        LogMealRequest.model_validate({**meal_payload(), "estimated_total_calories": "500"})
    with pytest.raises(PydanticValidationError, match="int_type"):
        LogMealRequest.model_validate({**meal_payload(), "estimated_total_calories": True})


@pytest.mark.parametrize("source", ["file", "json", "stdin"])
def test_meal_add_accepts_every_json_input_source(tmp_path: Path, source: str) -> None:
    db = tmp_path / f"{source}.db"
    payload = meal_payload(f"source-{source}")
    if source == "file":
        input_file = tmp_path / "meal.json"
        input_file.write_text(json.dumps(payload), encoding="utf-8")
        result = run_cli("--db", str(db), "meal", "add", "--input", str(input_file))
    elif source == "json":
        result = run_cli("meal", "add", "--input-json", json.dumps(payload), "--db", str(db))
    else:
        result = run_cli("meal", "add", "--input", "-", "--db", str(db), input=json.dumps(payload))

    assert result.returncode == 0
    assert result.stderr == ""
    assert result.stdout.endswith("\n")
    assert "\n " not in result.stdout
    envelope = json.loads(result.stdout)
    assert envelope["ok"] is True
    assert set(envelope["data"]) == {"meal", "audit", "daily_totals", "replayed"}


def test_pretty_json_and_global_flags_after_commands(tmp_path: Path) -> None:
    result = run_cli("doctor", "--pretty", "--db", str(tmp_path / "calories.db"))
    assert result.returncode == 0
    assert result.stderr == ""
    assert '\n  "data"' in result.stdout
    assert json.loads(result.stdout)["ok"] is True


def test_invalid_json_is_structured_validation_error(tmp_path: Path) -> None:
    result = run_cli("--db", str(tmp_path / "calories.db"), "meal", "add", "--input-json", "{")
    assert result.returncode == 2
    assert result.stderr == ""
    assert "Traceback" not in result.stdout
    assert json.loads(result.stdout)["error"]["code"] == "validation_error"
