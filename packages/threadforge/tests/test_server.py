"""D10: FastAPI tools + deterministic export hashes."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from threadforge.server import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    from threadforge import agent_tools
    from threadforge.guards import reset_rate_limits

    reset_rate_limits()
    monkeypatch.setenv("TF_DATA", str(tmp_path))
    monkeypatch.setenv("TF_API_TOKENS", "engineer:eng-token:write")
    monkeypatch.delenv("TF_ALLOW_ANONYMOUS_WRITE", raising=False)
    monkeypatch.delenv("TF_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    agent_tools.SESSION.output_dir = tmp_path
    # re-bind data_dir
    app = create_app()
    return TestClient(app, headers={"Authorization": "Bearer eng-token"})


def test_tools_list(client):
    r = client.get("/tools")
    assert r.status_code == 200
    names = r.json()
    assert "ingest_dexpi" in names
    assert "export_artefacts" in names
    assert "clash_check" in names


def test_export_hashes_stable_across_two_runs(client, tmp_path):
    r1 = client.post("/tools/ingest_dexpi", json={"path": "sample_pid_rich.xml"})
    assert r1.status_code == 200
    e1 = client.post("/tools/export_artefacts", json={})
    assert e1.status_code == 200
    h1 = e1.json()["artefact_hashes"]
    assert h1

    # second export into same dir should yield identical hashes for stable artefacts
    e2 = client.post("/tools/export_artefacts", json={})
    assert e2.status_code == 200
    h2 = e2.json()["artefact_hashes"]
    # Compare overlapping keys (PCF/iso content deterministic)
    common = set(h1) & set(h2)
    assert common
    for k in common:
        if k.endswith((".pcf", ".svg", ".json", ".csv")):
            assert h1[k] == h2[k], k


def test_registry_db_created(client, tmp_path):
    client.post("/tools/ingest_dexpi", json={})
    client.post("/tools/export_artefacts", json={})
    assert (tmp_path / "registry.db").exists() or list(tmp_path.rglob("registry.db"))


def test_unknown_tool_is_404(client):
    r = client.post("/tools/no_such_tool", json={})
    assert r.status_code == 404


def test_typed_job_create_is_422(client):
    r = client.post("/jobs", json={"fixture": 123})
    assert r.status_code == 422


def test_duplicate_job_key_is_409(client):
    body = {"fixture": "sample_pid.xml", "job_key": "dup-job"}
    first = client.post("/jobs", json=body)
    assert first.status_code == 202
    second = client.post("/jobs", json=body)
    assert second.status_code == 409


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (b"", 200),
        (b"{}", 200),
        (b'{"arguments": {"path": "sample_pid_rich.xml"}}', 200),
        (b'{"path": "sample_pid', 400),
        (b'["sample_pid_rich.xml"]', 400),
        (b'{"arguments": "sample_pid_rich.xml"}', 400),
    ],
)
def test_a_tool_call_that_cannot_be_read_is_refused_not_run_with_defaults(client, body, status):
    from threadforge import agent_tools

    agent_tools.SESSION.graph = None
    assert client.post("/tools/ingest_dexpi", content=body).status_code == status
    assert (agent_tools.SESSION.graph is not None) is (status == 200)
