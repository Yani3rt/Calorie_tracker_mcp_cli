import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError as PydanticValidationError

from calorie_tracker.adapters.sqlite_repository import SQLiteRepository
from calorie_tracker.application.admin import AdminService
from calorie_tracker.application.exports import ExportService
from calorie_tracker.application.goals import GoalService
from calorie_tracker.application.meals import MealService
from calorie_tracker.application.results import failure, success
from calorie_tracker.application.summaries import SummaryService
from calorie_tracker.config import Settings
from calorie_tracker.domain.errors import (
    CalorieTrackerError,
    ConfigurationError,
    StorageError,
    ValidationError,
)
from calorie_tracker.interfaces.contracts import (
    ExportRequest,
    GoalsRequest,
    LogMealRequest,
    MealFilterRequest,
    MealPatchRequest,
    SummaryRequest,
)
from calorie_tracker.interfaces.output import exit_code, render_json, render_table
from calorie_tracker.ports.repository import Profile, RevisionRecord


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise ValidationError(message.capitalize() + ".")

    def print_help(self, file: object = None) -> NoReturn:
        del file
        raise _HelpRequested(self.format_usage().strip(), self.format_help())


class _HelpRequested(Exception):
    def __init__(self, usage: str, text: str) -> None:
        super().__init__(usage)
        self.usage = usage
        self.text = text


@dataclass(frozen=True, slots=True)
class ServiceContainer:
    repository: SQLiteRepository
    meals: MealService
    goals: GoalService
    summaries: SummaryService
    exports: ExportService
    admin: AdminService


def create_service_container(settings: Settings) -> ServiceContainer:
    repository = SQLiteRepository.open(settings)
    return ServiceContainer(
        repository=repository,
        meals=MealService(repository),
        goals=GoalService(repository),
        summaries=SummaryService(repository),
        exports=ExportService(repository),
        admin=AdminService(repository),
    )


def _input_options(parser: argparse.ArgumentParser, *, required: bool = True) -> None:
    group = parser.add_mutually_exclusive_group(required=required)
    group.add_argument("--input", metavar="PATH", help="Read JSON from PATH, or - for stdin.")
    group.add_argument("--input-json", metavar="JSON", help="Read JSON from this argument.")


