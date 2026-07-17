from collections.abc import Mapping


class CalorieTrackerError(Exception):
    def __init__(
        self, code: str, message: str, details: Mapping[str, object] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


class ValidationError(CalorieTrackerError):
    def __init__(self, message: str, details: Mapping[str, object] | None = None) -> None:
        super().__init__("validation_error", message, details)


class NotFoundError(CalorieTrackerError):
    def __init__(self, resource: str, resource_id: str) -> None:
        super().__init__("not_found", f"{resource} not found.", {"id": resource_id})


class RevisionConflict(CalorieTrackerError):
    def __init__(self, expected: int, current: int) -> None:
        super().__init__(
            "revision_conflict",
            f"Meal has changed since revision {expected}.",
            {"expected_revision": expected, "current_revision": current},
        )


class IdempotencyConflict(CalorieTrackerError):
    def __init__(self, key: str) -> None:
        super().__init__(
            "idempotency_conflict",
            "Idempotency key was already used with different meal data.",
            {"idempotency_key": key},
        )


class ConfigurationError(CalorieTrackerError):
    def __init__(self, message: str) -> None:
        super().__init__("configuration_error", message)


class StorageError(CalorieTrackerError):
    def __init__(self, message: str = "Storage operation failed.") -> None:
        super().__init__("storage_error", message)
