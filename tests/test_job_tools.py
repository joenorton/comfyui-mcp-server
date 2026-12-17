"""Exercise registered job tools without a live ComfyUI instance."""
from unittest.mock import Mock

import pytest
from mcp.server.fastmcp import FastMCP

from comfyui_client import ComfyUIClient
from tools.job import register_job_tools


@pytest.fixture
def client():
    backend = Mock(spec=ComfyUIClient)
    backend.get_queue.return_value = {"queue_running": [], "queue_pending": []}
    return backend


@pytest.fixture
def job_tools(client, asset_registry):
    server = FastMCP("jobs")
    register_job_tools(server, client, asset_registry)
    return server


def test_queue_counts_and_entries(job_tools, client, call_tool):
    running = [[1, "active", {}, {}, []]]
    pending = [[2, "first", {}, {}, []], [3, "second", {}, {}, []]]
    client.get_queue.return_value = {"queue_running": running, "queue_pending": pending}

    result = call_tool(job_tools, "get_queue_status")

    assert result["status"] == "success"
    assert result["running_count"] == 1
    assert result["pending_count"] == 2
    assert result["queue_running"] == running
    assert result["queue_pending"] == pending


@pytest.mark.parametrize("prompt_id, status", [("active", "running"), ("second", "queued")])
def test_get_job_checks_exact_queue_id(job_tools, client, call_tool, prompt_id, status):
    client.get_queue.return_value = {
        "queue_running": [[1, "active", {}, {}, []]],
        "queue_pending": [[2, "second-prefix", {}, {}, []], [3, "second", {}, {}, []]],
    }

    result = call_tool(job_tools, "get_job", prompt_id=prompt_id)

    assert result["status"] == status
    assert result["prompt_id"] == prompt_id
    if status == "queued":
        assert result["position"] == 2
    client.get_history.assert_not_called()


def test_get_job_returns_completed_outputs(job_tools, client, call_tool):
    outputs = {"1": {"images": [{"filename": "test.png", "type": "output", "subfolder": ""}]}}
    client.get_history.return_value = {"finished": {"outputs": outputs}}

    result = call_tool(job_tools, "get_job", prompt_id="finished")

    client.get_history.assert_called_once_with("finished")
    assert result["status"] == "completed"
    assert result["prompt_id"] == "finished"
    assert result["outputs"] == outputs


@pytest.mark.parametrize("history", [{}, {"other": {"outputs": {"1": {}}}}])
def test_missing_job_does_not_return_other_outputs(job_tools, client, call_tool, history):
    client.get_history.return_value = history
    result = call_tool(job_tools, "get_job", prompt_id="missing")
    assert result["status"] == "not_found"
    assert "outputs" not in result


def test_queue_failure_falls_back_to_history(job_tools, client, call_tool):
    client.get_queue.side_effect = TimeoutError("queue unavailable")
    client.get_history.return_value = {"waiting": {"outputs": {}}}
    result = call_tool(job_tools, "get_job", prompt_id="waiting")
    assert result["status"] == "processing"


def test_history_failure_is_distinct_from_missing_job(job_tools, client, call_tool):
    client.get_history.side_effect = TimeoutError("history unavailable")
    result = call_tool(job_tools, "get_job", prompt_id="unknown")
    assert result["status"] == "error"
    assert "history unavailable" in result["error"]


def test_blank_id_skips_backend(job_tools, client, call_tool):
    result = call_tool(job_tools, "get_job", prompt_id="   ")
    assert result["status"] == "error"
    client.get_queue.assert_not_called()
    client.get_history.assert_not_called()


def test_list_assets_filters_and_serializes(job_tools, asset_registry, sample_asset_data, call_tool):
    asset = asset_registry.register_asset(**sample_asset_data, session_id="mine")
    asset_registry.register_asset(**{**sample_asset_data, "filename": "other.png"}, session_id="other")

    result = call_tool(job_tools, "list_assets", session_id="mine")

    assert result["count"] == 1
    assert [item["asset_id"] for item in result["assets"]] == [asset.asset_id]
    assert result["assets"][0]["asset_url"] == asset.asset_url
    assert result["assets"][0]["created_at"] == asset.created_at.isoformat()


def test_asset_metadata_includes_provenance(job_tools, asset_registry, sample_asset_data, call_tool):
    asset = asset_registry.register_asset(**sample_asset_data)
    result = call_tool(job_tools, "get_asset_metadata", asset_id=asset.asset_id)
    assert result["asset_id"] == asset.asset_id
    assert result["comfy_history"] == sample_asset_data["comfy_history"]
    assert result["submitted_workflow"] == sample_asset_data["submitted_workflow"]


def test_cancel_job_forwards_id(job_tools, client, call_tool):
    client.cancel_prompt.return_value = {"status": "cancel_requested"}
    result = call_tool(job_tools, "cancel_job", prompt_id="stop-me")
    client.cancel_prompt.assert_called_once_with("stop-me")
    assert result["status"] == "cancel_requested"
    assert result["prompt_id"] == "stop-me"


def test_cancel_failure_is_reported(job_tools, client, call_tool):
    client.cancel_prompt.side_effect = TimeoutError("cancel timed out")
    result = call_tool(job_tools, "cancel_job", prompt_id="stop-me")
    assert "cancel timed out" in result["error"]
    assert result["status"] == "error"