def _meal_id(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("meal_id", nargs="?")
    parser.add_argument("--id", dest="meal_id_option")


def _filter_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--from", dest="start_date")
    parser.add_argument("--to", dest="end_date")
    parser.add_argument("--meal-type")
    parser.add_argument("--confidence")
    parser.add_argument("--search")
    parser.add_argument("--include-deleted", action="store_true")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--cursor")


def build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(prog="calorie-tracker")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--output", choices=("json", "table"), default="json")
    parser.add_argument("--pretty", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_ArgumentParser)

    commands.add_parser("doctor")

    meal = commands.add_parser("meal")
    meal_commands = meal.add_subparsers(
        dest="meal_command", required=True, parser_class=_ArgumentParser
    )
    _input_options(meal_commands.add_parser("add"))
    meal_get = meal_commands.add_parser("get")
    _meal_id(meal_get)
    meal_get.add_argument("--include-deleted", action="store_true")
    _filter_options(meal_commands.add_parser("list"))
    meal_update = meal_commands.add_parser("update")
    _meal_id(meal_update)
    meal_update.add_argument("--expected-revision", type=int, required=True)
    _input_options(meal_update)
    for name in ("delete", "restore"):
        mutation = meal_commands.add_parser(name)
        _meal_id(mutation)
        mutation.add_argument("--expected-revision", type=int, required=True)
    meal_history = meal_commands.add_parser("history")
    _meal_id(meal_history)
    meal_history.add_argument("--include-snapshots", action="store_true")

    goals = commands.add_parser("goals")
    goal_commands = goals.add_subparsers(
        dest="goals_command", required=True, parser_class=_ArgumentParser
    )
    goal_set = goal_commands.add_parser("set")
    _input_options(goal_set, required=False)
    goal_set.add_argument("--effective-from-date")
    goal_set.add_argument("--daily-calorie-target", type=int)
    goal_set.add_argument("--daily-protein-g-target")
    goal_get = goal_commands.add_parser("get")
    goal_get.add_argument("--date", required=True)
    goal_commands.add_parser("history")

    summary = commands.add_parser("summary")
    summary.add_argument("--date")
    summary.add_argument("--from", dest="start_date")
    summary.add_argument("--to", dest="end_date")

    export = commands.add_parser("export")
    export.add_argument("--format", default="json")
    export.add_argument("--output-path", type=Path)
    export.add_argument("--overwrite", action="store_true")
    _filter_options(export)

    profile = commands.add_parser("profile")
    profile_commands = profile.add_subparsers(
        dest="profile_command", required=True, parser_class=_ArgumentParser
    )
    profile_commands.add_parser("show")
    timezone = profile_commands.add_parser("set-timezone")
    timezone.add_argument("timezone", nargs="?")
    timezone.add_argument("--timezone", dest="timezone_option")

    database = commands.add_parser("db")
    database_commands = database.add_subparsers(
        dest="db_command", required=True, parser_class=_ArgumentParser
    )
    database_commands.add_parser("info")
    database_commands.add_parser("migrate")
    backup = database_commands.add_parser("backup")
    backup.add_argument("output_path", nargs="?", type=Path)
    backup.add_argument("--output-path", dest="output_path_option", type=Path)
    backup.add_argument("--overwrite", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    pretty = "--pretty" in arguments
    domain_error: CalorieTrackerError
    try:
        namespace = build_parser().parse_args(_normalize_global_options(arguments))
        _preflight(namespace)
        _validate_table_selection(namespace)
        envelope, table_kind = _execute(namespace)
        if namespace.output == "table":
            output = render_table(table_kind, envelope["data"])
        else:
            output = render_json(envelope, pretty=namespace.pretty)
        sys.stdout.write(output)
        return 0
    except _HelpRequested as help_request:
        envelope = success({"help": {"usage": help_request.usage, "text": help_request.text}})
        sys.stdout.write(render_json(envelope, pretty=pretty))
        return 0
    except PydanticValidationError as error:
        domain_error = ValidationError(
            "Request validation failed.",
            {"errors": error.errors(include_url=False, include_context=False)},
        )
    except CalorieTrackerError as error:
        domain_error = error
    except Exception:
        domain_error = StorageError()
    sys.stdout.write(render_json(failure(domain_error), pretty=pretty))
    return exit_code(domain_error)


def _normalize_global_options(arguments: list[str]) -> list[str]:
    """Allow documented root options before or after nested subcommands."""
    globals_: list[str] = []
    remainder: list[str] = []
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument == "--pretty":
            globals_.append(argument)
        elif argument in {"--db", "--output"}:
            globals_.append(argument)
            if index + 1 >= len(arguments):
                raise ValidationError(f"{argument} requires a value.")
            index += 1
            globals_.append(arguments[index])
        elif argument.startswith("--db=") or argument.startswith("--output="):
            globals_.append(argument)
        else:
            remainder.append(argument)
        index += 1
    return [*globals_, *remainder]


def _validate_table_selection(namespace: argparse.Namespace) -> None:
    if namespace.output != "table":
        return
    allowed = (
        namespace.command == "doctor"
        or (namespace.command == "meal" and namespace.meal_command == "list")
        or namespace.command == "goals"
        or namespace.command == "summary"
        or (namespace.command == "profile" and namespace.profile_command == "show")
        or (namespace.command == "db" and namespace.db_command == "info")
    )
    if not allowed:
        raise ValidationError("Table output is not supported for this command.")


def _preflight(namespace: argparse.Namespace) -> None:
    if (
        namespace.command == "meal"
        and namespace.meal_command != "add"
        and namespace.meal_command != "list"
    ):
        _required_meal_id(namespace)
        expected_revision = getattr(namespace, "expected_revision", None)
        if expected_revision is not None and expected_revision < 1:
            raise ValidationError("Expected revision must be a positive integer.")
    if namespace.command == "profile" and namespace.profile_command == "set-timezone":
        _required_timezone(namespace)
    if namespace.command == "db" and namespace.db_command == "backup":
        _required_backup_path(namespace)


def _execute(namespace: argparse.Namespace) -> tuple[dict[str, Any], str]:
    settings = Settings.resolve(namespace.db)
    try:
        ZoneInfo(settings.initial_timezone)
    except (TypeError, ZoneInfoNotFoundError):
        raise ConfigurationError("Configured timezone is invalid.") from None

    services = create_service_container(settings)
    try:
        return _dispatch(namespace, services)
    finally:
        services.repository.close()


def _dispatch(
    namespace: argparse.Namespace, services: ServiceContainer
) -> tuple[dict[str, Any], str]:
    if namespace.command == "doctor":
        return success({"doctor": services.admin.doctor().to_dict()}), "doctor"
    if namespace.command == "meal":
        return _dispatch_meal(namespace, services.meals)
    if namespace.command == "goals":
        return _dispatch_goals(namespace, services.goals)
    if namespace.command == "summary":
        summary_request = SummaryRequest.model_validate(
            {
                "date": namespace.date,
                "start_date": namespace.start_date,
                "end_date": namespace.end_date,
            }
        )
        start_date, end_date = summary_request.range()
        summary_result = services.summaries.get_summary(start_date, end_date)
        return success({"summary": summary_result.to_dict()}), "summary"
    if namespace.command == "export":
        export_request = ExportRequest.model_validate(
            {
                "format": namespace.format,
                "filters": _filter_values(namespace),
                "output_path": namespace.output_path,
                "overwrite": namespace.overwrite,
            }
        )
        export_result = services.exports.export_meals(
            export_request.format,
            export_request.filters.to_domain(),
            export_request.output_path,
            export_request.overwrite,
        )
        return success({"export": export_result.to_dict()}), "export"
    if namespace.command == "profile":
        if namespace.profile_command == "show":
            profile = services.admin.profile()
        else:
            profile = services.admin.set_timezone(_required_timezone(namespace))
        return success({"profile": _profile_dict(profile)}), "profile"
    if namespace.command == "db":
        if namespace.db_command in {"info", "migrate"}:
            report = services.admin.doctor().to_dict()
            key = "database" if namespace.db_command == "info" else "migration"
            return success({key: report}), "db-info"
        output_path = _required_backup_path(namespace)
        backup_result = services.admin.backup(output_path, overwrite=namespace.overwrite)
        return success({"backup": backup_result.to_dict()}), "backup"
    raise ValidationError("A command is required.")


def _dispatch_meal(
    namespace: argparse.Namespace, service: MealService
) -> tuple[dict[str, Any], str]:
    command = namespace.meal_command
    if command == "add":
        log_request = LogMealRequest.model_validate(_read_json_input(namespace))
        result = service.log_meal(log_request.idempotency_key, log_request.to_domain())
        return (
            success(
                {
                    "meal": result.meal.to_dict(),
                    "audit": result.audit.to_dict(),
                    "daily_totals": result.daily_totals.to_dict(),
                    "replayed": result.replayed,
                },
                result.warnings,
            ),
            "meal-add",
        )
    if command == "list":
        filters = MealFilterRequest.model_validate(_filter_values(namespace)).to_domain()
        page = service.list_meals(filters)
        return (
            success(
                {
                    "meals": [meal.to_dict() for meal in page.items],
                    "page": {
                        "total": page.total,
                        "limit": page.limit,
                        "next_cursor": page.next_cursor,
                        "offset": page.offset,
                    },
                }
            ),
            "meal-list",
        )

    meal_id = _required_meal_id(namespace)
    if command == "get":
        meal = service.get_meal(meal_id, include_deleted=namespace.include_deleted)
        return success({"meal": meal.to_dict()}), "meal-get"
    if command == "update":
        patch_request = MealPatchRequest.model_validate(_read_json_input(namespace))
        mutation_result = service.update_meal(
            meal_id, namespace.expected_revision, patch_request.to_domain()
        )
        return (
            success(
                {
                    "meal": mutation_result.meal.to_dict(),
                    "audit": mutation_result.audit.to_dict(),
                },
                mutation_result.warnings,
            ),
            "meal-update",
        )
    if command == "delete":
        meal = service.delete_meal(meal_id, namespace.expected_revision)
        return success({"meal": meal.to_dict()}), "meal-delete"
    if command == "restore":
        meal = service.restore_meal(meal_id, namespace.expected_revision)
        return success({"meal": meal.to_dict()}), "meal-restore"
    history = service.get_history(meal_id, include_snapshots=namespace.include_snapshots)
    return success({"history": [_revision_dict(record) for record in history]}), "meal-history"


def _dispatch_goals(
    namespace: argparse.Namespace, service: GoalService
) -> tuple[dict[str, Any], str]:
    if namespace.goals_command == "set":
        if namespace.input is not None or namespace.input_json is not None:
            values = _read_json_input(namespace)
        else:
            values = {
                "effective_from_date": namespace.effective_from_date,
                "daily_calorie_target": namespace.daily_calorie_target,
                "daily_protein_g_target": namespace.daily_protein_g_target,
            }
        goals_request = GoalsRequest.model_validate(values)
        goal = service.set_goals(
            goals_request.effective_from_date,
            goals_request.daily_calorie_target,
            goals_request.daily_protein_g_target,
        )
        return success({"goal": goal.to_dict()}), "goal"
    if namespace.goals_command == "get":
        goal_date_request = SummaryRequest.model_validate({"date": namespace.date})
        on_date, _ = goal_date_request.range()
        selected_goal = service.get_goals(on_date)
        return (
            success({"goal": selected_goal.to_dict() if selected_goal is not None else None}),
            "goal",
        )
    return success({"goals": [goal.to_dict() for goal in service.history()]}), "goals"


def _read_json_input(namespace: argparse.Namespace) -> Mapping[str, Any]:
    try:
        if namespace.input_json is not None:
            raw = namespace.input_json
        elif namespace.input == "-":
            raw = sys.stdin.read()
        else:
            raw = Path(namespace.input).read_text(encoding="utf-8")
        value = json.loads(raw)
    except (OSError, UnicodeError) as error:
        raise ValidationError("Unable to read JSON input.") from error
    except json.JSONDecodeError as error:
        raise ValidationError(
            "Input must be valid JSON.", {"line": error.lineno, "column": error.colno}
        ) from None
    if not isinstance(value, dict):
        raise ValidationError("Input JSON must be an object.")
    return value


def _filter_values(namespace: argparse.Namespace) -> dict[str, object]:
    return {
        "start_date": namespace.start_date,
        "end_date": namespace.end_date,
        "meal_type": namespace.meal_type,
        "confidence": namespace.confidence,
        "search": namespace.search,
        "include_deleted": namespace.include_deleted,
        "limit": namespace.limit,
        "cursor": namespace.cursor,
    }


def _required_meal_id(namespace: argparse.Namespace) -> str:
    if namespace.meal_id is not None and namespace.meal_id_option is not None:
        raise ValidationError("Provide the meal id either positionally or with --id, not both.")
    meal_id = (
        namespace.meal_id_option if namespace.meal_id_option is not None else namespace.meal_id
    )
    if meal_id is None or not str(meal_id).strip():
        raise ValidationError("Meal id is required.")
    return str(meal_id).strip()


def _required_timezone(namespace: argparse.Namespace) -> str:
    if namespace.timezone is not None and namespace.timezone_option is not None:
        raise ValidationError(
            "Provide the timezone either positionally or with --timezone, not both."
        )
    timezone = (
        namespace.timezone_option if namespace.timezone_option is not None else namespace.timezone
    )
    if timezone is None or not str(timezone).strip():
        raise ValidationError("Timezone is required.")
    return str(timezone).strip()


def _required_backup_path(namespace: argparse.Namespace) -> Path:
    if namespace.output_path is not None and namespace.output_path_option is not None:
        raise ValidationError(
            "Provide the backup path either positionally or with --output-path, not both."
        )
    output_path = (
        namespace.output_path_option
        if namespace.output_path_option is not None
        else namespace.output_path
    )
    if output_path is None:
        raise ValidationError("Backup output path is required.")
    return Path(output_path)


def _profile_dict(profile: Profile) -> dict[str, object]:
    return {"timezone": profile.timezone}


def _revision_dict(record: RevisionRecord) -> dict[str, object]:
    return {
        "meal_id": record.meal_id,
        "revision": record.revision,
        "action": record.action.value,
        "changed_at": record.changed_at.isoformat(),
        "snapshot": record.snapshot,
    }


if __name__ == "__main__":
    raise SystemExit(main())
