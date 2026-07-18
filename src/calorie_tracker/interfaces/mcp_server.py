from __future__ import annotations

import logging
import traceback
from collections.abc import Callable
from datetime import date as Date
from datetime import time as Time
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.tools.base import Tool
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError

from calorie_tracker.application.results import failure, success
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import (
    CalorieTrackerError,
    ConfigurationError,
    StorageError,
    ValidationError,
)
from calorie_tracker.domain.models import Confidence, MealType
from calorie_tracker.interfaces.cli import ServiceContainer, create_service_container
from calorie_tracker.interfaces.contracts import (
    ExportRequest,
    GoalsRequest,
    LogMealRequest,
    MealFilterRequest,
    MealItemRequest,
    MealPatchRequest,
    StrictRequest,
    SummaryRequest,
)
from calorie_tracker.ports.repository import RevisionRecord

logger = logging.getLogger(__name__)

Envelope = dict[str, Any]
Operation = Callable[[ServiceContainer], Envelope]
ToolFunction = Callable[..., Envelope]
NonNegativeCalories = Annotated[int, Field(strict=True, ge=0)]
PositiveCalories = Annotated[int, Field(strict=True, gt=0)]
PositiveRevision = Annotated[int, Field(strict=True, ge=1)]
PageLimit = Annotated[int, Field(strict=True, ge=1, le=200)]


class _MealIdRequest(StrictRequest):
    meal_id: str
    include_deleted: bool = False


class _UpdateMealRequest(StrictRequest):
    meal_id: str
    expected_revision: PositiveRevision
    patch: MealPatchRequest


class _RevisionMealRequest(StrictRequest):
    meal_id: str
    expected_revision: PositiveRevision


class _MealHistoryRequest(StrictRequest):
    meal_id: str
    include_snapshots: bool = False


class _GoalsForDateRequest(StrictRequest):
    date: Date


class _RawArgumentsTool(Tool):
    request_model: type[BaseModel] = Field(exclude=True)

    async def run(
        self,
        arguments: dict[str, Any],
        context: Any = None,
        convert_result: bool = False,
    ) -> Any:
        del context, convert_result
        try:
            request = self.request_model.model_validate(arguments)
        except PydanticValidationError as error:
            return _validation_failure(error)
        values = {
            field.alias or name: getattr(request, name)
            for name, field in request.__class__.model_fields.items()
        }
        return self.fn(**values)


_READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_ADDITIVE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)
_IDEMPOTENT_ADDITIVE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_DESTRUCTIVE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=False,
    openWorldHint=False,
)
_RESTORATIVE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)


def _create_services() -> ServiceContainer:
    settings = Settings.resolve()
    try:
        ZoneInfo(settings.initial_timezone)
    except (TypeError, ZoneInfoNotFoundError):
        raise ConfigurationError("Configured timezone is invalid.") from None
    return create_service_container(settings)


def _validation_failure(error: PydanticValidationError) -> Envelope:
    return failure(
        ValidationError(
            "Request validation failed.",
            {"errors": error.errors(include_url=False, include_context=False)},
        )
    )


def _execute(operation: Operation, *, sensitive_values: tuple[str, ...] = ()) -> Envelope:
    try:
        services = _create_services()
        try:
            return operation(services)
        finally:
            services.repository.close()
    except PydanticValidationError as error:
        return _validation_failure(error)
    except CalorieTrackerError as error:
        return failure(error)
    except Exception:
        diagnostic = traceback.format_exc()
        for value in sensitive_values:
            if value:
                diagnostic = diagnostic.replace(value, "[REDACTED]")
        logger.error("Unexpected MCP tool failure\n%s", diagnostic.rstrip())
        return failure(StorageError())


def _meal_input_secrets(
    *,
    raw_text: str | None,
    meal_label: str | None,
    notes: str | None,
    items: tuple[MealItemRequest, ...],
) -> tuple[str, ...]:
    values = [raw_text, meal_label, notes]
    for item in items:
        values.extend((item.name, item.quantity, item.notes))
    return tuple(value for value in values if value)


def _patch_input_secrets(patch: MealPatchRequest) -> tuple[str, ...]:
    items = patch.items or ()
    return _meal_input_secrets(
        raw_text=patch.raw_text,
        meal_label=patch.meal_label,
        notes=patch.notes,
        items=items,
    )


def _revision_dict(record: RevisionRecord) -> dict[str, object]:
    return {
        "meal_id": record.meal_id,
        "revision": record.revision,
        "action": record.action.value,
        "changed_at": record.changed_at.isoformat(),
        "snapshot": record.snapshot,
    }


_REGISTERED_TOOLS: list[Tool] = []


