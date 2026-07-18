import os
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult, ListToolsResult

MCP = Path(__file__).parents[2] / ".venv" / "bin" / "calorie-tracker-mcp"
EXPECTED_TOOLS = {
    "log_meal",
    "get_meal",
    "list_meals",
    "update_meal",
    "delete_meal",
    "restore_meal",
    "get_meal_history",
    "set_goals",
    "get_goals",
    "get_summary",
    "export_meals",
}


def with_client[T](db: Path, operation: Callable[[ClientSession], Awaitable[T]]) -> tuple[T, str]:
    async def run() -> tuple[T, str]:
        parameters = StdioServerParameters(
            command=str(MCP),
            env={
                **os.environ,
                "CALORIE_TRACKER_DB": str(db),
                "CALORIE_TRACKER_TIMEZONE": "America/New_York",
            },
        )
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr:
            async with (
                stdio_client(parameters, errlog=stderr) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                result = await operation(session)
            stderr.seek(0)
            return result, stderr.read()

    return anyio.run(run)


def list_tools(db: Path) -> tuple[ListToolsResult, str]:
    return with_client(db, lambda session: session.list_tools())


def call_tool(db: Path, name: str, arguments: dict[str, object]) -> CallToolResult:
    async def call(session: ClientSession) -> CallToolResult:
        return await session.call_tool(name, arguments)

    result, _ = with_client(db, call)
    return result


def test_server_advertises_exactly_the_approved_tools(tmp_path: Path) -> None:
    result, _ = list_tools(tmp_path / "tools.db")
    assert {tool.name for tool in result.tools} == EXPECTED_TOOLS


def test_mutation_schemas_require_concurrency_fields(tmp_path: Path) -> None:
    result, _ = list_tools(tmp_path / "schemas.db")
    tools = {tool.name: tool for tool in result.tools}

    assert "idempotency_key" in tools["log_meal"].inputSchema["required"]
    nutrient_fields = {
        "estimated_total_carbohydrate_g",
        "estimated_total_fat_g",
        "estimated_total_fiber_g",
        "estimated_total_sugar_g",
        "estimated_total_sodium_mg",
    }
    assert nutrient_fields <= tools["log_meal"].inputSchema["properties"].keys()
    assert nutrient_fields.isdisjoint(tools["log_meal"].inputSchema["required"])
    for name in ("update_meal", "delete_meal"):
        assert "expected_revision" in tools[name].inputSchema["required"]
        assert tools[name].inputSchema["properties"]["expected_revision"]["minimum"] == 1


def test_annotations_describe_read_only_destructive_and_idempotent_tools(
    tmp_path: Path,
) -> None:
    result, _ = list_tools(tmp_path / "annotations.db")
    tools = {tool.name: tool for tool in result.tools}

    for name in (
        "get_meal",
        "list_meals",
        "get_meal_history",
        "get_goals",
        "get_summary",
    ):
        assert tools[name].annotations is not None
        assert tools[name].annotations.readOnlyHint is True
    assert tools["delete_meal"].annotations is not None
    assert tools["delete_meal"].annotations.destructiveHint is True
    assert tools["log_meal"].annotations is not None
    assert tools["log_meal"].annotations.idempotentHint is True


def test_tool_success_is_returned_as_structured_content(tmp_path: Path) -> None:
    result = call_tool(
        tmp_path / "call.db",
        "log_meal",
        {
            "idempotency_key": "mcp-call-1",
            "local_date": "2026-07-17",
            "meal_type": "lunch",
            "estimated_total_calories": 500,
            "estimated_total_protein_g": 35,
            "confidence": "medium",
            "raw_text": "MCP lunch",
        },
    )
    assert result.isError is False
    assert result.structuredContent is not None
    assert result.structuredContent["ok"] is True
    assert result.structuredContent["data"]["meal"]["raw_text"] == "MCP lunch"


def test_tool_request_contract_rejects_unknown_fields(tmp_path: Path) -> None:
    result = call_tool(
        tmp_path / "strict.db",
        "log_meal",
        {
            "idempotency_key": "strict-call-1",
            "meal_type": "lunch",
            "estimated_total_calories": 500,
            "estimated_total_protein_g": 35,
            "confidence": "medium",
            "raw_text": "Strict MCP lunch",
            "unknown_field": "must not be ignored",
        },
    )
    assert result.isError is False
    assert result.structuredContent is not None
    assert result.structuredContent["error"]["code"] == "validation_error"


@pytest.mark.parametrize("item", [{"name": "Rice"}, {"name": "Rice", "quantity": "   "}])
def test_mcp_rejects_missing_or_blank_item_quantity_as_validation(
    tmp_path: Path, item: dict[str, str]
) -> None:
    result = call_tool(
        tmp_path / "quantity.db",
        "log_meal",
        {
            "idempotency_key": "quantity-contract",
            "local_date": "2026-07-17",
            "meal_type": "lunch",
            "items": [
                {
                    **item,
                    "estimated_calories": 100,
                    "estimated_protein_g": 2,
                    "confidence": "medium",
                }
            ],
            "estimated_total_calories": 100,
            "estimated_total_protein_g": 2,
            "confidence": "medium",
            "raw_text": "Rice",
        },
    )
    assert result.structuredContent is not None
    assert result.structuredContent["error"]["code"] == "validation_error"


@pytest.mark.parametrize(
    ("case", "tool_name", "arguments"),
    [
        (
            "missing-required",
            "log_meal",
            {
                "meal_type": "lunch",
                "estimated_total_calories": 500,
                "estimated_total_protein_g": 35,
                "confidence": "medium",
                "raw_text": "Missing key",
            },
        ),
        (
            "wrong-type",
            "log_meal",
            {
                "idempotency_key": "wrong-type",
                "meal_type": "lunch",
                "estimated_total_calories": "500",
                "estimated_total_protein_g": 35,
                "confidence": "medium",
                "raw_text": "String calories",
            },
        ),
        (
            "out-of-bounds",
            "delete_meal",
            {"meal_id": "not-used", "expected_revision": 0},
        ),
        (
            "nested-extra",
            "log_meal",
            {
                "idempotency_key": "nested-extra",
                "meal_type": "lunch",
                "estimated_total_calories": 500,
                "estimated_total_protein_g": 35,
                "confidence": "medium",
                "raw_text": "Nested extra",
                "items": [
                    {
                        "name": "Soup",
                        "estimated_calories": 200,
                        "estimated_protein_g": 8,
                        "confidence": "medium",
                        "unknown_item_field": True,
                    }
                ],
            },
        ),
    ],
)
def test_ordinary_invalid_inputs_use_structured_validation_envelope(
    tmp_path: Path,
    case: str,
    tool_name: str,
    arguments: dict[str, object],
) -> None:
    result = call_tool(tmp_path / f"{case}.db", tool_name, arguments)

    assert result.isError is False
    assert result.structuredContent is not None
    assert result.structuredContent["ok"] is False
    assert result.structuredContent["error"]["code"] == "validation_error"
