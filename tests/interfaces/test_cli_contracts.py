import json
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError as PydanticValidationError

from calorie_tracker.interfaces.contracts import LogMealRequest, MealFilterRequest, MealPatchRequest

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


NUTRIENT_FIELDS = (
    "estimated_total_carbohydrate_g",
    "estimated_total_fat_g",
    "estimated_total_fiber_g",
    "estimated_total_sugar_g",
    "estimated_total_sodium_mg",
)


@pytest.mark.parametrize("request_type", [LogMealRequest, MealPatchRequest])
def test_optional_nutrients_may_be_omitted_or_null(request_type: type[object]) -> None:
    base_payload = meal_payload() if request_type is LogMealRequest else {"notes": "updated"}
    omitted = request_type.model_validate(base_payload)  # type: ignore[attr-defined]
    explicit_nulls = request_type.model_validate(  # type: ignore[attr-defined]
        {**base_payload, **dict.fromkeys(NUTRIENT_FIELDS)}
    )

    assert not omitted.model_fields_set.intersection(NUTRIENT_FIELDS)  # type: ignore[attr-defined]
    assert explicit_nulls.model_fields_set.issuperset(NUTRIENT_FIELDS)  # type: ignore[attr-defined]
    assert all(getattr(explicit_nulls, field) is None for field in NUTRIENT_FIELDS)
    omitted_domain = omitted.to_domain()  # type: ignore[attr-defined]
    explicit_nulls_domain = explicit_nulls.to_domain()  # type: ignore[attr-defined]
    if request_type is LogMealRequest:
        assert all(getattr(omitted_domain, field) is None for field in NUTRIENT_FIELDS)
    else:
        assert all(getattr(omitted_domain, field) is not None for field in NUTRIENT_FIELDS)
    assert all(getattr(explicit_nulls_domain, field) is None for field in NUTRIENT_FIELDS)


@pytest.mark.parametrize("request_type", [LogMealRequest, MealPatchRequest])
@pytest.mark.parametrize("invalid_sodium", [True, "730"])
def test_optional_sodium_requires_a_strict_integer(
    request_type: type[object], invalid_sodium: object
) -> None:
    base_payload = meal_payload() if request_type is LogMealRequest else {"notes": "updated"}
    with pytest.raises(PydanticValidationError, match="int_type"):
        request_type.model_validate(  # type: ignore[attr-defined]
            {**base_payload, "estimated_total_sodium_mg": invalid_sodium}
        )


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