def _tool(
    *,
    request_model: type[BaseModel],
    description: str,
    annotations: ToolAnnotations,
) -> Callable[[ToolFunction], ToolFunction]:
    def decorator(function: ToolFunction) -> ToolFunction:
        registered = Tool.from_function(
            function,
            description=description,
            annotations=annotations,
            structured_output=True,
        )
        _REGISTERED_TOOLS.append(
            _RawArgumentsTool(
                fn=registered.fn,
                name=registered.name,
                title=registered.title,
                description=registered.description,
                parameters=request_model.model_json_schema(by_alias=True),
                fn_metadata=registered.fn_metadata,
                is_async=registered.is_async,
                context_kwarg=registered.context_kwarg,
                annotations=registered.annotations,
                icons=registered.icons,
                meta=registered.meta,
                request_model=request_model,
            )
        )
        return function

    return decorator


@_tool(
    request_model=LogMealRequest,
    description="Log a meal using caller-supplied estimates and an idempotency key.",
    annotations=_IDEMPOTENT_ADDITIVE,
)
def log_meal(
    idempotency_key: str,
    meal_type: MealType,
    estimated_total_calories: NonNegativeCalories,
    estimated_total_protein_g: Decimal,
    confidence: Confidence,
    raw_text: str,
    local_date: Date | None = None,
    local_time: Time | None = None,
    meal_label: str | None = None,
    items: tuple[MealItemRequest, ...] = (),
    notes: str | None = None,
    estimated_total_carbohydrate_g: Decimal | None = None,
    estimated_total_fat_g: Decimal | None = None,
    estimated_total_fiber_g: Decimal | None = None,
    estimated_total_sugar_g: Decimal | None = None,
    estimated_total_sodium_mg: NonNegativeCalories | None = None,
) -> Envelope:
    def operation(services: ServiceContainer) -> Envelope:
        request = LogMealRequest.model_validate(
            {
                "idempotency_key": idempotency_key,
                "local_date": local_date,
                "local_time": local_time,
                "meal_type": meal_type,
                "meal_label": meal_label,
                "items": items,
                "estimated_total_calories": estimated_total_calories,
                "estimated_total_protein_g": estimated_total_protein_g,
                "estimated_total_carbohydrate_g": estimated_total_carbohydrate_g,
                "estimated_total_fat_g": estimated_total_fat_g,
                "estimated_total_fiber_g": estimated_total_fiber_g,
                "estimated_total_sugar_g": estimated_total_sugar_g,
                "estimated_total_sodium_mg": estimated_total_sodium_mg,
                "confidence": confidence,
                "raw_text": raw_text,
                "notes": notes,
            }
        )
        result = services.meals.log_meal(request.idempotency_key, request.to_domain())
        return success(
            {
                "meal": result.meal.to_dict(),
                "audit": result.audit.to_dict(),
                "daily_totals": result.daily_totals.to_dict(),
                "replayed": result.replayed,
            },
            result.warnings,
        )

    return _execute(
        operation,
        sensitive_values=_meal_input_secrets(
            raw_text=raw_text,
            meal_label=meal_label,
            notes=notes,
            items=items,
        ),
    )


@_tool(
    request_model=_MealIdRequest,
    description="Get one meal by its server-generated id.",
    annotations=_READ_ONLY,
)
def get_meal(meal_id: str, include_deleted: bool = False) -> Envelope:
    return _execute(
        lambda services: success(
            {"meal": services.meals.get_meal(meal_id, include_deleted=include_deleted).to_dict()}
        )
    )


@_tool(
    request_model=MealFilterRequest,
    description="List meals using bounded profile-local filters.",
    annotations=_READ_ONLY,
)
def list_meals(
    start_date: Date | None = None,
    end_date: Date | None = None,
    meal_type: MealType | None = None,
    confidence: Confidence | None = None,
    search: str | None = None,
    include_deleted: bool = False,
    limit: PageLimit = 50,
    cursor: str | None = None,
) -> Envelope:
    def operation(services: ServiceContainer) -> Envelope:
        request = MealFilterRequest.model_validate(
            {
                "start_date": start_date,
                "end_date": end_date,
                "meal_type": meal_type,
                "confidence": confidence,
                "search": search,
                "include_deleted": include_deleted,
                "limit": limit,
                "cursor": cursor,
            }
        )
        page = services.meals.list_meals(request.to_domain())
        return success(
            {
                "meals": [meal.to_dict() for meal in page.items],
                "page": {
                    "total": page.total,
                    "limit": page.limit,
                    "next_cursor": page.next_cursor,
                    "offset": page.offset,
                },
            }
        )

    return _execute(operation)


