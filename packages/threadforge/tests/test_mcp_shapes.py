"""MCP result shapes from the real ``threadforge-mcp`` stdio server (MCP 2025-06-18).

Every response is checked against the shapes the MCP specification defines for ``tools/list``
(``Tool``), ``tools/call`` (``CallToolResult``), ``resources/list`` (``Resource``) and
``resources/read`` (``ReadResourceResult`` with text or blob contents), and the decoded payloads
are compared with what the Python tools and the HTTP API return for the same data.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import time
from typing import Any

import pytest

from threadforge.guards import reset_rate_limits
from threadforge.mcp_server import LATEST_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS

from .test_mcp_lifecycle import StdioClient

JSON_SCHEMA_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}


# ---------------------------------------------------------------------------
# Shape checks (MCP schema 2025-06-18)
# ---------------------------------------------------------------------------


def assert_json_schema_object(schema: Any) -> None:
    """``Tool.inputSchema``: a JSON Schema whose root is ``type: object``."""
    assert isinstance(schema, dict), schema
    assert schema.get("type") == "object", schema
    props = schema.get("properties", {})
    assert isinstance(props, dict), schema
    for name, prop in props.items():
        assert isinstance(name, str) and isinstance(prop, dict), (name, prop)
        types = [prop["type"]] if "type" in prop else [p.get("type") for p in prop.get("anyOf", [])]
        assert types and set(types) <= JSON_SCHEMA_TYPES, (name, prop)
    required = schema.get("required", [])
    assert isinstance(required, list) and set(required) <= set(props), schema
    assert isinstance(schema.get("additionalProperties", True), bool), schema
    json.dumps(schema)  # a JSON document, not Python objects


def assert_tool(tool: Any) -> None:
    assert isinstance(tool, dict), tool
    assert isinstance(tool["name"], str) and tool["name"], tool
    assert isinstance(tool["description"], str) and tool["description"], tool
    assert_json_schema_object(tool["inputSchema"])


def assert_text_content(item: Any) -> str:
    assert isinstance(item, dict), item
    assert item["type"] == "text", item
    assert isinstance(item["text"], str), item
    return item["text"]


def assert_call_tool_result(result: Any, *, is_error: bool) -> list[str]:
    """``CallToolResult``: ``content`` array of content blocks, optional ``isError`` boolean."""
    assert isinstance(result, dict), result
    assert isinstance(result["content"], list) and result["content"], result
    texts = [assert_text_content(item) for item in result["content"]]
    assert result.get("isError", False) is is_error, result
    if "structuredContent" in result:
        assert isinstance(result["structuredContent"], dict), result
    return texts


def assert_resource(resource: Any) -> None:
    assert isinstance(resource, dict), resource
    assert isinstance(resource["uri"], str) and resource["uri"].startswith("threadforge://job/"), resource
    assert isinstance(resource["name"], str) and resource["name"], resource
    assert isinstance(resource.get("mimeType", ""), str), resource


def assert_resource_contents(item: Any, uri: str) -> bytes:
    """``TextResourceContents`` (``text``) or ``BlobResourceContents`` (base64 ``blob``)."""
    assert isinstance(item, dict), item
    assert item["uri"] == uri, item
    assert isinstance(item["mimeType"], str), item
    assert ("text" in item) != ("blob" in item), item
    if "text" in item:
        assert isinstance(item["text"], str), item
        data = item["text"].encode("utf-8")
    else:
        assert isinstance(item["blob"], str), item
        try:
            data = base64.b64decode(item["blob"], validate=True)
        except binascii.Error as exc:  # pragma: no cover - the assertion message is the point
            raise AssertionError(f"blob is not base64: {exc}") from exc
    meta = item["_meta"]
    assert isinstance(meta, dict), item
    assert meta["sha256"] == hashlib.sha256(data).hexdigest(), item["uri"]
    assert meta["size"] == len(data), item["uri"]
    return data


# ---------------------------------------------------------------------------
# Real server
# ---------------------------------------------------------------------------


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.delenv("TF_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    c = StdioClient(tmp_path)
    reply = c.request(
        1,
        "initialize",
        {"protocolVersion": LATEST_PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "shapes", "version": "0"}},
    )
    assert reply["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION
    c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    yield c
    c.kill()


def test_tools_list_shapes(server):
    tools = server.request(2, "tools/list")["result"]["tools"]
    assert tools
    for tool in tools:
        assert_tool(tool)
    by_name = {t["name"]: t for t in tools}
    # schemas come from the tool signatures: required params, types and defaults are declared
    revise = by_name["revise_pid"]["inputSchema"]
    assert set(revise["required"]) == {"entity_type", "entity_id", "updates"}
    assert revise["properties"]["updates"]["type"] == "object"
    assert revise["additionalProperties"] is False
    clash = by_name["clash_check"]["inputSchema"]
    assert clash["properties"]["clearance"]["type"] == "number"
    assert clash["properties"]["clearance"]["default"] == 0.025
    assert "required" not in clash
    # query_graph takes **filters, so its schema admits any property
    assert by_name["query_graph"]["inputSchema"]["additionalProperties"] is True


def test_tools_call_result_matches_the_tool_output(server):
    from threadforge import agent_tools

    called = server.request(3, "tools/call", {"name": "ingest_dexpi", "arguments": {"path": "sample_pid_rich.xml"}})
    assert "error" not in called, called
    texts = assert_call_tool_result(called["result"], is_error=False)
    decoded = json.loads(texts[0])
    assert decoded == called["result"]["structuredContent"]
    assert decoded["ok"] is True

    # the same call in-process returns the same output the server serialised
    direct = agent_tools.ingest_dexpi("sample_pid_rich.xml")
    assert decoded["summary"] == direct["summary"]
    assert decoded["maturity"] == direct["maturity"]
    assert decoded["stages"] == direct["stages"]

    queried = server.request(4, "tools/call", {"name": "query_graph", "arguments": {"summary": True}})
    q_texts = assert_call_tool_result(queried["result"], is_error=False)
    q = json.loads(q_texts[0])
    assert q == queried["result"]["structuredContent"]
    assert q["filters"] == {"summary": True}
    assert q["summary"] == direct["summary"]


def test_tool_failures_are_is_error_results_not_protocol_errors(server):
    # the tool raises: no graph has been ingested in this server process
    raised = server.request(5, "tools/call", {"name": "clash_check", "arguments": {}})
    assert "error" not in raised, raised
    texts = assert_call_tool_result(raised["result"], is_error=True)
    assert "No graph loaded" in texts[0]
    assert "structuredContent" not in raised["result"]

    # argument validation against the advertised inputSchema
    bad_type = server.request(6, "tools/call", {"name": "clash_check", "arguments": {"clearance": "wide"}})
    assert "clearance" in assert_call_tool_result(bad_type["result"], is_error=True)[0]
    unknown_arg = server.request(7, "tools/call", {"name": "clash_check", "arguments": {"radius": 1}})
    assert "radius" in assert_call_tool_result(unknown_arg["result"], is_error=True)[0]
    missing = server.request(8, "tools/call", {"name": "revise_pid", "arguments": {"entity_type": "tag"}})
    missing_text = assert_call_tool_result(missing["result"], is_error=True)[0]
    assert "entity_id" in missing_text and "updates" in missing_text

    # the tool's own validation raises too
    server.request(9, "tools/call", {"name": "ingest_dexpi", "arguments": {}})
    negative = server.request(10, "tools/call", {"name": "clash_check", "arguments": {"clearance": -1}})
    assert "non-negative" in assert_call_tool_result(negative["result"], is_error=True)[0]


def test_unknown_tool_and_malformed_params_are_invalid_params(server):
    assert server.request(11, "tools/call", {"name": "no_such_tool", "arguments": {}})["error"]["code"] == -32602
    assert server.request(12, "tools/call", {"arguments": {}})["error"]["code"] == -32602
    assert server.request(13, "tools/call", {"name": "ingest_dexpi", "arguments": [1]})["error"]["code"] == -32602
    assert server.request(14, "tools/call")["error"]["code"] == -32602
    assert server.request(15, "ping")["result"] == {}


def _make_job(tmp_path, monkeypatch) -> tuple[Any, dict[str, str], str]:
    from fastapi.testclient import TestClient

    from threadforge.server import create_app

    reset_rate_limits()
    monkeypatch.setenv("TF_DATA", str(tmp_path))
    monkeypatch.setenv("TF_API_TOKENS", "engineer:eng-token:write")
    monkeypatch.delenv("TF_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    client = TestClient(create_app())
    headers = {"Authorization": "Bearer eng-token"}
    job_id = client.post("/jobs", headers=headers, json={"fixture": "sample_pid_rich.xml"}).json()["id"]
    deadline = time.time() + 60
    while time.time() < deadline:
        state = client.get(f"/jobs/{job_id}", headers=headers).json().get("state")
        if state in {"done", "error"}:
            break
        time.sleep(0.1)
    assert state == "done", state
    return client, headers, job_id


def test_resources_list_and_read_shapes_match_http(tmp_path, monkeypatch, server):
    # `server` was started on the same TF_DATA, so it reads the registry the HTTP app writes
    client, headers, job_id = _make_job(tmp_path, monkeypatch)

    listed = server.request(20, "resources/list")["result"]["resources"]
    assert listed
    for resource in listed:
        assert_resource(resource)
    scoped = server.request(21, "resources/list", {"job_id": job_id})["result"]["resources"]
    assert scoped and {r["uri"] for r in scoped} <= {r["uri"] for r in listed}

    kinds_seen: set[str] = set()
    for i, resource in enumerate(scoped):
        kind = resource["uri"].rsplit("/", 1)[1]
        read = server.request(30 + i, "resources/read", {"uri": resource["uri"]})
        assert "error" not in read, read
        contents = read["result"]["contents"]
        assert isinstance(contents, list) and len(contents) == 1
        item = contents[0]
        data = assert_resource_contents(item, resource["uri"])
        assert item["mimeType"] == resource["mimeType"]
        kinds_seen.add("text" if "text" in item else "blob")

        http = client.get(f"/jobs/{job_id}/artefacts/{kind}", headers=headers)
        assert http.status_code == 200, kind
        assert data == http.content, kind
        assert item["_meta"]["sha256"] == http.headers["x-content-sha256"], kind
        if "text" in item:
            assert item["mimeType"] == "application/json"
            assert json.loads(item["text"])["kind"] == kind
    # the job stores single-file kinds (binary blob) and multi-file kinds (JSON manifest text)
    assert kinds_seen == {"text", "blob"}


def test_unreadable_registry_is_internal_error_and_server_lives(server):
    # nothing has migrated this TF_DATA registry: the server reports it and keeps serving
    reply = server.request(44, "resources/list")
    assert reply["error"]["code"] == -32603
    assert "internal error" in reply["error"]["message"]
    assert server.request(45, "ping")["result"] == {}


def test_resources_read_errors(tmp_path, monkeypatch, server):
    from threadforge.server import create_app

    monkeypatch.setenv("TF_DATA", str(tmp_path))
    create_app()  # migrates the registry the server process reads
    missing = server.request(40, "resources/read", {"uri": "threadforge://job/missing/pcf"})
    assert missing["error"]["code"] == -32002
    assert missing["error"]["data"] == {"uri": "threadforge://job/missing/pcf"}
    assert server.request(41, "resources/read", {"uri": "http://elsewhere/x"})["error"]["code"] == -32602
    assert server.request(42, "resources/read", {})["error"]["code"] == -32602
    assert server.request(43, "resources/list", {"job_id": 7})["error"]["code"] == -32602


@pytest.mark.parametrize("version", SUPPORTED_PROTOCOL_VERSIONS)
def test_tool_result_shape_under_every_negotiated_version(tmp_path, monkeypatch, version):
    monkeypatch.delenv("TF_DATABASE_URL", raising=False)
    c = StdioClient(tmp_path)
    try:
        init = c.request(1, "initialize", {"protocolVersion": version, "capabilities": {}})
        assert init["result"]["protocolVersion"] == version
        c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        result = c.request(2, "tools/call", {"name": "dexpi_coverage", "arguments": {}})["result"]
        # `content` + `isError` exist in every revision; structuredContent is an extra field there
        text = assert_call_tool_result(result, is_error=False)[0]
        assert json.loads(text) == result["structuredContent"]
    finally:
        c.kill()
