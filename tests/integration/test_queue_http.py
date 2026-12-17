"""Use the real HTTP client and in-process FastMCP dispatch."""
import pytest
import requests
from mcp.server.fastmcp import FastMCP

from tools.job import register_job_tools


@pytest.fixture
def jobs(client, asset_registry):
    server = FastMCP("jobs")
    register_job_tools(server, client, asset_registry)
    return server


def test_poll_job_through_completion(backend, jobs, call_tool):
    entry = [1, "job-1", {}, {}, ["9"]]
    backend.pending = [entry]
    queued = call_tool(jobs, "get_job", prompt_id="job-1")
    assert queued["status"] == "queued"
    assert queued["position"] == 1

    backend.running = [backend.pending.pop()]
    assert call_tool(jobs, "get_job", prompt_id="job-1")["status"] == "running"

    outputs = {"9": {"images": [{"filename": "out.png", "subfolder": "", "type": "output"}]}}
    backend.history["job-1"] = {
        "prompt": backend.running.pop(),
        "outputs": outputs,
        "status": {"status_str": "success", "completed": True, "messages": []},
    }
    result = call_tool(jobs, "get_job", prompt_id="job-1")
    assert result["status"] == "completed"
    assert result["outputs"] == outputs


def test_history_is_scoped_to_prompt(backend, client):
    backend.history = {"first": {"outputs": {}}, "other": {"outputs": {}}}
    assert client.get_history() == backend.history
    assert client.get_history("first") == {"first": {"outputs": {}}}
    assert client.get_history("missing") == {}


def test_cancel_deletes_only_requested_pending_job(backend, jobs, call_tool):
    active = [1, "active", {}, {}, []]
    other = [3, "other", {}, {}, []]
    backend.running = [active]
    backend.pending = [[2, "remove", {}, {}, []], other]

    call_tool(jobs, "cancel_job", prompt_id="remove")

    assert backend.posts == [{"delete": ["remove"]}]
    queue = call_tool(jobs, "get_queue_status")
    assert queue["queue_running"] == [active]
    assert queue["queue_pending"] == [other]


def test_queue_delete_does_not_interrupt_active_job(backend, client):
    """A successful queue POST alone cannot confirm cancellation."""
    active = [1, "active", {}, {}, []]
    backend.running = [active]
    response = requests.post(
        f"{backend.url}/queue", json={"delete": ["active"]}, timeout=2
    )
    assert response.status_code == 200
    assert response.content == b""
    assert client.get_queue()["queue_running"] == [active]


@pytest.mark.xfail(
    strict=True,
    raises=requests.exceptions.JSONDecodeError,
    reason="cancel_prompt parses ComfyUI's empty HTTP 200 as JSON",
)
def test_cancel_accepts_empty_success_response(backend, client):
    backend.pending = [[1, "remove", {}, {}, []]]
    try:
        client.cancel_prompt("remove")
    except Exception as exc:
        # The client wraps requests errors. Only expect the known decode failure.
        if isinstance(exc.__context__, requests.exceptions.JSONDecodeError):
            raise exc.__context__ from None
        raise
    assert client.get_queue()["queue_pending"] == []