@_tool(
    request_model=_UpdateMealRequest,
    description="Update selected meal fields after checking its expected revision.",
    annotations=_DESTRUCTIVE,
)
def update_meal(
    meal_id: str, expected_revision: PositiveRevision, patch: MealPatchRequest
) -> Envelope:
    def operation(services: ServiceContainer) -> Envelope:
        result = services.meals.update_meal(meal_id, expected_revision, patch.to_domain())
        return success(
            {"meal": result.meal.to_dict(), "audit": result.audit.to_dict()},
            result.warnings,
        )

    return _execute(operation, sensitive_values=_patch_input_secrets(patch))


@_tool(
    request_model=_RevisionMealRequest,
    description="Soft-delete a meal after checking its expected revision.",
    annotations=_DESTRUCTIVE,
)
def delete_meal(meal_id: str, expected_revision: PositiveRevision) -> Envelope:
    return _execute(
        lambda services: success(
            {"meal": services.meals.delete_meal(meal_id, expected_revision).to_dict()}
        )
    )


@_tool(
    request_model=_RevisionMealRequest,
    description="Restore a soft-deleted meal after checking its expected revision.",
    annotations=_RESTORATIVE,
)
def restore_meal(meal_id: str, expected_revision: PositiveRevision) -> Envelope:
    return _execute(
        lambda services: success(
            {"meal": services.meals.restore_meal(meal_id, expected_revision).to_dict()}
        )
    )


@_tool(
    request_model=_MealHistoryRequest,
    description="Get immutable revision history for one meal.",
    annotations=_READ_ONLY,
)
def get_meal_history(meal_id: str, include_snapshots: bool = False) -> Envelope:
    return _execute(
        lambda services: success(
            {
                "history": [
                    _revision_dict(record)
                    for record in services.meals.get_history(
                        meal_id, include_snapshots=include_snapshots
                    )
                ]
            }
        )
    )


@_tool(
    request_model=GoalsRequest,
    description="Set effective-dated daily calorie and protein goals.",
    annotations=_ADDITIVE,
)
def set_goals(
    effective_from_date: Date,
    daily_calorie_target: PositiveCalories,
    daily_protein_g_target: Decimal,
) -> Envelope:
    def operation(services: ServiceContainer) -> Envelope:
        request = GoalsRequest.model_validate(
            {
                "effective_from_date": effective_from_date,
                "daily_calorie_target": daily_calorie_target,
                "daily_protein_g_target": daily_protein_g_target,
            }
        )
        return success(
            {
                "goal": services.goals.set_goals(
                    request.effective_from_date,
                    request.daily_calorie_target,
                    request.daily_protein_g_target,
                ).to_dict()
            }
        )

    return _execute(operation)


@_tool(
    request_model=_GoalsForDateRequest,
    description="Get the goals applicable on a profile-local date.",
    annotations=_READ_ONLY,
)
def get_goals(date: Date) -> Envelope:
    def operation(services: ServiceContainer) -> Envelope:
        request = SummaryRequest.model_validate({"date": date})
        on_date, _ = request.range()
        goal = services.goals.get_goals(on_date)
        return success({"goal": goal.to_dict() if goal is not None else None})

    return _execute(operation)


@_tool(
    request_model=SummaryRequest,
    description="Summarize meals for one date or an inclusive date range.",
    annotations=_READ_ONLY,
)
def get_summary(
    date: Date | None = None,
    start_date: Date | None = None,
    end_date: Date | None = None,
) -> Envelope:
    def operation(services: ServiceContainer) -> Envelope:
        request = SummaryRequest.model_validate(
            {"date": date, "start_date": start_date, "end_date": end_date}
        )
        first, last = request.range()
        return success({"summary": services.summaries.get_summary(first, last).to_dict()})

    return _execute(operation)


@_tool(
    request_model=ExportRequest,
    description="Export a bounded meal page as JSON or CSV, inline or to a local path.",
    annotations=_DESTRUCTIVE,
)
def export_meals(
    format: str = "json",
    filters: MealFilterRequest | None = None,
    output_path: Path | None = None,
    overwrite: bool = False,
) -> Envelope:
    def operation(services: ServiceContainer) -> Envelope:
        request = ExportRequest.model_validate(
            {
                "format": format,
                "filters": filters if filters is not None else MealFilterRequest(),
                "output_path": output_path,
                "overwrite": overwrite,
            }
        )
        result = services.exports.export_meals(
            request.format,
            request.filters.to_domain(),
            request.output_path,
            request.overwrite,
        )
        return success({"export": result.to_dict()})

    return _execute(operation)


mcp = FastMCP(
    "Calorie Tracker",
    instructions=(
        "Store and query caller-supplied calorie and protein estimates. "
        "The caller supplies every estimate; all dates use the configured profile timezone."
    ),
    json_response=True,
    log_level="ERROR",
    tools=_REGISTERED_TOOLS,
)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
