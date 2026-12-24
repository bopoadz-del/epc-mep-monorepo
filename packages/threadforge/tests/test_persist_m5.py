"""B29–B35: Alembic dual-backend, RBAC, ETag, SSE, MCP, guards, determinism."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from tests.databases import audit_mutation_blocked, migrate_both, postgres_url
from threadforge.guards import MAX_UPLOAD_BYTES, GuardError, reject_xml_bomb, reset_rate_limits
from threadforge.persist import (
    REQUIRED_TABLES,
    ROLES,
    SCHEMA_REVISION,
    SCHEMA_VERSION,
    append_job_event,
    apply_migrations,
    artefact_payload,
    database_url_from_env,
    find_job_by_key,
    get_job,
    hash_api_key,
    infer_kind,
    list_job_events,
    lookup_principal,
    new_key_hash,
    put_job,
    register_artefact_row,
    seed_hashed_keys,
    sqlite_url,
    verify_api_key,
)

ROOT = Path(__file__).resolve().parents[1]


def test_key_hash_is_not_plaintext():
    token = "eng-token"
    stored = new_key_hash(token)
    assert token not in stored
    assert stored.startswith("tfk1$")
    assert verify_api_key(token, stored)
    assert not verify_api_key("wrong", stored)
    salt = stored.split("$")[1]
    assert hash_api_key(token, salt) == stored


def test_alembic_sqlite_and_postgres(tmp_path):
    both = migrate_both(tmp_path / "reg.db")
    for side in ("sqlite", "postgres"):
        info = both[side]
        assert info["revision"] == SCHEMA_REVISION
        assert info["schema_version"] == SCHEMA_VERSION
        for table in REQUIRED_TABLES:
            assert table in info["tables"], (side, table)
    assert set(REQUIRED_TABLES) <= set(both["sqlite"]["tables"])
    assert set(REQUIRED_TABLES) <= set(both["postgres"]["tables"])


def test_servers_starting_together_on_an_empty_postgres_all_migrate():
    """Several processes migrate one empty database at the same moment; every one must succeed."""
    from sqlalchemy import create_engine, text

    pg_url = postgres_url()
    schema = f"together_{os.getpid()}"
    joiner = "&" if "?" in pg_url else "?"
    url = f"{pg_url}{joiner}options=-csearch_path%3D{schema}"
    admin = create_engine(pg_url, isolation_level="AUTOCOMMIT")
    code = (
        "import sys, time; from threadforge.persist import _alembic_config, apply_migrations; import alembic.command;"
        "time.sleep(max(0, float(sys.argv[2]) - time.time())); print(apply_migrations(sys.argv[1])['revision'])"
    )
    try:
        for _ in range(3):
            with admin.connect() as conn:
                conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
                conn.execute(text(f"CREATE SCHEMA {schema}"))
            start = str(time.time() + 3)
            procs = [
                subprocess.Popen(
                    [sys.executable, "-c", code, url, start], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
                )
                for _ in range(4)
            ]
            for proc in procs:
                out, err = proc.communicate(timeout=60)
                assert proc.returncode == 0, err[-1500:]
                assert out.strip() == SCHEMA_REVISION
    finally:
        with admin.connect() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        admin.dispose()


@pytest.fixture(params=["sqlite", "postgres"])
def registry(request, tmp_path):
    url = sqlite_url(tmp_path / "registry.db") if request.param == "sqlite" else postgres_url()
    apply_migrations(url)
    return url


def test_a_key_is_found_by_its_secret_and_nothing_else(registry):
    mine, other = f"key-{uuid.uuid4().hex}", f"key-{uuid.uuid4().hex}"
    seed_hashed_keys(registry, [("engineer", "write", mine), ("reviewer", "read", other)])
    assert lookup_principal(registry, mine) == {"role": "engineer", "access": "write"}
    assert lookup_principal(registry, other) == {"role": "reviewer", "access": "read"}
    assert lookup_principal(registry, mine[:-1]) is None
    assert not verify_api_key(mine, "not-a-hash")


def test_a_job_and_its_events_are_kept_per_job(registry):
    a, b = f"job-{uuid.uuid4().hex}", f"job-{uuid.uuid4().hex}"
    put_job(registry, a, "queued", job_key=f"k-{a}")
    put_job(registry, b, "queued")
    put_job(registry, a, "done", extra={"n": 3})
    assert get_job(registry, a) == {"id": a, "state": "done", "job_key": f"k-{a}", "n": 3}
    assert get_job(registry, b) == {"id": b, "state": "queued", "job_key": None}
    assert get_job(registry, "nobody") is None
    assert find_job_by_key(registry, f"k-{a}") == a
    assert find_job_by_key(registry, "k-nobody") is None
    first = append_job_event(registry, a, "queued")
    append_job_event(registry, b, "queued")
    second = append_job_event(registry, a, "done", {"n": 3})
    assert [(e["id"], e["name"], e["data"]) for e in list_job_events(registry, a)] == [
        (first, "queued", {}),
        (second, "done", {"n": 3}),
    ]
    assert [e["id"] for e in list_job_events(registry, a, after=first)] == [second]


def test_an_artefact_is_served_with_the_hash_of_its_bytes_as_they_are_now(registry, tmp_path):
    job = f"job-{uuid.uuid4().hex}"
    one, two = tmp_path / "a.pcf", tmp_path / "b.pcf"
    one.write_bytes(b"first")
    assert register_artefact_row(registry, job, "pcf", one) == hashlib.sha256(b"first").hexdigest()
    one.write_bytes(b"changed")
    changed = hashlib.sha256(b"changed").hexdigest()
    assert register_artefact_row(registry, job, "pcf", one) == changed
    assert artefact_payload(registry, job, "pcf") == (b"changed", changed, "application/octet-stream")
    two.write_bytes(b"second")
    register_artefact_row(registry, job, "pcf", two)
    data, digest, media = artefact_payload(registry, job, "pcf")
    assert json.loads(data) == {
        "kind": "pcf",
        "files": {"a.pcf": changed, "b.pcf": hashlib.sha256(b"second").hexdigest()},
    }
    assert (digest, media) == (hashlib.sha256(data).hexdigest(), "application/json")
    assert artefact_payload(registry, job, "ga") is None
    register_artefact_row(registry, job, "ga", one)
    one.unlink()
    assert artefact_payload(registry, job, "ga") is None


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("out/pcf/a.pcf", "pcf"),
        ("out/iso/a.svg", "isometric"),
        ("out/qty/quantities.json", "quantities"),
        ("out/weld/weld_ndt.csv", "weld"),
        ("out/schedule/schedule.xml", "schedule"),
        ("elsewhere/model.IFC", "ifc"),
        ("elsewhere/plan.svg", "isometric"),
        ("elsewhere/a.json", "elsewhere"),
        ("a.json", "json"),
        ("a.bin", "file"),
    ],
)
def test_the_folder_names_the_kind_and_the_suffix_only_where_it_does_not(path, kind):
    assert infer_kind(Path(path)) == kind


def test_the_registry_url_is_the_one_configured_first(monkeypatch, tmp_path):
    for name in ("TF_DATABASE_URL", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TF_DATA", str(tmp_path / "data"))
    assert database_url_from_env() == sqlite_url(tmp_path / "data" / "registry.db")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://general")
    assert database_url_from_env() == "postgresql+psycopg://general"
    monkeypatch.setenv("TF_DATABASE_URL", "postgresql+psycopg://own")
    assert database_url_from_env() == "postgresql+psycopg://own"


def test_audit_append_only_both(tmp_path):
    migrate_both(tmp_path / "reg2.db")

    sqlite_blocked = audit_mutation_blocked(sqlite_url(tmp_path / "reg2.db"))
    assert sqlite_blocked["update"] is True
    assert sqlite_blocked["delete"] is True
    pg_blocked = audit_mutation_blocked(postgres_url())
    assert pg_blocked["update"] is True
    assert pg_blocked["delete"] is True


def test_xml_bomb_rejected():
    bomb = (
        b'<?xml version="1.0"?>\n<!DOCTYPE lolz [\n'
        b'<!ENTITY lol "lol">\n<!ENTITY lol2 "&lol;&lol;">\n]>\n<lolz>&lol2;</lolz>'
    )
    with pytest.raises(GuardError) as exc:
        reject_xml_bomb(bomb)
    assert exc.value.code == "xml_bomb"
    assert exc.value.status == 400


def test_upload_too_large():
    with pytest.raises(GuardError) as exc:
        reject_xml_bomb(b"x" * (MAX_UPLOAD_BYTES + 1))
    assert exc.value.status == 413


def _client(tmp_path, monkeypatch, tokens="admin:adm-token:admin,engineer:eng-token:write,reviewer:rev-token:read"):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from threadforge.server import create_app

    reset_rate_limits()
    monkeypatch.setenv("TF_DATA", str(tmp_path))
    monkeypatch.setenv("TF_API_TOKENS", tokens)
    monkeypatch.delenv("TF_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    return TestClient(create_app())


def test_rbac_three_roles(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    rev = client.post("/jobs", headers={"Authorization": "Bearer rev-token"}, json={"fixture": "sample_pid.xml"})
    assert rev.status_code == 403
    eng = client.post("/jobs", headers={"Authorization": "Bearer eng-token"}, json={"fixture": "sample_pid.xml"})
    assert eng.status_code == 202
    adm = client.get("/tools", headers={"Authorization": "Bearer adm-token"})
    assert adm.status_code == 200
    from sqlalchemy import create_engine, text

    from threadforge.server import current_db_url

    engine = create_engine(current_db_url())
    with engine.connect() as conn:
        hashes = [r[0] for r in conn.execute(text("SELECT key_hash FROM api_keys")).fetchall()]
        roles = {r[0] for r in conn.execute(text("SELECT role FROM api_keys")).fetchall()}
        n_audit = conn.execute(text("SELECT COUNT(*) FROM audit_events")).scalar()
    engine.dispose()
    assert roles == set(ROLES) or roles >= {"admin", "engineer", "reviewer"}
    for h in hashes:
        assert "eng-token" not in h and "rev-token" not in h and "adm-token" not in h
    assert int(n_audit or 0) >= 1


def _wait_job(client, job_id: str, headers: dict[str, str], timeout: float = 45.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/jobs/{job_id}", headers=headers)
        assert r.status_code == 200
        body = r.json()
        if body.get("state") in {"done", "error"}:
            return body
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} not finished")


def test_artefact_etag_304(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    headers = {"Authorization": "Bearer eng-token"}
    created = client.post("/jobs", headers=headers, json={"fixture": "sample_pid_rich.xml"})
    assert created.status_code == 202
    job_id = created.json()["id"]
    job = _wait_job(client, job_id, headers)
    assert job["state"] == "done"
    first = client.get(f"/jobs/{job_id}/artefacts/pcf", headers=headers)
    assert first.status_code == 200
    etag = first.headers.get("etag")
    digest = first.headers.get("x-content-sha256")
    assert etag and digest
    assert digest == etag.strip('"')
    second = client.get(
        f"/jobs/{job_id}/artefacts/pcf",
        headers={**headers, "If-None-Match": etag},
    )
    assert second.status_code == 304


def test_sse_job_events(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    headers = {"Authorization": "Bearer eng-token"}
    created = client.post("/jobs", headers=headers, json={"fixture": "sample_pid.xml"})
    job_id = created.json()["id"]
    with client.stream("GET", f"/jobs/{job_id}/events", headers=headers) as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        text = "".join(resp.iter_text())
    assert "event: queued" in text
    assert "event: running" in text or "event: done" in text
    assert "event: done" in text or "event: error" in text


def test_mcp_resource_hash_equals_http(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    headers = {"Authorization": "Bearer eng-token"}
    created = client.post("/jobs", headers=headers, json={"fixture": "sample_pid_rich.xml"})
    job_id = created.json()["id"]
    _wait_job(client, job_id, headers)
    http = client.get(f"/jobs/{job_id}/artefacts/pcf", headers=headers)
    assert http.status_code == 200
    http_sha = http.headers["x-content-sha256"]
    from threadforge.mcp_server import read_resource, resource_content_bytes, resource_uri

    (item,) = read_resource(resource_uri(job_id, "pcf"))["contents"]
    assert item["_meta"]["sha256"] == http_sha
    assert resource_content_bytes(item) == http.content
    assert item["_meta"]["size"] == len(http.content)


def test_rate_limit_429(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    clock = [1000.0]
    monkeypatch.setattr("threadforge.guards.time.monotonic", lambda: clock[0])

    def codes(token: str, n: int) -> list[int]:
        return [client.get("/tools", headers={"Authorization": f"Bearer {token}"}).status_code for _ in range(n)]

    assert codes("eng-token", 25) == [200] * 20 + [429] * 5
    assert codes("rev-token", 1) == [200], "one key's traffic used up another's allowance"
    clock[0] += 1.9
    assert codes("eng-token", 1) == [429]
    clock[0] += 0.2
    assert codes("eng-token", 21) == [200] * 20 + [429]


def test_cross_process_hashes(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    script = ROOT / "scripts" / "cross_process_export.py"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    r1 = subprocess.run(
        [sys.executable, str(script), str(a)],
        check=True,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
    )
    r2 = subprocess.run(
        [sys.executable, str(script), str(b)],
        check=True,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
    )
    h1 = json.loads(r1.stdout.strip().splitlines()[-1])
    h2 = json.loads(r2.stdout.strip().splitlines()[-1])
    common = set(h1) & set(h2)
    assert common
    mismatches = [k for k in common if h1[k] != h2[k]]
    assert not mismatches
