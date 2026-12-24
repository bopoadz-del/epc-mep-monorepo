"""One server, several users: each key and each job works on its own plant and in its own folder."""
from __future__ import annotations

import hashlib
import inspect
import json
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from threadforge import agent_tools, server
from threadforge._paths import FIXTURES_DIR
from threadforge.exporters.ifc_in import public_rack_path
from threadforge.guards import reset_rate_limits

PLANT_A, PLANT_B = "sample_pid.xml", "sample_pid_rich.xml"
LINE_A, LINE_B = "120-P-1001", "200-P-1001"
TOKENS = "engineer:ann:write,engineer:bob:write,engineer:eve:read,reviewer:rev:read,admin:adm:admin"


class User:
    def __init__(self, client: TestClient, token: str) -> None:
        self.client, self.headers = client, {"Authorization": f"Bearer {token}"}

    def tool(self, name: str, **arguments):
        reset_rate_limits()
        return self.client.post(f"/tools/{name}", headers=self.headers, json={"arguments": arguments})

    def ok(self, name: str, **arguments) -> dict:
        response = self.tool(name, **arguments)
        assert response.status_code == 200, response.text
        return response.json()

    def lines(self) -> str:
        return json.dumps(self.ok("query_graph", summary=True))

    def post(self, path: str, **kwargs):
        reset_rate_limits()
        return self.client.post(path, headers=self.headers, **kwargs)

    def get(self, path: str):
        return self.client.get(path, headers=self.headers)

    def finished_job(self, **body) -> str:
        response = self.post("/jobs", json=body)
        assert response.status_code == 202, response.text
        job_id = response.json()["id"]
        deadline = time.monotonic() + 30
        while (job := self.get(f"/jobs/{job_id}").json())["state"] not in {"done", "error"}:
            assert time.monotonic() < deadline, job
            time.sleep(0.05)
        assert job["state"] == "done", job
        return job_id


