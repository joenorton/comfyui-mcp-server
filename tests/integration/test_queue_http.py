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

    result = call_tool(jobs, "cancel_job", prompt_id="remove")
    assert result["status"] == "cancel_requested"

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


@pytest.mark.parametrize("http_status", [404, 405])
def test_cancel_accepts_empty_success_response(backend, client, http_status):
    backend.cancel_reply = (http_status, {})
    backend.pending = [[1, "remove", {}, {}, []]]
    result = client.cancel_prompt("remove")
    assert result["status"] == "cancel_requested"
    assert client.get_queue()["queue_pending"] == []


def test_running_job_uses_only_targeted_endpoint(backend, jobs, call_tool):
    backend.running = [[1, "active", {}, {}, []]]
    backend.cancel_reply = (200, {"cancelled": True})
    result = call_tool(jobs, "cancel_job", prompt_id="active")
    assert backend.post_paths == ["/api/jobs/active/cancel"]
    assert result["status"] == "cancel_requested"
    assert result["comfy_response"] == {"cancelled": True}


def test_legacy_running_job_is_left_alone(backend, jobs, call_tool):
    backend.running = [[1, "active", {}, {}, []]]
    result = call_tool(jobs, "cancel_job", prompt_id="active")
    assert result["status"] == "unsupported"
    assert backend.post_paths == ["/api/jobs/active/cancel"]


@pytest.mark.parametrize("reply", [(404, {}), (200, {"cancelled": False})])
def test_finished_and_missing_jobs(backend, client, reply):
    backend.cancel_reply = reply
    backend.history["done"] = {"outputs": {}}
    assert client.cancel_prompt("done")["status"] == "already_finished"
    assert client.cancel_prompt("unknown")["status"] == "not_found"
    assert backend.post_paths == ["/api/jobs/done/cancel", "/api/jobs/unknown/cancel"]


def test_targeted_no_op_does_not_retry_deletion(backend, client):
    backend.pending = [[1, "pending", {}, {}, []]]
    backend.cancel_reply = (200, {"cancelled": False})
    assert client.cancel_prompt("pending")["status"] == "not_cancelled"
    assert backend.post_paths == ["/api/jobs/pending/cancel"]


@pytest.mark.parametrize("reply", [(403, {}), (500, {}), (307, {}), (200, {"cancelled": "false"})])
def test_failure_never_triggers_a_second_post(backend, jobs, call_tool, reply):
    backend.pending = [[1, "pending", {}, {}, []]]
    backend.cancel_reply = reply
    result = call_tool(jobs, "cancel_job", prompt_id="pending")
    assert result["status"] == "error"
    assert result["error"]
    assert backend.post_paths == ["/api/jobs/pending/cancel"]


@pytest.mark.parametrize("invalid", ["", "  ", "..", "a/b"])
def test_invalid_id_rejected_before_post(backend, client, invalid):
    with pytest.raises(ValueError):
        client.cancel_prompt(invalid)
    assert backend.post_paths == []
