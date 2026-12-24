"""What every model store has to do, asked of both; the Speckle one on a real server."""
from __future__ import annotations

import uuid

import pytest

from app.config import get_settings
from app.monitors import FAIL, PASS, BoundaryMonitor
from app.store import (
    BranchHead,
    LocalModelStore,
    StoreUnavailable,
    get_store,
    store_holding,
    store_status,
)
from app.store.speckle import SpeckleModelStore, model_name


@pytest.fixture(params=["local", "speckle"])
def open_store(request, tmp_path):
    """Opens the store afresh on every call, as the API and the worker each do."""
    if request.param == "local":
        return lambda: LocalModelStore(tmp_path / "streams")
    host, token = request.getfixturevalue("speckle_account")
    return lambda: SpeckleModelStore(host, token)


@pytest.fixture
def run_key() -> str:
    return uuid.uuid4().hex


def test_moves_add_up_and_another_process_reads_them(open_store, run_key):
    store = open_store()
    stream = store.ensure_stream(run_key, f"mep-judge {run_key}")
    ids = [
        store.commit(stream, "L0|0_0", "duct", (100.0, 0.0, 0.0), "first", {"clash_key": "a::b"}),
        store.commit(stream, "L0|0_0", "duct", (50.0, -25.5, 0.0), "second"),
        store.commit(stream, "L0|0_0", "pipe", (0.0, 0.0, 12.0), "third"),
    ]
    assert len(set(ids)) == 3

    elsewhere = open_store()
    assert elsewhere.ensure_stream(run_key, f"mep-judge {run_key}") == stream
    head = elsewhere.branch_head(stream, "L0|0_0")
    assert head == BranchHead("L0|0_0", {"duct": (150.0, -25.5, 0.0), "pipe": (0.0, 0.0, 12.0)}, 3)
    # And a move made after the head was read is in the next one.
    store.commit(stream, "L0|0_0", "duct", (-150.0, 25.5, 0.0), "back")
    assert elsewhere.branch_head(stream, "L0|0_0").offset_for("duct") == (0.0, 0.0, 0.0)


def test_the_same_move_twice_counts_twice(open_store, run_key):
    store = open_store()
    stream = store.ensure_stream(run_key, f"mep-judge {run_key}")
    for _ in range(2):
        store.commit(stream, "z", "duct", (10.0, 0.0, 0.0), "again")
    assert store.branch_head(stream, "z").offset_for("duct") == (20.0, 0.0, 0.0)


# Names a level or a grid can have and a Speckle model cannot, and pairs that
# Speckle's lower-casing would merge.
AWKWARD = ["Level 01|A_1", "level 01|A_1", "Níveau #2, /ouest//|0_-1", "$R|0_0", "R|0_0", "R" * 118]


