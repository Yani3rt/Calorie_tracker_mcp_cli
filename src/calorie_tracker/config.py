import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Settings:
    db_path: Path
    initial_timezone: str

    @classmethod
    def resolve(cls, db_override: Path | None = None) -> "Settings":
        if db_override is not None:
            db_path = db_override
        elif raw_db := os.getenv("CALORIE_TRACKER_DB"):
            db_path = Path(raw_db)
        else:
            default_xdg = Path.home() / ".local" / "share"
            xdg = Path(os.getenv("XDG_DATA_HOME", default_xdg))
            db_path = xdg / "calorie-tracker" / "calories.db"
        return cls(
            db_path=db_path.expanduser().resolve(),
            initial_timezone=os.getenv("CALORIE_TRACKER_TIMEZONE", "UTC"),
        )
