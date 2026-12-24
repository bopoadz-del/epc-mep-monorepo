"""HTTP auth fails closed: no configured API key never means anonymous write."""

from __future__ import annotations

import logging
import re

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from threadforge import agent_tools
from threadforge.guards import reset_rate_limits
from threadforge.server import create_app

# Public, documented opt-in (README "HTTP API auth"); spelled out so the contract is pinned here.
ANONYMOUS_WRITE_ENV = "TF_ALLOW_ANONYMOUS_WRITE"
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
TOKENS = "admin:adm-token:admin,engineer:eng-token:write,reviewer:rev-token:read"


@pytest.fixture
def env(tmp_path, monkeypatch):
    reset_rate_limits()
    monkeypatch.setenv("TF_DATA", str(tmp_path))
    for name in ("TF_API_TOKENS", ANONYMOUS_WRITE_ENV, "TF_DATABASE_URL", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    agent_tools.SESSION.output_dir = tmp_path
    return monkeypatch


class _Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.fixture
def server_log():
    """Handler on the server logger itself (alembic's fileConfig resets root handlers)."""
    logger = logging.getLogger("threadforge.server")
    handler = _Records()
    logger.addHandler(handler)
    yield handler
    logger.removeHandler(handler)


def _concrete_paths(app, methods: set[str]) -> list[tuple[str, str]]:
    """Every (method, path) the app declares for `methods`, with path params filled."""
    out: list[tuple[str, str]] = []
    for route in app.routes:
        path = getattr(route, "path", "")
        for method in sorted(set(getattr(route, "methods", set()) or set()) & methods):
            params = re.findall(r"{(\w+)}", path)
            if "name" in params:
                for tool in sorted(agent_tools.TOOL_REGISTRY):
                    out.append((method, path.replace("{name}", tool)))
                continue
            concrete = path
            for p in params:
                concrete = concrete.replace("{" + p + "}", f"probe-{p}")
            out.append((method, concrete))
    return out


def _assert_rejected(resp, method: str, path: str) -> None:
    assert resp.status_code == 401, (method, path, resp.status_code, resp.text[:200])
    body = resp.json()
    assert body["ok"] is False and body["detail"], (method, path, body)
    assert resp.headers.get("www-authenticate", "").lower().startswith("bearer"), (method, path)


def test_unconfigured_server_rejects_every_mutating_route(env):
    app = create_app()
    client = TestClient(app)
    routes = _concrete_paths(app, MUTATING)
    assert {p for _, p in routes} >= {"/jobs", "/upload", "/tools/export_artefacts"}
    for method, path in routes:
        resp = client.request(method, path, json={"fixture": "sample_pid.xml"})
        _assert_rejected(resp, method, path)
        bogus = client.request(
            method, path, json={}, headers={"Authorization": "Bearer made-up-token"}
        )
        _assert_rejected(bogus, method, path)
    assert agent_tools.SESSION.graph is None  # no tool body ran


def test_unconfigured_server_rejects_reads_but_health_is_open(env):
    app = create_app()
    client = TestClient(app)
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["fail_closed"] is True
    reads = [(m, p) for m, p in _concrete_paths(app, {"GET"}) if p.startswith(("/tools", "/jobs"))]
    assert reads
    for method, path in reads:
        _assert_rejected(client.request(method, path), method, path)


def test_configured_tokens_work_per_role(env):
    env.setenv("TF_API_TOKENS", TOKENS)
    client = TestClient(create_app())
    eng = {"Authorization": "Bearer eng-token"}
    rev = {"Authorization": "Bearer rev-token"}
    adm = {"Authorization": "Bearer adm-token"}
    assert client.post("/jobs", headers=eng, json={"fixture": "sample_pid.xml"}).status_code == 202
    assert client.post("/jobs", headers=adm, json={"fixture": "sample_pid.xml"}).status_code == 202
    assert client.post("/jobs", headers=rev, json={"fixture": "sample_pid.xml"}).status_code == 403
    assert client.post("/tools/query_graph", headers=rev, json={}).status_code == 403
    assert client.get("/tools", headers=rev).status_code == 200
    assert client.post("/tools/ingest_dexpi", headers=eng, json={"path": "sample_pid.xml"}).status_code == 200
    _assert_rejected(client.post("/jobs", json={"fixture": "sample_pid.xml"}), "POST", "/jobs")
    _assert_rejected(
        client.post("/jobs", headers={"Authorization": "Bearer wrong"}, json={}), "POST", "/jobs"
    )
    _assert_rejected(client.post("/jobs", headers={"Authorization": "Bearer "}, json={}), "POST", "/jobs")


def test_hashed_keys_still_enforced_after_env_tokens_removed(env):
    env.setenv("TF_API_TOKENS", TOKENS)
    create_app()  # seeds salted hashes into the registry
    env.delenv("TF_API_TOKENS")
    client = TestClient(create_app())
    _assert_rejected(client.post("/jobs", json={"fixture": "sample_pid.xml"}), "POST", "/jobs")
    eng = {"Authorization": "Bearer eng-token"}
    rev = {"Authorization": "Bearer rev-token"}
    assert client.post("/jobs", headers=eng, json={"fixture": "sample_pid.xml"}).status_code == 202
    assert client.post("/jobs", headers=rev, json={"fixture": "sample_pid.xml"}).status_code == 403


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off"])
def test_anonymous_write_needs_truthy_opt_in(env, value):
    env.setenv(ANONYMOUS_WRITE_ENV, value)
    client = TestClient(create_app())
    _assert_rejected(client.post("/jobs", json={"fixture": "sample_pid.xml"}), "POST", "/jobs")


def test_opt_in_flag_grants_anonymous_write_with_loud_warning(env, server_log):
    env.setenv(ANONYMOUS_WRITE_ENV, "1")
    client = TestClient(create_app())
    assert any(ANONYMOUS_WRITE_ENV in m and "WRITE" in m for m in server_log.messages)
    assert client.post("/tools/ingest_dexpi", json={"path": "sample_pid.xml"}).status_code == 200
    assert client.post("/jobs", json={"fixture": "sample_pid.xml"}).status_code == 202


def test_opt_in_flag_is_ignored_once_keys_are_configured(env, server_log):
    env.setenv(ANONYMOUS_WRITE_ENV, "1")
    env.setenv("TF_API_TOKENS", TOKENS)
    client = TestClient(create_app())
    assert any("ignored" in m for m in server_log.messages)
    _assert_rejected(client.post("/jobs", json={"fixture": "sample_pid.xml"}), "POST", "/jobs")
    eng = {"Authorization": "Bearer eng-token"}
    assert client.post("/jobs", headers=eng, json={"fixture": "sample_pid.xml"}).status_code == 202


def test_unconfigured_startup_warns_that_routes_are_closed(env, server_log):
    create_app()
    assert any("No API keys configured" in m for m in server_log.messages)


@pytest.mark.parametrize(
    ("key", "may_write"),
    [
        ("engineer:k:write", True),
        ("admin:k:admin", True),
        ("engineer:k:read", False),
        ("admin:k:read", False),
        ("reviewer:k:write", False),
        ("reviewer:k:admin", False),
    ],
)
def test_a_key_writes_only_when_its_access_and_its_role_both_allow_it(env, key, may_write):
    """A key whose role and access contradict each other gets the lesser of the two."""
    env.setenv("TF_API_TOKENS", key)
    client = TestClient(create_app(), headers={"Authorization": "Bearer k"})
    expected = {200, 201, 202} if may_write else {403}
    assert client.post("/jobs", json={"kind": "ingest_dexpi", "args": {}}).status_code in expected
    pid = b"<PlantModel/>"
    assert client.post("/upload", files={"file": ("a.xml", pid, "text/xml")}).status_code in expected
    # Loading a plant is no write: it stays in the key's own session (test_server_isolation.py).
    for tool in ("revise_pid", "cascade_rerun", "export_artefacts", "run_pipeline_stage", "clash_check"):
        answer = client.post(f"/tools/{tool}", json={"arguments": {}})
        assert (answer.status_code != 403) is may_write, tool
