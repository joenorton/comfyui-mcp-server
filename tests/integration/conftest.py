"""Small HTTP fixture for the queue and history endpoints.

Source-derived, not a live capture. Comfy-Org/ComfyUI at
a9d0f809a72b3987c2eb14592d2d8911493578fa:
- server.py:115-117, 1038-1081, 1139-1164, 1250-1262 (public queue entries, history, deletion)
- nodes.py:621-626 and server.py:850,907 (checkpoint discovery)
- execution.py:1469-1474, 1517-1555 (history records and pending queue deletion)

IDs and payloads are synthetic. Tests supply public five-field queue entries.
No execution, queue scheduling, running-job interrupts or model loading.
"""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from urllib.parse import unquote

import pytest

from comfyui_client import ComfyUIClient


@pytest.fixture
def backend(monkeypatch):
    """Serve isolated per-test state on an ephemeral loopback port."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    state = QueueState()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/object_info/CheckpointLoaderSimple":
                data = {"CheckpointLoaderSimple": {
                    "input": {"required": {"ckpt_name": [state.models, {}]}}
                }}
            elif self.path == "/queue":
                data = {"queue_running": state.running, "queue_pending": state.pending}
            elif self.path == "/history":
                data = state.history
            elif self.path.startswith("/history/"):
                key = unquote(self.path[len("/history/"):])
                data = {key: state.history[key]} if key in state.history else {}
            else:
                self.send_error(404)
                return
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            state.post_paths.append(self.path)
            if self.path.startswith("/api/jobs/") and self.path.endswith("/cancel"):
                code, payload = state.cancel_reply
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())
                return
            if self.path != "/queue":
                self.send_error(404)
                return
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.posts.append(payload)
            deleted = payload.get("delete", [])
            state.pending = [item for item in state.pending if item[1] not in deleted]
            # Upstream returns an empty 200 even if no queued item matched.
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        state.url = f"http://127.0.0.1:{server.server_port}"
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield state
        finally:
            server.shutdown()
            worker.join()


class QueueState:
    def __init__(self):
        self.models = ["fixture-a.safetensors", "fixture-b.ckpt"]
        self.running = []
        self.pending = []
        self.history = {}
        self.posts = []
        self.post_paths = []
        self.cancel_reply = (404, {})  # Default to legacy ComfyUI.


@pytest.fixture
def client(backend):
    return ComfyUIClient(backend.url)
