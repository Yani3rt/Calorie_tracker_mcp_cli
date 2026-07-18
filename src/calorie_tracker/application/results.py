from collections.abc import Iterable, Mapping
from typing import Any

from calorie_tracker.domain.errors import CalorieTrackerError

SCHEMA_VERSION = 2


def success(data: Mapping[str, Any], warnings: Iterable[str] = ()) -> dict[str, Any]:
    return {
        "ok": True,
        "data": dict(data),
        "warnings": list(warnings),
        "meta": {"schema_version": SCHEMA_VERSION},
    }


def failure(error: CalorieTrackerError) -> dict[str, Any]:
    return {
        "ok": False,
        "error": {
            "code": error.code,
            "message": error.message,
            "details": dict(error.details),
        },
        "meta": {"schema_version": SCHEMA_VERSION},
    }
