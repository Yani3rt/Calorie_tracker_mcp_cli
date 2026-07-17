from pathlib import Path

from calorie_tracker.config import Settings


def test_db_override_wins_over_environment(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CALORIE_TRACKER_DB", str(tmp_path / "env.db"))
    settings = Settings.resolve(tmp_path / "flag.db")
    assert settings.db_path == (tmp_path / "flag.db").resolve()


def test_xdg_default_and_timezone(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("CALORIE_TRACKER_DB", raising=False)
    monkeypatch.delenv("CALORIE_TRACKER_TIMEZONE", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    settings = Settings.resolve()
    assert settings.db_path == tmp_path / "calorie-tracker" / "calories.db"
    assert settings.initial_timezone == "UTC"
