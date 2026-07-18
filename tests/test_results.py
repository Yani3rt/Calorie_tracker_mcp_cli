from calorie_tracker.application.results import failure, success
from calorie_tracker.domain.errors import RevisionConflict


def test_success_envelope_is_stable() -> None:
    assert success({"id": "meal-1"}, ["warning"]) == {
        "ok": True,
        "data": {"id": "meal-1"},
        "warnings": ["warning"],
        "meta": {"schema_version": 2},
    }


def test_failure_envelope_is_stable() -> None:
    error = RevisionConflict(expected=2, current=3)
    assert failure(error) == {
        "ok": False,
        "error": {
            "code": "revision_conflict",
            "message": "Meal has changed since revision 2.",
            "details": {"expected_revision": 2, "current_revision": 3},
        },
        "meta": {"schema_version": 2},
    }
