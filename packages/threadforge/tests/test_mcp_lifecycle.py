"""MCP lifecycle over the real stdio server: initialize -> initialized -> tools, ping, notifications.

Each test starts the installed ``threadforge-mcp`` console script as a subprocess and speaks
newline-delimited JSON-RPC 2.0 to it, the way an MCP client does.
"""
from __future__ import annotations

import json
import os
import select
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import threadforge
from threadforge.mcp_server import LATEST_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS

REPLY_TIMEOUT_S = 120.0


class StdioClient:
    """Minimal line-delimited JSON-RPC client around one server process."""

    def __init__(self, data_dir: Path) -> None:
        exe = shutil.which("threadforge-mcp", path=str(Path(sys.executable).parent))
        assert exe is not None, "threadforge-mcp is not installed beside this interpreter"
        env = {**os.environ, "TF_DATA": str(data_dir)}
        self.proc = subprocess.Popen(
            [exe],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )

    def send(self, msg: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def send_raw(self, line: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def recv(self) -> dict[str, Any]:
        assert self.proc.stdout is not None
        ready, _, _ = select.select([self.proc.stdout], [], [], REPLY_TIMEOUT_S)
        assert ready, "server sent no reply in time"
        line = self.proc.stdout.readline()
        assert line, f"server closed stdout; stderr: {self._stderr()}"
        return json.loads(line)

    def request(self, req_id: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        reply = self.recv()
        assert reply["jsonrpc"] == "2.0"
        assert reply["id"] == req_id, reply
        return reply

    def close(self) -> str:
        """Close stdin and return whatever the server still wrote to stdout before exiting."""
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.close()
        rest = self.proc.stdout.read()
        self.proc.wait(timeout=REPLY_TIMEOUT_S)
        return rest

    def _stderr(self) -> str:
        if self.proc.poll() is None or self.proc.stderr is None:
            return ""
        return self.proc.stderr.read()

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=REPLY_TIMEOUT_S)


@pytest.fixture
def client(tmp_path):
    c = StdioClient(tmp_path)
    yield c
    c.kill()


def _initialize(client: StdioClient, version: str) -> dict[str, Any]:
    return client.request(
        1,
        "initialize",
        {
            "protocolVersion": version,
            "capabilities": {},
            "clientInfo": {"name": "lifecycle-test", "version": "0"},
        },
    )


def test_full_lifecycle_initialize_initialized_list_call(client):
    reply = _initialize(client, LATEST_PROTOCOL_VERSION)
    result = reply["result"]
    assert result["protocolVersion"] == LATEST_PROTOCOL_VERSION
    assert "tools" in result["capabilities"]
    assert "resources" in result["capabilities"]
    assert result["serverInfo"] == {"name": "threadforge", "version": threadforge.__version__}

    # notifications get no reply: the next line on stdout must answer the request sent after them
    client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    client.send({"jsonrpc": "2.0", "method": "notifications/some-unknown-notification", "params": {"x": 1}})

    listed = client.request(2, "tools/list")
    names = {t["name"] for t in listed["result"]["tools"]}
    assert {"ingest_dexpi", "query_graph", "export_artefacts"} <= names
    for tool in listed["result"]["tools"]:
        assert tool["inputSchema"]["type"] == "object"

    ingested = client.request(3, "tools/call", {"name": "ingest_dexpi", "arguments": {}})
    assert "error" not in ingested, ingested
    assert ingested["result"]["isError"] is False
    ingest_out = json.loads(ingested["result"]["content"][0]["text"])
    assert ingest_out["ok"] is True
    summary = client.request(4, "tools/call", {"name": "query_graph", "arguments": {"summary": True}})
    assert "error" not in summary, summary
    assert summary["result"]["isError"] is False
    query_out = summary["result"]["structuredContent"]
    assert query_out == json.loads(summary["result"]["content"][0]["text"])
    assert query_out["summary"] == ingest_out["summary"]

    assert client.close() == ""


def test_initialize_echoes_each_supported_version(tmp_path):
    for version in SUPPORTED_PROTOCOL_VERSIONS:
        c = StdioClient(tmp_path)
        try:
            reply = _initialize(c, version)
            assert reply["result"]["protocolVersion"] == version
        finally:
            c.kill()


def test_initialize_unsupported_version_gets_latest(client):
    reply = _initialize(client, "1999-01-01")
    assert reply["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION


def test_initialize_without_protocol_version_is_invalid_params(client):
    reply = client.request(1, "initialize", {"capabilities": {}})
    assert reply["error"]["code"] == -32602


def test_ping_before_and_after_initialize(client):
    assert client.request(10, "ping")["result"] == {}
    _initialize(client, LATEST_PROTOCOL_VERSION)
    client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert client.request(11, "ping")["result"] == {}
    assert client.close() == ""


def test_notification_alone_produces_no_output(client):
    client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    client.send({"jsonrpc": "2.0", "method": "tools/list"})  # no id: a notification, even for a known method
    assert client.close() == ""


def test_unknown_method_and_parse_error_keep_server_alive(client):
    unknown = client.request(20, "no/such/method")
    assert unknown["error"]["code"] == -32601
    client.send_raw("{not json")
    parse_error = client.recv()
    assert parse_error["id"] is None
    assert parse_error["error"]["code"] == -32700
    assert client.request(21, "ping")["result"] == {}


def test_non_object_message_is_invalid_request_and_client_response_is_ignored(client):
    client.send_raw("[1, 2]")
    invalid = client.recv()
    assert invalid["id"] is None
    assert invalid["error"]["code"] == -32600
    client.send({"jsonrpc": "2.0", "id": 99, "result": {}})  # a response from the client: not answered
    assert client.request(30, "ping")["result"] == {}
    assert client.close() == ""
