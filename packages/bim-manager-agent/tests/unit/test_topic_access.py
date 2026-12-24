"""Who may listen to what on ``GET /events/{topic}``."""
from __future__ import annotations

import pytest

from app.api import events
from app.api.auth import ROLE_OPERATOR, ROLE_REVIEWER, issue_key
from app.models import ModelVersion, Project, Zone


@pytest.fixture
def heard(monkeypatch) -> list[str]:
    """Record the topics that get through to the bus, and end their streams at once."""
    topics: list[str] = []

    async def stream(topic: str):
        topics.append(topic)
        yield events.format_sse("open", {"topic": topic})

    monkeypatch.setattr(events, "stream", stream)
    return topics


@pytest.fixture
def two_projects(db):
    """Two projects, each with a model version, a zone and a key of either role."""
    out = []
    for name in ("mine", "theirs"):
        project = Project(name=name)
        db.add(project)
        db.flush()
        mv = ModelVersion(project_id=project.id, ifc_sha256="a" * 64, ifc_path="/x.ifc")
        db.add(mv)
        db.flush()
        zone = Zone(model_version_id=mv.id, zone_key="L0|0_0")
        db.add(zone)
        db.flush()
        keys = [issue_key(db, project, name, role=r) for r in (ROLE_REVIEWER, ROLE_OPERATOR)]
        out.append({"model": mv.id, "zone": zone.id, "keys": keys})
    db.commit()
    return out


@pytest.mark.parametrize("kind", ["model", "zone"])
@pytest.mark.parametrize("role", [0, 1], ids=["reviewer", "operator"])
def test_a_key_hears_its_own_project_and_no_other(client, two_projects, heard, kind, role):
    mine, theirs = two_projects
    headers = {"X-API-Key": mine["keys"][role]}

    own = client.get(f"/events/{mine[kind]}", headers=headers)
    assert own.status_code == 200
    assert own.headers["content-type"].startswith("text/event-stream")
    assert mine[kind] in own.text

    other = client.get(f"/events/{theirs[kind]}", headers=headers)
    assert other.status_code == 403
    assert other.json()["code"] == "forbidden"
    assert heard == [mine[kind]]


@pytest.mark.parametrize("topic", ["no-such-topic", "f" * 32])
def test_an_unknown_topic_is_404_for_everyone(client, two_projects, heard, topic):
    for headers in ({}, {"X-API-Key": two_projects[0]["keys"][1]}):  # bootstrap, project key
        response = client.get(f"/events/{topic}", headers=headers)
        assert response.status_code == 404
        assert response.json()["code"] == "not_found"
    assert heard == []


def test_every_topic_at_once_is_for_the_bootstrap_operator_only(client, two_projects, heard):
    for key in two_projects[0]["keys"]:
        assert client.get("/events/*", headers={"X-API-Key": key}).status_code == 403
    assert heard == []
    assert client.get("/events/*").status_code == 200
    assert heard == ["*"]


def test_a_stream_needs_a_key(client, two_projects, heard):
    topic = two_projects[0]["model"]
    assert client.get(f"/events/{topic}", headers={"X-API-Key": "wrong"}).status_code == 401
    assert heard == []
