from dataclasses import dataclass
from decimal import Decimal

from calorie_tracker.domain.models import Meal, decimal_to_json_number

MATERIAL_CALORIE_DIFFERENCE = 50
MATERIAL_PROTEIN_DIFFERENCE_G = Decimal("5.0")
_MATERIAL_DIFFERENCE_WARNING = "Meal total differs materially from item subtotals."


@dataclass(frozen=True, slots=True)
class ItemAudit:
    item_calories: int
    item_protein_g: Decimal
    unallocated_calories: int
    unallocated_protein_g: Decimal
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "item_calories": self.item_calories,
            "item_protein_g": decimal_to_json_number(self.item_protein_g),
            "unallocated_calories": self.unallocated_calories,
            "unallocated_protein_g": decimal_to_json_number(self.unallocated_protein_g),
            "warnings": list(self.warnings),
        }


def item_audit(meal: Meal) -> ItemAudit:
    item_calories = sum(item.estimated_calories for item in meal.items)
    item_protein_g = sum((item.estimated_protein_g for item in meal.items), Decimal("0.0"))
    unallocated_calories = meal.estimated_total_calories - item_calories
    unallocated_protein_g = meal.estimated_total_protein_g - item_protein_g
    is_material = (
        abs(unallocated_calories) >= MATERIAL_CALORIE_DIFFERENCE
        or abs(unallocated_protein_g) >= MATERIAL_PROTEIN_DIFFERENCE_G
    )
    warnings = (_MATERIAL_DIFFERENCE_WARNING,) if is_material else ()
    return ItemAudit(
        item_calories=item_calories,
        item_protein_g=item_protein_g,
        unallocated_calories=unallocated_calories,
        unallocated_protein_g=unallocated_protein_g,
        warnings=warnings,
    )
