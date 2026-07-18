import hashlib
import json
from decimal import Decimal
from enum import Enum

from calorie_tracker.domain.errors import ValidationError
from calorie_tracker.domain.models import MealDraft


def creation_fingerprint(draft: MealDraft, idempotency_key: str) -> str:
    """Return the SHA-256 digest of a canonical meal-creation request payload."""
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        raise ValidationError("idempotency key is required.")
    payload = {
        "idempotency_key": idempotency_key.strip(),
        "meal": _canonical_value(draft),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _canonical_value(value: object) -> object:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, MealDraft):
        return _canonical_value(
            {
                "local_date": (
                    value.local_date.isoformat() if value.local_date is not None else None
                ),
                "local_time": (
                    value.local_time.isoformat() if value.local_time is not None else None
                ),
                "meal_type": value.meal_type,
                "meal_label": value.meal_label,
                "items": value.items,
                "estimated_total_calories": value.estimated_total_calories,
                "estimated_total_protein_g": value.estimated_total_protein_g,
                "estimated_total_carbohydrate_g": value.estimated_total_carbohydrate_g,
                "estimated_total_fat_g": value.estimated_total_fat_g,
                "estimated_total_fiber_g": value.estimated_total_fiber_g,
                "estimated_total_sugar_g": value.estimated_total_sugar_g,
                "estimated_total_sodium_mg": value.estimated_total_sodium_mg,
                "confidence": value.confidence,
                "raw_text": value.raw_text,
                "notes": value.notes,
            }
        )
    if hasattr(value, "__dataclass_fields__"):
        return {
            field_name: _canonical_value(getattr(value, field_name))
            for field_name in value.__dataclass_fields__
        }
    if isinstance(value, tuple | list):
        return [_canonical_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _canonical_value(item) for key, item in value.items()}
    return value
