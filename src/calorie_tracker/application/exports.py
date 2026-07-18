import csv
import errno
import io
import json
import os
from dataclasses import dataclass
from pathlib import Path

from calorie_tracker.domain.errors import StorageError, ValidationError
from calorie_tracker.domain.models import Meal
from calorie_tracker.ports.repository import MealFilter, Repository
from calorie_tracker.private_files import secure_parent

CSV_COLUMNS = (
    "id",
    "local_date",
    "local_time",
    "timezone",
    "meal_type",
    "meal_label",
    "estimated_total_calories",
    "estimated_total_protein_g",
    "estimated_total_carbohydrate_g",
    "estimated_total_fat_g",
    "estimated_total_fiber_g",
    "estimated_total_sugar_g",
    "estimated_total_sodium_mg",
    "confidence",
    "raw_text",
    "notes",
    "revision",
    "deleted_at",
    "items",
)


@dataclass(frozen=True, slots=True)
class ExportResult:
    format: str
    row_count: int
    content: str | None
    output_path: Path | None

    def to_dict(self) -> dict[str, object]:
        return {
            "format": self.format,
            "row_count": self.row_count,
            "content": self.content,
            "output_path": str(self.output_path) if self.output_path is not None else None,
        }


class ExportService:
    def __init__(self, repository: Repository) -> None:
        self._repository = repository

    def export_meals(
        self,
        format: str,
        filters: MealFilter,
        output_path: Path | None,
        overwrite: bool,
    ) -> ExportResult:
        if not isinstance(format, str) or format.lower() not in {"json", "csv"}:
            raise ValidationError("Export format must be json or csv.")
        if not isinstance(filters, MealFilter):
            raise ValidationError("Export filters are invalid.")
        if output_path is not None and not isinstance(output_path, Path):
            raise ValidationError("Export output path is invalid.")
        if not isinstance(overwrite, bool):
            raise ValidationError("overwrite must be a boolean.")
        normalized_format = format.lower()
        page = self._repository.list_meals(filters)
        content = (
            self._json_content(page.items)
            if normalized_format == "json"
            else self._csv_content(page.items)
        )
        if output_path is None:
            return ExportResult(normalized_format, len(page.items), content, None)

        with secure_parent(output_path, operation="Export") as secured:
            self._repository.assert_export_destination_safe(
                secured.absolute_path,
                secured.descriptor,
                secured.leaf_name,
            )
            self._write_private(
                secured.descriptor,
                secured.leaf_name,
                content,
                overwrite=overwrite,
            )
            destination = secured.absolute_path
        return ExportResult(normalized_format, len(page.items), None, destination)

    @staticmethod
    def _json_content(meals: tuple[Meal, ...]) -> str:
        return json.dumps(
            [meal.to_dict() for meal in meals],
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @staticmethod
    def _csv_content(meals: tuple[Meal, ...]) -> str:
        output = io.StringIO(newline="")
        writer = csv.DictWriter(
            output,
            fieldnames=CSV_COLUMNS,
            extrasaction="ignore",
            lineterminator="\r\n",
        )
        writer.writeheader()
        for meal in meals:
            writer.writerow(
                {
                    "id": meal.id,
                    "local_date": meal.local_date.isoformat(),
                    "local_time": (
                        meal.local_time.isoformat() if meal.local_time is not None else ""
                    ),
                    "timezone": meal.timezone,
                    "meal_type": meal.meal_type.value,
                    "meal_label": meal.meal_label or "",
                    "estimated_total_calories": meal.estimated_total_calories,
                    "estimated_total_protein_g": str(meal.estimated_total_protein_g),
                    "estimated_total_carbohydrate_g": (
                        str(meal.estimated_total_carbohydrate_g)
                        if meal.estimated_total_carbohydrate_g is not None
                        else ""
                    ),
                    "estimated_total_fat_g": (
                        str(meal.estimated_total_fat_g)
                        if meal.estimated_total_fat_g is not None
                        else ""
                    ),
                    "estimated_total_fiber_g": (
                        str(meal.estimated_total_fiber_g)
                        if meal.estimated_total_fiber_g is not None
                        else ""
                    ),
                    "estimated_total_sugar_g": (
                        str(meal.estimated_total_sugar_g)
                        if meal.estimated_total_sugar_g is not None
                        else ""
                    ),
                    "estimated_total_sodium_mg": (
                        meal.estimated_total_sodium_mg
                        if meal.estimated_total_sodium_mg is not None
                        else ""
                    ),
                    "confidence": meal.confidence.value,
                    "raw_text": meal.raw_text,
                    "notes": meal.notes or "",
                    "revision": meal.revision,
                    "deleted_at": (
                        meal.deleted_at.isoformat() if meal.deleted_at is not None else ""
                    ),
                    "items": json.dumps(
                        [item.to_dict() for item in meal.items],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                }
            )
        return output.getvalue()

    def _write_private(
        self,
        parent_descriptor: int,
        leaf_name: str,
        content: str,
        *,
        overwrite: bool,
    ) -> None:
        flags = os.O_WRONLY | os.O_CREAT
        if not overwrite:
            flags |= os.O_EXCL
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor: int | None = None
        try:
            descriptor = os.open(
                leaf_name,
                flags,
                0o600,
                dir_fd=parent_descriptor,
            )
            if overwrite:
                self._repository.assert_export_descriptor_safe(descriptor)
                os.ftruncate(descriptor, 0)
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as file:
                descriptor = None
                file.write(content)
        except FileExistsError:
            raise ValidationError("Export file already exists.") from None
        except OSError as error:
            if error.errno == errno.ELOOP:
                raise ValidationError(
                    "Export output path must not contain symbolic links."
                ) from None
            raise StorageError() from error
        finally:
            if descriptor is not None:
                os.close(descriptor)
