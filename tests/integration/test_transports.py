"""Exercise real server subprocesses with the official MCP client."""
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

SERVER = Path(__file__).resolve().parents[2] / "server.py"
TIMEOUT = 15


@pytest.fixture
def server_env(tmp_path, backend):
    """Keep server config and generated files separate from the user's."""
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ}
    env.update(
        HOME=str(tmp_path), USERPROFILE=str(tmp_path), APPDATA=str(tmp_path),
        COMFYUI_URL=backend.url, PYTHONIOENCODING="utf-8", NO_PROXY="127.0.0.1",
    )
    return env


async def check_session(reader, writer, backend):
    errors = []

    async def record_errors(message):
        if isinstance(message, Exception):
            errors.append(message)

    async with ClientSession(reader, writer, message_handler=record_errors) as session:
        init = await session.initialize()
        assert init.serverInfo.name == "ComfyUI_MCP_Server"
        assert init.capabilities.tools is not None
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        assert {"list_models", "get_queue_status", "get_job"} <= tools.keys()
        schema = tools["get_job"].inputSchema
        assert "prompt_id" in schema["required"]
        assert schema["properties"]["prompt_id"]["type"] == "string"

        result = await session.call_tool("list_models", {})
        assert not result.isError
        models = json.loads(result.content[0].text)
        assert models["models"] == backend.models
        assert models["count"] == len(backend.models)

        assert (await session.call_tool("get_job", {})).isError
        assert (await session.call_tool("no_such_tool", {})).isError

        # A bad call must not break the session or prevent a fresh backend read.
        backend.pending = [[1, "pending", {}, {}, []]]
        result = await session.call_tool("get_queue_status", {})
        assert not result.isError
        queue = json.loads(result.content[0].text)
        assert queue["pending_count"] == 1
        assert queue["queue_pending"] == backend.pending
    assert not errors


def test_stdio_session(server_env, tmp_path, backend):
    async def run():
        params = StdioServerParameters(
            command=sys.executable, args=[str(SERVER), "--stdio"], cwd=tmp_path, env=server_env
        )
        async with stdio_client(params) as (reader, writer):
            await check_session(reader, writer, backend)

    asyncio.run(asyncio.wait_for(run(), TIMEOUT))


@pytest.mark.xfail(
    strict=True, raises=AssertionError,
    reason="Startup banners leak into the stdio protocol when Python is unbuffered",
)
def test_stdio_silent_without_requests(server_env, tmp_path):
    """With immediate EOF, there are no requests and no protocol output."""
    result = subprocess.run(
        [sys.executable, "-u", str(SERVER), "--stdio"], input=b"", capture_output=True,
        cwd=tmp_path, env=server_env, timeout=TIMEOUT, check=True,
    )
    if result.stdout and b"ComfyUI-MCP-Server" not in result.stdout:
        pytest.fail(f"Unexpected stdio output: {result.stdout!r}")
    assert result.stdout == b""


@pytest.fixture
def http_url(server_env, tmp_path):
    # Use the real FastMCP app with an OS-assigned port instead of claiming 9000.
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]); from server import mcp; "
        "mcp.settings.port = 0; mcp.run(transport='streamable-http')"
    )
    log = tmp_path / "http.log"
    with log.open("wb") as output:
        process = subprocess.Popen(
            [sys.executable, "-c", script, str(SERVER.parent)],
            cwd=tmp_path, env=server_env, stdout=output, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + TIMEOUT
            while process.poll() is None and time.monotonic() < deadline:
                match = re.search(rb"Uvicorn running on http://127\.0\.0\.1:(\d+) ", log.read_bytes())
                if match:
                    yield f"http://127.0.0.1:{int(match[1])}/mcp"
                    return
                time.sleep(0.05)
            pytest.fail(log.read_text(errors="replace"))
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                    pytest.fail("HTTP server failed to stop within five seconds")


def test_http_session(http_url, backend):
    async def run():
        async with httpx.AsyncClient(trust_env=False) as client:
            async with streamable_http_client(http_url, http_client=client) as (reader, writer, _):
                await check_session(reader, writer, backend)

    asyncio.run(asyncio.wait_for(run(), TIMEOUT))
