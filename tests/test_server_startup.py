"""Exercise server startup with the installed MCP SDK and no live ComfyUI."""

import asyncio
import runpy
from pathlib import Path
from unittest.mock import patch


def test_server_registers_tools(tmp_path, monkeypatch):
    """Catch SDK import and initialization failures before opening a socket."""
    monkeypatch.chdir(tmp_path)
    server = Path(__file__).resolve().parents[1] / "server.py"
    with patch("requests.get") as get:
        get.return_value.status_code = 200
        get.return_value.json.return_value = {
            "CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["test.ckpt"]]}}}
        }
        # Use a non-main module name so the real server initializes without listening.
        mcp = runpy.run_path(str(server))["mcp"]

    tools = asyncio.run(mcp.list_tools())
    assert "list_models" in {tool.name for tool in tools}
