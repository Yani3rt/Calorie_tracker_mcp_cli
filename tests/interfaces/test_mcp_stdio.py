import json
import subprocess
from pathlib import Path

import pytest
from test_mcp_tools import call_tool, list_tools

MCP = Path(__file__).parents[2] / ".venv" / "bin" / "calorie-tracker-mcp"


def test_real_initialize_list_call_and_close_keep_diagnostics_off_stdout(
    tmp_path: Path,
) -> None:
    tools, stderr = list_tools(tmp_path / "protocol.db")
    assert tools.tools
    result = call_tool(
        tmp_path / "protocol.db",
        "get_goals",
        {"date": "2026-07-17"},
    )
    assert result.structuredContent is not None
    assert result.structuredContent["ok"] is True
    assert "Traceback" not in stderr

    wire = subprocess.run(
        [str(MCP)],
        input='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"wire-test","version":"1"}}}\n',
        text=True,
        capture_output=True,
        env={"CALORIE_TRACKER_DB": str(tmp_path / "wire.db")},
        check=False,
    )
    for frame in wire.stdout.splitlines():
        message = json.loads(frame)
        assert message["jsonrpc"] == "2.0"
    assert "Traceback" not in wire.stdout


def test_unexpected_storage_error_is_sanitized_and_logged_to_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    from calorie_tracker.interfaces import mcp_server

    def explode() -> object:
        raise RuntimeError("secret database detail")

    monkeypatch.setattr(mcp_server, "_create_services", explode)
    result = mcp_server.get_goals(date="2026-07-17")
    captured = capsys.readouterr()

    assert result["error"] == {
        "code": "storage_error",
        "message": "Storage operation failed.",
        "details": {},
    }
    assert "secret database detail" not in str(result)
    assert "secret database detail" in caplog.text
    assert captured.out == ""
