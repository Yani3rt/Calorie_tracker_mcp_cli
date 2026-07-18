import sqlite3
from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import datetime
from typing import Any

import pytest

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.config import Settings


@pytest.fixture(autouse=True)
def close_opened_repositories(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Finalize every test-opened repository, including assertion-failure paths."""
    opened: list[SQLiteRepository] = []
    opened_connections: list[sqlite3.Connection] = []
    original_open = SQLiteRepository.open.__func__
    original_connect = sqlite3.connect

    def tracked_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = original_connect(*args, **kwargs)
        opened_connections.append(connection)
        return connection

    def tracked_open(
        cls: type[SQLiteRepository],
        settings: Settings,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> SQLiteRepository:
        repository = original_open(cls, settings, clock=clock)
        opened.append(repository)
        return repository

    monkeypatch.setattr(sqlite3, "connect", tracked_connect)
    monkeypatch.setattr(SQLiteRepository, "open", classmethod(tracked_open))
    yield
    for repository in reversed(opened):
        with suppress(Exception):
            repository.close()
    for connection in reversed(opened_connections):
        with suppress(Exception):
            connection.close()