def test_zones_never_share_a_branch(open_store, run_key):
    store = open_store()
    stream = store.ensure_stream(run_key, f"mep-judge {run_key}")
    for i, zone in enumerate(AWKWARD, start=1):
        branch = store.ensure_branch(stream, zone)
        assert store.ensure_branch(stream, zone) == branch
        assert len(branch) <= 160, "longer than the column it is kept in"
        store.commit(stream, zone, "duct", (float(i), 0.0, 0.0), zone)
    heads = store.heads(stream, [*AWKWARD, "never touched"])
    assert [heads[z].offset_for("duct")[0] for z in AWKWARD] == [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    assert heads["never touched"].offsets == {} and heads["never touched"].commit_count == 0


def test_runs_do_not_see_each_others_moves(open_store):
    store = open_store()
    one, other = (store.ensure_stream(k, f"mep-judge {k}") for k in (uuid.uuid4().hex, uuid.uuid4().hex))
    store.commit(one, "z", "duct", (5.0, 0.0, 0.0), "m")
    assert store.branch_head(other, "z").offsets == {}


def test_model_names_keep_zones_apart_and_are_stable():
    names = [model_name(z) for z in AWKWARD]
    assert len(set(names)) == len(AWKWARD)
    assert all(n == n.lower() and n.startswith("zone/") and "//" not in n for n in names)
    assert model_name("Level 01|A_1") == model_name("Level 01|A_1")


# -- Speckle alone ---------------------------------------------------------
def test_a_branch_longer_than_one_page_is_read_to_its_start(speckle_account, run_key, monkeypatch):
    monkeypatch.setattr("app.store.speckle.PAGE", 3)
    store = SpeckleModelStore(*speckle_account)
    stream = store.ensure_stream(run_key, f"mep-judge {run_key}")
    for i in range(8):
        store.commit(stream, "z", "duct", (2.0**i, 0.0, 0.0), str(i))
    head = store.branch_head(stream, "z")
    assert head.commit_count == 8 and head.offset_for("duct") == (255.0, 0.0, 0.0)


def test_a_move_that_cannot_be_read_stops_the_caller(speckle_account, run_key, monkeypatch):
    from specklepy.transports.server import ServerTransport

    store = SpeckleModelStore(*speckle_account)
    stream = store.ensure_stream(run_key, f"mep-judge {run_key}")
    store.commit(stream, "z", "duct", (1.0, 0.0, 0.0), "m")

    def lost(self, *args, **kwargs):
        raise ConnectionError("the line dropped")

    monkeypatch.setattr(ServerTransport, "copy_object_and_children", lost)
    with pytest.raises(ConnectionError):
        SpeckleModelStore(*speckle_account).branch_head(stream, "z")


def test_projects_are_private(speckle_account, run_key):
    store = SpeckleModelStore(*speckle_account)
    stream = store.ensure_stream(run_key, f"mep-judge {run_key}")
    assert store._client.project.get(stream).visibility.value == "PRIVATE"


# -- which store a run gets ------------------------------------------------
def test_the_configured_server_is_used_and_reported(on_speckle):
    host, _ = on_speckle
    assert isinstance(get_store(), SpeckleModelStore)
    assert store_status() == {"backend": "speckle", "host": host, "reason": None}


@pytest.mark.parametrize("scopes", [("profile:read", "streams:read"), ("streams:read", "streams:write")])
def test_a_token_without_the_scopes_is_refused_at_the_door(speckle_account, scopes):
    from scripts.speckle_dev_token import make_token

    host, _ = speckle_account
    with pytest.raises(StoreUnavailable, match="scopes|refused"):
        SpeckleModelStore(host, make_token(host, scopes))


@pytest.mark.parametrize(
    ("host", "token", "says"),
    [
        ("http://127.0.0.1:9", "t", "did not answer"),
        ("localhost:3000", "t", "http"),
        ("http://127.0.0.1:9", "", "no Speckle token"),
    ],
)
def test_without_a_usable_server_a_new_run_stays_local_and_says_why(settings, monkeypatch, host, token, says):
    monkeypatch.setenv("MEPJ_SPECKLE_HOST", host)
    monkeypatch.setenv("MEPJ_SPECKLE_TOKEN", token)
    get_settings.cache_clear()
    assert isinstance(get_store(), LocalModelStore)
    status = store_status()
    assert status["backend"] == "local" and says in status["reason"]


def test_an_existing_run_is_never_read_from_the_other_store(settings, monkeypatch):
    local = get_store().ensure_stream("v1", "mep-judge v1")
    monkeypatch.setenv("MEPJ_SPECKLE_HOST", "http://127.0.0.1:9")
    monkeypatch.setenv("MEPJ_SPECKLE_TOKEN", "t")
    get_settings.cache_clear()
    assert isinstance(store_holding(local), LocalModelStore)
    with pytest.raises(StoreUnavailable):
        store_holding("8f3a1c22de")


# -- in the product --------------------------------------------------------
def _upload(client, project, name):
    from tests.conftest import ALIASES, GENERATED

    response = client.post(
        f"/projects/{project.id}/models",
        files={
            "ifc": (name, (GENERATED / name).read_bytes(), "application/octet-stream"),
            "aliases": ("aliases.json", ALIASES.read_bytes(), "application/json"),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["model_version"]


def _outcome(client, version):
    zones = client.get(f"/models/{version['id']}/zones").json()
    return sorted(
        (z["zone_key"], z["status"], p["element_gid"], tuple(p["move_vector"]), p["verdict"])
        for z in zones
        for p in client.get(f"/zones/{z['id']}/proposals").json()
    )


@pytest.mark.parametrize("ifc", ["arbitration_trap.ifc", "rebase_trap.ifc", "boundary_trap.ifc"])
def test_a_model_is_judged_the_same_on_either_store(request, client, project, settings, ifc):
    on_disk = _upload(client, project, ifc)
    assert on_disk["speckle_stream"].startswith("mv-")
    host, token = request.getfixturevalue("on_speckle")
    on_server = _upload(client, project, ifc)
    assert not on_server["speckle_stream"].startswith("mv-")
    assert _outcome(client, on_server) == _outcome(client, on_disk) != []

    zones = [z["zone_key"] for z in client.get(f"/models/{on_disk['id']}/zones").json()]
    disk = store_holding(on_disk["speckle_stream"]).heads(on_disk["speckle_stream"], zones)
    server = SpeckleModelStore(host, token).heads(on_server["speckle_stream"], zones)
    assert server == disk


def test_a_reviewers_edit_is_refused_while_the_runs_moves_are_out_of_reach(
    client, project, on_speckle, monkeypatch
):
    version = _upload(client, project, "arbitration_trap.ifc")
    zone, proposal = next(
        (z, p)
        for z in client.get(f"/models/{version['id']}/zones").json()
        for p in client.get(f"/zones/{z['id']}/proposals").json()
    )
    body = {
        "decision": "edit", "reviewer": "an engineer",
        "edits": [{"proposal_id": proposal["id"], "move_vector": [0.0, 1.0, 0.0]}],
    }
    monkeypatch.setenv("MEPJ_SPECKLE_HOST", "http://127.0.0.1:9")
    get_settings.cache_clear()
    refused = client.post(f"/zones/{zone['id']}/review", json=body)
    assert refused.status_code == 503, refused.text
    assert refused.json()["code"] == "dependency_unavailable"

    monkeypatch.setenv("MEPJ_SPECKLE_HOST", on_speckle[0])
    get_settings.cache_clear()
    assert client.post(f"/zones/{zone['id']}/review", json=body).status_code == 200


def test_the_boundary_monitor_sees_a_neighbours_move_on_speckle(speckle_account, run_key, mesh_cache):
    """The neighbour has moved into the gap: the same move passes before and fails after."""
    from tests.unit.test_monitors import ctx_for, side_by_side

    store = SpeckleModelStore(*speckle_account)
    stream = store.ensure_stream(run_key, f"mep-judge {run_key}")
    model, tray, main = side_by_side(gap_mm=600)
    context = ctx_for(model, tray, (100.0, 0.0, 0.0), neighbours=[main], store=store, stream=stream)

    def verdict():
        checks = {c.name: c.status for c in BoundaryMonitor().run(context).checks}
        return checks["nothing_pushed_into_neighbour"]

    assert verdict() == PASS
    SpeckleModelStore(*speckle_account).commit(stream, "L0|1_0", main, (-150.0, 0.0, 0.0), "towards the tray")
    assert verdict() == FAIL
