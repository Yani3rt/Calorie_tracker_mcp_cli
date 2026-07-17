import json
import os
import sys
import tempfile
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult

FAULT_SERVER = Path(__file__).with_name("mcp_fault_server.py")


def test_one_stdio_session_is_framed_and_sanitizes_internal_failure(
    tmp_path: Path,
) -> None:
    wire_path = tmp_path / "stdout.jsonl"

    async def run_session() -> tuple[CallToolResult, CallToolResult, str]:
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[str(FAULT_SERVER), str(wire_path)],
            env={
                **os.environ,
                "CALORIE_TRACKER_DB": str(tmp_path / "protocol.db"),
                "CALORIE_TRACKER_TIMEZONE": "America/New_York",
            },
        )
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr:
            async with (
                stdio_client(parameters, errlog=stderr) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                tools = await session.list_tools()
                assert tools.tools
                successful = await session.call_tool("get_goals", {"date": "2026-07-17"})
                failed = await session.call_tool("get_goals", {"date": "2026-07-17"})
            stderr.seek(0)
            return successful, failed, stderr.read()

    successful, failed, stderr = anyio.run(run_session)

    assert successful.isError is False
    assert successful.structuredContent is not None
    assert successful.structuredContent["ok"] is True
    assert failed.isError is False
    assert failed.structuredContent is not None
    assert failed.structuredContent["error"] == {
        "code": "storage_error",
        "message": "Storage operation failed.",
        "details": {},
    }

    frames = wire_path.read_text(encoding="utf-8").splitlines()
    assert len(frames) >= 4
    for frame in frames:
        message = json.loads(frame)
        assert message["jsonrpc"] == "2.0"
    assert "fault-injection-secret" not in "\n".join(frames)
    assert "fault-injection-secret" in stderr
