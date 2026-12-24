"""``background=true``: the upload that is answered now and judged later."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from arq.connections import RedisSettings, create_pool
from sqlalchemy import select

from app.api import routes
from app.models import LedgerEvent, ModelVersion
from app.worker.queue import enqueue_ingest, ingest_job_id
from tests.conftest import GENERATED, REPO_ROOT


def _upload(client, project_id: str, fixture: str = "gravity_trap.ifc", **form) -> Any:
    return client.post(
        f"/projects/{project_id}/models",
        files={"ifc": (fixture, (GENERATED / fixture).read_bytes(), "application/octet-stream")},
        data=form,
    )


# -- the answer -----------------------------------------------------------
def test_a_background_upload_is_committed_before_its_job_exists(
    client, db, project, monkeypatch
):
    """The worker may take the job at once, so the row has to be there first."""
    seen: list[tuple[str, str]] = []

    def enqueue(version_id: str) -> str:
        from app.db import get_session_factory

        with get_session_factory()() as other:  # what another process would see
            seen.append((version_id, other.get(ModelVersion, version_id).status))
        return ingest_job_id(version_id)

    monkeypatch.setattr(routes, "enqueue_ingest", enqueue)
    response = _upload(client, project.id, background="true")

    assert response.status_code == 202, response.text
    body = response.json()
    version = body["model_version"]
    assert seen == [(version["id"], "waiting")]
    assert body["job_id"] == ingest_job_id(version["id"])
    assert version["status"] == "waiting"
    assert client.get(f"/models/{version['id']}").json() == version
    assert client.get(f"/models/{version['id']}/zones").json() == []


@pytest.mark.parametrize("form", [{}, {"background": "false"}])
def test_an_upload_that_does_not_ask_for_it_is_judged_in_the_request(
    client, project, monkeypatch, form
):
    monkeypatch.setattr(routes, "enqueue_ingest", lambda _: pytest.fail("queued an inline upload"))
    response = _upload(client, project.id, **form)
    assert response.status_code == 201
    assert response.json()["model_version"]["status"] == "reviewed"
    assert response.json()["zones_created"] >= 1


def test_without_redis_a_background_upload_is_503_and_leaves_nothing(
    client, db, project, settings, no_redis
):
    response = _upload(client, project.id, background="true")

    assert response.status_code == 503
    assert response.json()["code"] == "dependency_unavailable"
    assert response.json()["detail"] == {"dependency": "redis"}
    assert db.execute(select(ModelVersion)).scalars().all() == []
    assert db.execute(select(LedgerEvent)).scalars().all() == []
    assert [p for p in Path(settings.upload_dir).rglob("*") if p.is_file()] == []

    # Only what needs Redis is refused without it.
    assert _upload(client, project.id).status_code == 201


def test_both_answers_are_in_the_openapi_schema(client):
    schema = client.get("/openapi.json").json()
    responses = schema["paths"]["/projects/{project_id}/models"]["post"]["responses"]

    def model(code: str) -> str:
        return responses[code]["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[1]

    assert {code: model(code) for code in ("201", "202", "500", "503")} == {
        "201": "IngestOut",
        "202": "IngestQueued",
        "500": "ErrorBody",
        "503": "ErrorBody",
    }
    assert set(schema["components"]["schemas"]["IngestQueued"]["required"]) == {
        "model_version",
        "job_id",
    }


# -- the queue ------------------------------------------------------------
def test_one_model_version_is_queued_once_however_often_it_is_asked_for(settings, live_redis):
    async def queued() -> list[tuple[str, tuple]]:
        redis = await create_pool(RedisSettings.from_dsn(live_redis))
        try:
            jobs = await redis.queued_jobs(queue_name=settings.ingest_queue)
            await redis.delete(settings.ingest_queue, *(f"arq:job:{j.job_id}" for j in jobs))
            return [(j.function, j.args) for j in jobs]
        finally:
            await redis.aclose()

    first, second = "a" * 32, "b" * 32
    assert enqueue_ingest(first) == enqueue_ingest(first) == ingest_job_id(first)
    assert enqueue_ingest(second) == ingest_job_id(second)

    assert sorted(asyncio.run(queued())) == [
        ("ingest_and_resolve", (first,)),
        ("ingest_and_resolve", (second,)),
    ]


# -- end to end -----------------------------------------------------------
@pytest.fixture
def live_api(db, live_redis):
    """The real application on a real port: own sessions, own loop, own lifespan."""
    from app.main import app

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    _until(lambda: server.started)
    _until(lambda: app.state.event_relay.listening.is_set())
    port = server.servers[0].sockets[0].getsockname()[1]
    with httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        headers={"X-API-Key": "test-bootstrap-key"},
        timeout=60,
    ) as client:
        yield client
    server.should_exit = True
    thread.join(timeout=20)
    assert not thread.is_alive(), "the API did not shut down"


def _until(condition, seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


class _Listener(threading.Thread):
    """Reads one topic over HTTP until the run it follows is over."""

    def __init__(self, client: httpx.Client, topic: str):
        super().__init__(daemon=True)
        self._client = client
        self._topic = topic
        self.events: list[tuple[str, dict]] = []
        self.opened = threading.Event()

    def run(self) -> None:
        with self._client.stream("GET", f"/events/{self._topic}") as response:
            assert response.status_code == 200
            name = ""
            for line in response.iter_lines():
                if line.startswith("event: "):
                    name = line.removeprefix("event: ")
                elif line.startswith("data: "):
                    self.events.append((name, json.loads(line.removeprefix("data: "))))
                    self.opened.set()
                    if name in ("run.complete", "run.failed"):
                        return

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.events]


def _judgement(client: httpx.Client, version_id: str) -> list[dict]:
    """Everything a run decided, without the ids that differ between two runs."""
    out = []
    for zone in client.get(f"/models/{version_id}/zones").json():
        clashes = client.get(f"/zones/{zone['id']}/clashes").json()
        key_of = {c["id"]: c["clash_key"] for c in clashes}
        proposals = client.get(f"/zones/{zone['id']}/proposals").json()
        for proposal in proposals:
            proposal["clash"] = key_of[proposal.pop("clash_id")]
            del proposal["id"], proposal["created_at"]
        for row in [zone, *clashes]:
            del row["id"]
        out.append({"zone": zone, "clashes": clashes, "proposals": proposals})
    return out


@pytest.mark.parametrize("fixture", ["arbitration_trap.ifc", "gravity_trap.ifc"])
def test_a_background_run_matches_the_inline_run_and_its_events_reach_the_client(
    live_api, project, fixture
):
    from app.db import get_engine

    queued = _upload(live_api, project.id, fixture, background="true")
    assert queued.status_code == 202, queued.text
    version_id = queued.json()["model_version"]["id"]

    listener = _Listener(live_api, version_id)
    listener.start()
    assert listener.opened.wait(10)
    assert get_engine().pool.checkedout() == 0, "an open stream must not hold a connection"

    worker = subprocess.run(
        [sys.executable, "-m", "arq", "app.worker.tasks.WorkerSettings", "--burst"],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120,
    )
    assert worker.returncode == 0, worker.stderr
    listener.join(timeout=20)
    assert not listener.is_alive(), f"the run's end never arrived; saw {listener.names}"

    done = live_api.get(f"/models/{version_id}").json()
    assert done["status"] == "reviewed", worker.stderr

    # The same file, judged inside the request, by the same API.
    everything = _Listener(live_api, "*")
    everything.start()
    assert everything.opened.wait(10)
    inline = _upload(live_api, project.id, fixture)
    assert inline.status_code == 201, inline.text
    inline_id = inline.json()["model_version"]["id"]
    everything.join(timeout=20)

    judged = _judgement(live_api, version_id)
    assert judged == _judgement(live_api, inline_id)
    assert any(z["clashes"] for z in judged) and any(z["proposals"] for z in judged)

    # Both paths tell the same story, in the same order, each event once.
    assert listener.names == everything.names
    assert listener.names[:2] == ["open", "ingest.started"]
    assert listener.names[-1] == "run.complete"
    assert listener.names.count("ingest.complete") == 1
    assert listener.events[-1][1]["model_version_id"] == version_id