@pytest.fixture
def data(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("TF_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("TF_API_TOKENS", TOKENS)
    for name in ("TF_ALLOW_ANONYMOUS_WRITE", "TF_DATABASE_URL", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path / "data"


@pytest.fixture
def user(data):
    client = TestClient(server.create_app())
    return lambda token: User(client, token)


def _files(folder: Path) -> dict[str, str]:
    return {
        str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


# -- one user's work is not another's ---------------------------------------
def test_work_on_another_plant_leaves_a_finished_job_as_it_was(user, data):
    ann, bob = user("ann"), user("bob")
    ann.ok("ingest_dexpi", path=PLANT_A)
    job_id = bob.finished_job(fixture=PLANT_B)
    folder = data / "jobs" / job_id
    files, served = _files(folder), bob.get(f"/jobs/{job_id}/artefacts/quantities").content
    assert LINE_B.encode() in served and LINE_A.encode() not in served

    for someone in (ann, bob):  # the job's owner goes on with something else too
        someone.ok("ingest_dexpi", path=PLANT_A)
        someone.ok("run_pipeline_stage", stage="outputs", run_all=True)
        someone.ok("clash_check")
        someone.ok("export_artefacts")

    assert _files(folder) == files
    assert bob.get(f"/jobs/{job_id}/artefacts/quantities").content == served


def test_a_plant_stays_loaded_while_others_load_theirs(user):
    ann, bob = user("ann"), user("bob")
    ann.ok("ingest_dexpi", path=PLANT_A)
    before = ann.lines()
    bob.ok("ingest_dexpi", path=PLANT_B)
    bob.finished_job(fixture=PLANT_B)
    assert ann.lines() == before != bob.lines()


def test_a_key_that_loaded_nothing_has_nothing(user):
    user("ann").ok("ingest_dexpi", path=PLANT_A)
    refused = user("bob").tool("query_graph")
    assert refused.status_code == 409 and "ingest_dexpi first" in refused.json()["detail"]


def test_exports_of_two_keys_are_kept_and_served_apart(user, data):
    ann, bob = user("ann"), user("bob")
    ann.ok("ingest_dexpi", path=PLANT_A)
    bob.ok("ingest_dexpi", path=PLANT_B)
    exported = {u: u.ok("export_artefacts") for u in (ann, bob)}
    assert exported[ann]["output_dir"] != exported[bob]["output_dir"]
    for who, own, foreign in ((ann, LINE_A, LINE_B), (bob, LINE_B, LINE_A)):
        served = who.get(f"/jobs/{exported[who]['artefacts_id']}/artefacts/quantities").text
        assert own in served and foreign not in served


def test_the_process_session_is_not_the_servers(user):
    agent_tools.ingest_dexpi(PLANT_B)
    graph = agent_tools.SESSION.graph
    user("ann").ok("ingest_dexpi", path=PLANT_A)
    assert agent_tools.SESSION.graph is graph


# -- only the files a client is meant to reach ------------------------------
@pytest.fixture
def secret(tmp_path) -> Path:
    path = tmp_path / "secret.xml"
    path.write_text((FIXTURES_DIR / PLANT_A).read_text(encoding="utf-8"), encoding="utf-8")
    return path


def test_files_outside_uploads_and_fixtures_are_not_read(user, data, secret):
    ann = user("ann")
    (data / "uploads").mkdir(parents=True)
    (data / "uploads" / "link.xml").symlink_to(secret)
    (data / "elsewhere.xml").write_bytes(secret.read_bytes())
    outside = [
        str(secret),
        str(secret.with_name("not-there.xml")),  # the same answer: nothing to learn from it
        f"{data}/uploads/../elsewhere.xml",
        str(data / "uploads" / "link.xml"),
        "../" * 30 + str(secret).lstrip("/"),
        str(data / "registry.db"),
    ]
    for path in outside:
        assert ann.tool("ingest_dexpi", path=path).status_code == 403, path
        for field in ("path", "fixture", "schedule"):
            assert ann.post("/jobs", json={field: path}).status_code == 403, (field, path)
    ann.ok("ingest_dexpi", path=PLANT_A)
    assert ann.tool("attach_schedule", path=str(secret)).status_code == 403


@pytest.mark.parametrize("path", ["", "  ", "a\0b", 7, ["x"], {"a": 1}])
def test_a_path_that_is_none_is_refused_in_words(user, path):
    for name, key in (("ingest_dexpi", "path"), ("attach_schedule", "path"), ("export_artefacts", "output_dir")):
        ann = user("ann")
        ann.ok("ingest_dexpi", path=PLANT_A)
        refused = ann.tool(name, **{key: path})
        assert refused.status_code == 422 and "not a usable path" in refused.json()["detail"], refused.text


def test_an_upload_and_the_bundled_fixtures_can_be_read(user):
    ann = user("ann")
    uploaded = ann.post("/upload", content=(FIXTURES_DIR / PLANT_B).read_bytes()).json()["path"]
    schedule = ann.post("/upload", content=(FIXTURES_DIR / "sample_schedule.json").read_bytes()).json()["path"]
    for path in (uploaded, PLANT_B, str(FIXTURES_DIR / PLANT_B)):
        ann.ok("ingest_dexpi", path=path)
        assert ann.ok("query_graph")["summary"]["pipeline_count"] == 4
    assert ann.ok("attach_schedule", path=schedule)["activities_loaded"] > 0
    assert ann.ok("attach_schedule", path="sample_schedule.json")["activities_loaded"] > 0
    ann.finished_job(path=uploaded, schedule=schedule)
    assert ann.tool("ingest_dexpi", path="no_such_fixture.xml").status_code == 404


def test_an_upload_can_be_read_where_the_data_folder_is_relative(user, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TF_DATA", "data")
    ann = user("ann")
    uploaded = ann.post("/upload", content=(FIXTURES_DIR / PLANT_B).read_bytes()).json()["path"]
    ann.ok("ingest_dexpi", path=uploaded)
    assert Path(ann.ok("export_artefacts", output_dir="issue-1")["output_dir"]).is_relative_to(tmp_path / "data")
    ann.finished_job(path=uploaded)


def test_exports_stay_in_the_keys_own_folder(user, data, tmp_path):
    ann, bob = user("ann"), user("bob")
    ann.ok("ingest_dexpi", path=PLANT_A)
    bob.ok("ingest_dexpi", path=PLANT_B)
    bobs = Path(bob.ok("export_artefacts")["output_dir"])
    job_folder = data / "jobs" / bob.finished_job(fixture=PLANT_B)
    before = _files(tmp_path)

    own = Path(ann.ok("clash_check")["path"]).parents[1]
    (own / "way-out").symlink_to(tmp_path)
    for target in (str(tmp_path / "x"), "../x", "a/../../x", str(bobs), str(job_folder), str(data), "way-out/x"):
        assert ann.tool("export_artefacts", output_dir=target).status_code == 403, target
    after = _files(tmp_path)
    assert {k: after[k] for k in before if k != "data/registry.db"} == {
        k: v for k, v in before.items() if k != "data/registry.db"
    }

    exported = Path(ann.ok("export_artefacts", output_dir="issue-1")["output_dir"])
    assert exported == own / "issue-1" and _files(exported)


def test_every_tool_argument_that_is_a_path_is_checked():
    """A new tool with a path argument must be added to the server's tables."""
    known = {(t, a) for table in (server.INPUT_FILE_ARGS, server.OUTPUT_DIR_ARGS) for t, a in table.items()}
    found = {
        (name, arg)
        for name, fn in agent_tools.TOOL_REGISTRY.items()
        for arg, p in inspect.signature(fn).parameters.items()
        if "Path" in str(p.annotation) or any(w in arg for w in ("path", "dir", "file"))
    }
    assert found == known


# -- a key with read access writes nothing ----------------------------------
def test_read_access_writes_nothing_whatever_the_role(user, data):
    eve = user("eve")
    eve.ok("ingest_dexpi", path=PLANT_A)
    eve.ok("attach_schedule", path="sample_schedule.json")
    eve.ok("build_work_packages")
    before = {k: v for k, v in _files(data).items() if k != "registry.db"}

    assert eve.post("/upload", content=b"<a/>").status_code == 403
    assert eve.post("/jobs", json={"fixture": PLANT_A}).status_code == 403
    for name in sorted(set(agent_tools.TOOL_REGISTRY) - server.READ_TOOLS):
        assert eve.tool(name).status_code == 403, name
    assert eve.tool("look_ahead", export_csv=True).status_code == 403
    assert eve.tool("co_activity_check", export_report=True).status_code == 403

    for name in ("query_graph", "look_ahead", "co_activity_check", "maturity_check", "dexpi_coverage", "build_test_packs"):
        eve.ok(name)
    assert {k: v for k, v in _files(data).items() if k != "registry.db"} == before


def test_tools_open_to_read_access_write_no_file(tmp_path):
    """READ_TOOLS holds what it says: each one, run for real, leaves its folder empty."""
    arguments = {
        "ingest_dexpi": {"path": PLANT_B},
        "attach_schedule": {"path": str(FIXTURES_DIR / "sample_schedule.json")},
        "attach_obstacles": {"path": public_rack_path()},
        "build_work_packages": {},
    }
    readers = sorted(server.READ_TOOLS)
    readers.sort(key=lambda n: list(arguments).index(n) if n in arguments else len(arguments))
    with agent_tools.use_session(agent_tools.Session(output_dir=tmp_path / "out")):
        for name in readers:
            agent_tools.TOOL_REGISTRY[name](**arguments.get(name, {}))
            assert not (tmp_path / "out").exists(), name


@pytest.mark.parametrize("token", ["ann", "adm"])
def test_write_and_admin_access_still_write(user, token):
    someone = user(token)
    someone.ok("ingest_dexpi", path=PLANT_A)
    assert someone.ok("export_artefacts")["artefact_hashes"]
    someone.finished_job(fixture=PLANT_A)


def test_reviewer_still_only_reads_results(user):
    rev = user("rev")
    job_id = user("ann").finished_job(fixture=PLANT_A)
    assert rev.get(f"/jobs/{job_id}/artefacts/quantities").status_code == 200
    assert rev.tool("query_graph").status_code == 403
    assert rev.post("/jobs", json={"fixture": PLANT_A}).status_code == 403


def test_every_job_has_a_session_of_its_own(user, data, monkeypatch):
    """Two jobs may run at once, so neither may work on the process's shared plant."""
    seen = []
    ingest = agent_tools.ingest_dexpi

    def watched(path=None):
        seen.append((agent_tools.current_session(), agent_tools.current_session().output_dir))
        return ingest(path=path)

    monkeypatch.setattr(agent_tools, "ingest_dexpi", watched)
    jobs = [user("bob").finished_job(fixture=plant) for plant in (PLANT_A, PLANT_B)]
    (first, folder_a), (second, folder_b) = seen
    assert first is not second
    assert agent_tools.SESSION not in (first, second)
    assert [folder_a, folder_b] == [data / "jobs" / job for job in jobs]


@pytest.mark.parametrize(("size", "status"), [(2 * 1024 * 1024 + 1, 413), (2 * 1024 * 1024 - 1024, 200)])
def test_an_upload_is_limited_to_two_mebibytes(user, size, status):
    drawing = b"<PlantModel>" + b" " * (size - 25) + b"</PlantModel>"
    assert len(drawing) == size
    response = user("ann").post("/upload", files={"file": ("p.xml", drawing, "application/xml")})
    assert response.status_code == status, response.text
