"""MCP JSON-RPC resources/list + resources/read (B33/B36)."""
from __future__ import annotations

import base64
import hashlib
import json

from threadforge.mcp_server import handle_message, parse_job_resource, resource_uri


def test_parse_job_resource():
    jid, kind = parse_job_resource("threadforge://job/job-abc/pcf")
    assert jid == "job-abc" and kind == "pcf"
    assert resource_uri("job-abc", "pcf") == "threadforge://job/job-abc/pcf"


def test_handle_tools_and_unknown():
    listed = handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {t["name"] for t in listed["result"]["tools"]}
    assert "ingest_dexpi" in names
    unknown = handle_message({"jsonrpc": "2.0", "id": 2, "method": "nope"})
    assert unknown["error"]["code"] == -32601
    called = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "ingest_dexpi", "arguments": {"path": "sample_pid.xml"}},
        }
    )
    assert "error" not in called
    result = called["result"]
    assert result["isError"] is False
    assert [c["type"] for c in result["content"]] == ["text"]
    decoded = json.loads(result["content"][0]["text"])
    assert decoded == result["structuredContent"]
    assert decoded["ok"] is True
    assert decoded["source"] == "sample_pid.xml"
    assert decoded["summary"]["tag_count"] > 0
    unknown_tool = handle_message(
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "nope", "arguments": {}}}
    )
    assert unknown_tool["error"]["code"] == -32602


def test_resources_list_empty_or_populated(tmp_path, monkeypatch):
    monkeypatch.setenv("TF_DATA", str(tmp_path))
    monkeypatch.delenv("TF_API_TOKENS", raising=False)
    from threadforge.server import create_app

    create_app()
    msg = handle_message({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})
    assert msg["result"]["resources"] == []
    missing = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "resources/read",
            "params": {"uri": "threadforge://job/missing/pcf"},
        }
    )
    assert missing["error"]["code"] == -32002
    assert missing["error"]["data"] == {"uri": "threadforge://job/missing/pcf"}
    bad_uri = handle_message(
        {"jsonrpc": "2.0", "id": 7, "method": "resources/read", "params": {"uri": "file:///etc/passwd"}}
    )
    assert bad_uri["error"]["code"] == -32602


def test_resources_read_populated_text_and_blob(tmp_path, monkeypatch):
    import time

    from fastapi.testclient import TestClient

    from threadforge.guards import reset_rate_limits
    from threadforge.server import create_app

    reset_rate_limits()
    monkeypatch.setenv("TF_DATA", str(tmp_path))
    monkeypatch.setenv("TF_API_TOKENS", "engineer:eng-token:write")
    monkeypatch.delenv("TF_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    client = TestClient(create_app())
    headers = {"Authorization": "Bearer eng-token"}
    job_id = client.post("/jobs", headers=headers, json={"fixture": "sample_pid_rich.xml"}).json()["id"]
    for _ in range(600):
        if client.get(f"/jobs/{job_id}", headers=headers).json().get("state") in {"done", "error"}:
            break
        time.sleep(0.1)
    listed = handle_message(
        {"jsonrpc": "2.0", "id": 8, "method": "resources/list", "params": {"job_id": job_id}}
    )["result"]["resources"]
    assert listed
    shapes = set()
    for res in listed:
        assert res["name"] == f"{job_id}/{res['uri'].rsplit('/', 1)[1]}"
        read = handle_message({"jsonrpc": "2.0", "id": 9, "method": "resources/read", "params": {"uri": res["uri"]}})
        (item,) = read["result"]["contents"]
        assert item["uri"] == res["uri"] and item["mimeType"] == res["mimeType"]
        if "text" in item:
            shapes.add("text")
            data = item["text"].encode("utf-8")
        else:
            shapes.add("blob")
            data = base64.b64decode(item["blob"], validate=True)
        assert item["_meta"] == {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        http = client.get(f"/jobs/{job_id}/artefacts/{res['uri'].rsplit('/', 1)[1]}", headers=headers)
        assert http.content == data
    assert shapes == {"text", "blob"}
