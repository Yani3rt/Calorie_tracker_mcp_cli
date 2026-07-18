from datetime import date, time
from decimal import Decimal
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from calorie_tracker.domain.models import (
    Confidence,
    MealDraft,
    MealItemDraft,
    MealPatch,
    MealType,
)
from calorie_tracker.ports.repository import MealFilter


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class MealItemRequest(StrictRequest):
    name: str
    quantity: str
    estimated_calories: int = Field(strict=True, ge=0)
    estimated_protein_g: Decimal = Field(ge=0)
    confidence: Confidence
    notes: str | None = None

    @field_validator("quantity")
    @classmethod
    def quantity_is_nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("quantity is required")
        return value

    def to_domain(self) -> MealItemDraft:
        return MealItemDraft(
            name=self.name,
            quantity=self.quantity,
            estimated_calories=self.estimated_calories,
            estimated_protein_g=self.estimated_protein_g,
            confidence=self.confidence,
            notes=self.notes,
        )


class LogMealRequest(StrictRequest):
    idempotency_key: str
    local_date: date | None = None
    local_time: time | None = None
    meal_type: MealType
    meal_label: str | None = None
    items: tuple[MealItemRequest, ...] = ()
    estimated_total_calories: int = Field(strict=True, ge=0)
    estimated_total_protein_g: Decimal = Field(ge=0)
    confidence: Confidence
    raw_text: str
    notes: str | None = None
    estimated_total_carbohydrate_g: Decimal | None = Field(default=None, ge=0)
    estimated_total_fat_g: Decimal | None = Field(default=None, ge=0)
    estimated_total_fiber_g: Decimal | None = Field(default=None, ge=0)
    estimated_total_sugar_g: Decimal | None = Field(default=None, ge=0)
    estimated_total_sodium_mg: int | None = Field(default=None, strict=True, ge=0)

    def to_domain(self) -> MealDraft:
        return MealDraft(
            local_date=self.local_date,
            local_time=self.local_time,
            meal_type=self.meal_type,
            meal_label=self.meal_label,
            items=tuple(item.to_domain() for item in self.items),
            estimated_total_calories=self.estimated_total_calories,
            estimated_total_protein_g=self.estimated_total_protein_g,
            estimated_total_carbohydrate_g=self.estimated_total_carbohydrate_g,
            estimated_total_fat_g=self.estimated_total_fat_g,
            estimated_total_fiber_g=self.estimated_total_fiber_g,
            estimated_total_sugar_g=self.estimated_total_sugar_g,
            estimated_total_sodium_mg=self.estimated_total_sodium_mg,
            confidence=self.confidence,
            raw_text=self.raw_text,
            notes=self.notes,
        )


class MealPatchRequest(StrictRequest):
    local_date: date | None = None
    local_time: time | None = None
    meal_type: MealType | None = None
    meal_label: str | None = None
    items: tuple[MealItemRequest, ...] | None = None
    estimated_total_calories: int | None = Field(default=None, strict=True, ge=0)
    estimated_total_protein_g: Decimal | None = Field(default=None, ge=0)
    confidence: Confidence | None = None
    raw_text: str | None = None
    notes: str | None = None
    estimated_total_carbohydrate_g: Decimal | None = Field(default=None, ge=0)
    estimated_total_fat_g: Decimal | None = Field(default=None, ge=0)
    estimated_total_fiber_g: Decimal | None = Field(default=None, ge=0)
    estimated_total_sugar_g: Decimal | None = Field(default=None, ge=0)
    estimated_total_sodium_mg: int | None = Field(default=None, strict=True, ge=0)

    @model_validator(mode="after")
    def require_patch_field(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("At least one meal field is required.")
        non_nullable = {
            "local_date",
            "meal_type",
            "items",
            "estimated_total_calories",
            "estimated_total_protein_g",
            "confidence",
            "raw_text",
        }
        invalid_nulls = sorted(
            non_nullable
            & self.model_fields_set
            & {name for name in self.model_fields_set if getattr(self, name) is None}
        )
        if invalid_nulls:
            raise ValueError(f"Fields may not be null: {', '.join(invalid_nulls)}.")
        return self

    def to_domain(self) -> MealPatch:
        values: dict[str, Any] = {}
        for field_name in self.model_fields_set:
            value = getattr(self, field_name)
            if field_name == "items":
                assert value is not None
                values[field_name] = tuple(item.to_domain() for item in value)
            else:
                values[field_name] = value
        return MealPatch(**values)


class GoalsRequest(StrictRequest):
    effective_from_date: date
    daily_calorie_target: int = Field(strict=True, gt=0)
    daily_protein_g_target: Decimal = Field(gt=0)


GoalRequest = GoalsRequest


class MealFilterRequest(StrictRequest):
    start_date: date | None = None
    end_date: date | None = None
    meal_type: MealType | None = None
    confidence: Confidence | None = None
    search: str | None = None
    include_deleted: bool = False
    limit: int = Field(default=50, strict=True, ge=1, le=200)
    cursor: str | None = None

    def to_domain(self) -> MealFilter:
        return MealFilter(
            start_date=self.start_date,
            end_date=self.end_date,
            meal_type=self.meal_type,
            confidence=self.confidence,
            search=self.search,
            include_deleted=self.include_deleted,
            limit=self.limit,
            cursor=self.cursor,
        )


class SummaryRequest(StrictRequest):
    on_date: date | None = Field(default=None, alias="date")
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def select_date_or_range(self) -> Self:
        if self.on_date is not None:
            if self.start_date is not None or self.end_date is not None:
                raise ValueError("Use either date or start_date/end_date, not both.")
            return self
        if self.start_date is None or self.end_date is None:
            raise ValueError("Provide date or both start_date and end_date.")
        return self

    def range(self) -> tuple[date, date]:
        if self.on_date is not None:
            return self.on_date, self.on_date
        assert self.start_date is not None and self.end_date is not None
        return self.start_date, self.end_date


class ExportRequest(StrictRequest):
    format: str = "json"
    filters: MealFilterRequest = Field(default_factory=MealFilterRequest)
    output_path: Path | None = None
    overwrite: bool = False

    @model_validator(mode="after")
    def valid_format(self) -> Self:
        if self.format.lower() not in {"json", "csv"}:
            raise ValueError("Export format must be json or csv.")
        self.format = self.format.lower()
        return self
