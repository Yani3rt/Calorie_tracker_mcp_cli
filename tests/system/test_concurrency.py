import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path

CLI = Path(__file__).parents[2] / ".venv" / "bin" / "calorie-tracker"


def _meal_payload(key: str, *, label: str = "Concurrent lunch") -> dict[str, object]:
    return {
        "idempotency_key": key,
        "local_date": "2026-07-17",
        "local_time": "12:30:00",
        "meal_type": "lunch",
        "meal_label": label,
        "estimated_total_calories": 640,
        "estimated_total_protein_g": 42,
        "confidence": "high",
        "raw_text": label,
    }


def _start_add(
    db: Path, payload: dict[str, object], *, warnings: str | None = None
) -> subprocess.Popen[str]:
    environment = os.environ.copy()
    if warnings is not None:
        environment["PYTHONWARNINGS"] = warnings
    return subprocess.Popen(
        [
            str(CLI),
            "--db",
            str(db),
            "meal",
            "add",
            "--input-json",
            json.dumps(payload),
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
    )


def _finish(process: subprocess.Popen[str], *, timeout: float = 15) -> tuple[int, dict, str]:
    stdout, stderr = process.communicate(timeout=timeout)
    return process.returncode, json.loads(stdout), stderr


def test_two_processes_replay_one_idempotent_creation(tmp_path: Path) -> None:
    db = tmp_path / "same-key.db"
    payload = _meal_payload("two-process-same-key")

    first = _start_add(db, payload)
    second = _start_add(db, payload)
    results = [_finish(first), _finish(second)]

    assert [result[0] for result in results] == [0, 0]
    assert [result[2] for result in results] == ["", ""]
    ids = [result[1]["data"]["meal"]["id"] for result in results]
    assert ids[0] == ids[1]
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM meals").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM meal_revisions").fetchone()[0] == 1
        assert connection.execute("SELECT action FROM meal_revisions").fetchone()[0] == "created"


def test_two_processes_with_distinct_keys_create_two_meals(tmp_path: Path) -> None:
    db = tmp_path / "distinct-keys.db"

    first = _start_add(db, _meal_payload("two-process-key-a", label="Lunch A"))
    second = _start_add(db, _meal_payload("two-process-key-b", label="Lunch B"))
    results = [_finish(first), _finish(second)]

    assert [result[0] for result in results] == [0, 0]
    assert len({result[1]["data"]["meal"]["id"] for result in results}) == 2
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM meals").fetchone()[0] == 2
        assert connection.execute("SELECT COUNT(*) FROM meal_revisions").fetchone()[0] == 2


def test_writer_times_out_as_sanitized_storage_error(tmp_path: Path) -> None:
    db = tmp_path / "locked.db"
    initialized = subprocess.run(
        [str(CLI), "--db", str(db), "doctor"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert initialized.returncode == 0, initialized.stdout + initialized.stderr

    lock = sqlite3.connect(db, isolation_level=None)
    lock.execute("BEGIN IMMEDIATE")
    started = time.monotonic()
    process = _start_add(db, _meal_payload("blocked-writer"), warnings="default")
    try:
        returncode, envelope, stderr = _finish(process, timeout=7)
    finally:
        lock.execute("ROLLBACK")
        lock.close()

    assert time.monotonic() - started >= 5
    assert returncode == 6
    assert envelope["error"] == {
        "code": "storage_error",
        "message": "Storage operation failed.",
        "details": {},
    }
    assert stderr == ""
    assert "Traceback" not in json.dumps(envelope)
