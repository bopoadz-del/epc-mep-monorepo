"""Hand-over documents, IWP release and IFC obstacles, reached the way a user reaches them."""

from __future__ import annotations

import csv
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from threadforge import agent_tools as tools
from threadforge import server
from threadforge._paths import FIXTURES_DIR
from threadforge.cli import main
from threadforge.exporters.documents import FORMATS
from threadforge.exporters.ifc import reopen_counts, validate_ifc4
from threadforge.exporters.ifc_in import public_rack_path
from threadforge.exporters.pdf import extract_pdf_text
from threadforge.exporters.schedule_io import (
    export_mspdi,
    export_xer,
    iwp_tasks,
    parse_mspdi,
    parse_xer,
    validate_mspdi,
)
from threadforge.guards import reset_rate_limits
from threadforge.server import create_app

PLANT = "sample_pid_rich.xml"
AUTH = {"Authorization": "Bearer ann"}


@pytest.fixture
def session(tmp_path):
    with tools.use_session(tools.Session(output_dir=tmp_path)) as own:
        tools.ingest_dexpi(PLANT)
        yield own


@pytest.fixture
def client(tmp_path, monkeypatch):
    for name in ("TF_DATABASE_URL", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TF_DATA", str(tmp_path))
    monkeypatch.setenv("TF_API_TOKENS", "engineer:ann:write,engineer:eve:read")
    reset_rate_limits()
    return TestClient(create_app(), headers=AUTH)


def _schedule(tmp_path: Path, wp_ids: tuple[str, str]) -> Path:
    path = tmp_path / "plan.csv"
    with path.open("w", newline="") as fh:
        rows = csv.writer(fh)
        rows.writerow(["id", "name", "wp_id", "start", "finish", "predecessors"])
        rows.writerow(["A1", "Erect steel", wp_ids[0], "2031-05-05", "2031-05-16", ""])
        rows.writerow(["A2", "Hang pipe", wp_ids[1], "2031-05-19", "2031-06-20", "A1; A0"])
    return path


# -- export_documents ------------------------------------------------------------
def test_every_format_is_written_and_can_be_opened(session, tmp_path):
    from openpyxl import load_workbook

    tools.build_work_packages()
    iwps = [w for w in session.graph.work_packages.values() if w.wp_type == "IWP"]
    tools.attach_schedule(_schedule(tmp_path, (iwps[0].id, iwps[1].id)))
    out = tools.export_documents(output_dir=tmp_path / "issue")
    assert out["formats"] == list(FORMATS)
    root = tmp_path / "issue"
    lines = {p.line_number for p in session.graph.pipelines.values()}
    assert all(Path(a["path"]).is_file() and Path(a["path"]).is_relative_to(root) for a in out["artefacts"])

    assert validate_ifc4(root / "ifc" / "model.ifc")["errors"] == []
    assert reopen_counts(root / "ifc" / "model.ifc")["IfcPipeSegment"] >= len(lines)
    for suffix in ("dxf", "pdf"):
        assert {p.name for p in (root / suffix).iterdir()} == {f"plot_plan.{suffix}", *(f"{n}.iso.{suffix}" for n in lines)}
    for number in lines:
        assert number in extract_pdf_text(root / "pdf" / f"{number}.iso.pdf")
    lists = load_workbook(root / "xlsx" / "lists.xlsx", read_only=True)
    assert {row[1] for row in lists["lines"].iter_rows(min_row=2, values_only=True)} == lines
    take_off = json.loads((root / "mto" / "mto.json").read_text())
    assert take_off["ok"] and {row["line_number"] for row in take_off["per_line"]} == lines
    with (root / "weld" / "weld_ndt.csv").open() as fh:
        assert {row["line_number"] for row in csv.DictReader(fh)} == lines
    assert validate_mspdi(root / "schedule" / "schedule.xml")["ok"]
    assert [t["task_code"] for t in parse_xer(root / "schedule" / "schedule.xer")["TASK"]] == [iwps[0].id, iwps[1].id]


def test_the_same_plant_gives_the_same_lists_later(session, tmp_path):
    schedule = str(FIXTURES_DIR / "sample_schedule.json")
    written = []
    for folder in ("a", "b"):
        tools.ingest_dexpi(PLANT)
        tools.attach_schedule(schedule)
        tools.export_documents(["xlsx", "mto", "weld", "schedule"], output_dir=tmp_path / folder)
        written.append({p.name: p.read_bytes() for p in (tmp_path / folder).rglob("*") if p.is_file()})
        time.sleep(1.1)
    assert len(written[0]) == 6
    assert [name for name in written[0] if written[0][name] != written[1][name]] == []


def test_only_the_formats_asked_for_are_written(session, tmp_path):
    out = tools.export_documents(["xlsx", "mto"])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["mto", "xlsx"]
    assert [a["kind"] for a in out["artefacts"]] == ["xlsx", "mto"]


def test_a_format_nobody_knows_or_a_missing_schedule_is_said_before_anything_is_written(session, tmp_path):
    with pytest.raises(ValueError, match="formats must be some of ifc, .*got dwg"):
        tools.export_documents(["ifc", "dwg"])
    with pytest.raises(ValueError, match="got none"):
        tools.export_documents([])
    with pytest.raises(RuntimeError, match="attach_schedule"):
        tools.export_documents(["schedule"])
    assert list(tmp_path.iterdir()) == []


# -- the schedule file says what the schedule says -----------------------------------
LOOK_AHEAD = {
    "from": "2031-05-05",
    "to": "2031-07-01",
    "work_packages": [
        {"id": "W1", "name": "one", "wp_type": "IWP", "start": "2031-05-05", "finish": "2031-05-16"},
        {"id": "W2", "name": "two", "wp_type": "IWP", "start": "2031-05-19", "finish": "2031-06-20"},
        {"id": "W3", "name": "three", "wp_type": "IWP", "start": "2031-05-19", "finish": "2031-05-30"},
        {"id": "C1", "name": "cwp", "wp_type": "CWP", "start": "2031-05-05", "finish": "2031-06-20"},
    ],
    "activities": [
        {"id": "A1", "wp_id": "W1", "start": "2031-05-05", "finish": "2031-05-16", "predecessors": ["GONE"]},
        {"id": "A2", "wp_id": "W2", "start": "2031-05-19", "finish": "2031-06-01", "predecessors": ["A1"]},
        {"id": "A3", "wp_id": "W2", "start": "2031-06-02", "finish": "2031-06-20", "predecessors": ["A2", "A1"]},
        {"id": "A4", "wp_id": "W3", "start": "2031-05-19", "finish": "2031-05-30", "predecessors": []},
    ],
}


@pytest.mark.parametrize(
    ("packages", "ids", "links"),
    [
        (LOOK_AHEAD["work_packages"], ["W1", "W2", "W3"], [("2", "1")]),
        ([], ["A1", "A2", "A3", "A4"], [("2", "1"), ("3", "2"), ("3", "1")]),
    ],
)
def test_tasks_carry_the_schedules_own_dates_and_links(tmp_path, packages, ids, links):
    look = {**LOOK_AHEAD, "work_packages": packages}
    xer = parse_xer(export_xer(look, tmp_path / "a.xer"))
    assert [t["task_code"] for t in xer["TASK"]] == ids
    dates = {row["id"]: (row["start"], row["finish"]) for row in (packages or look["activities"])}
    assert [(t["start_date"], t["end_date"]) for t in xer["TASK"]] == [dates[i] for i in ids]
    assert [(link["task_id"], link["pred_task_id"]) for link in xer["TASKPRED"]] == links
    msp = export_mspdi(look, tmp_path / "a.xml")
    assert validate_mspdi(msp)["errors"] == []
    assert parse_mspdi(msp)["task_count"] == len(ids)
    assert msp.read_text().count("<PredecessorUID>") == len(links)


def test_a_task_without_dates_is_an_error_not_a_date_somebody_made_up(tmp_path):
    undated = {**LOOK_AHEAD["work_packages"][0]}
    del undated["start"]
    with pytest.raises(KeyError, match="start"):
        iwp_tasks({**LOOK_AHEAD, "work_packages": [undated]})


# -- IWP release ------------------------------------------------------------------
def test_an_iwp_is_released_once_all_four_constraints_are_reported(session):
    with pytest.raises(RuntimeError, match="build_work_packages"):
        tools.release_iwps()
    tools.build_work_packages()
    ids = sorted(w.id for w in session.graph.work_packages.values() if w.wp_type == "IWP")
    assert tools.release_iwps()["released"] == []
    ready = dict.fromkeys(("materials_on_site", "drawings_ifc", "scaffold", "permit"), True)
    for missing in ready:
        assert tools.release_iwps({ids[0]: {**ready, missing: False}})["released"] == []
    # What was reported before stays; only the last constraint is still to come.
    out = tools.release_iwps({ids[0]: {"permit": True}})
    assert out["released"] == [ids[0]] and out["blocked"] == ids[1:]
    for wp in session.graph.work_packages.values():
        wp.start, wp.finish = session.schedule.schedule_date, session.schedule.schedule_date
    assert [w["id"] for w in tools.look_ahead(released_only=True)["work_packages"]] == [ids[0]]
    assert len(tools.look_ahead()["work_packages"]) == len(session.graph.work_packages)

    with pytest.raises(ValueError, match="unknown constraint crane"):
        tools.release_iwps({ids[0]: {"crane": True}})
    with pytest.raises(ValueError, match="no IWP 'CWA-PLANT'"):
        tools.release_iwps({"CWA-PLANT": ready})


# -- IFC obstacles ------------------------------------------------------------------
def test_lines_are_routed_again_around_the_steel_in_an_ifc_file(session):
    from tests.crafted import four_line_ifc_graph, pipe_and_box_hits

    session.graph = four_line_ifc_graph()
    tools.generate_routes_astar(session.graph)
    out = tools.attach_obstacles(public_rack_path())
    assert out["structure_count"] > 0
    boxes = session.graph.metadata["ifc_obstacles"]["aabbs"]
    assert pipe_and_box_hits(list(session.graph.routes.values()), boxes) == 0
    with pytest.raises(ValueError, match="only IFC files"):
        tools.attach_obstacles("site.rvt")


# -- over HTTP and on the command line ------------------------------------------------
def _finish(client: TestClient, **body) -> dict:
    job_id = client.post("/jobs", json=body).json()["id"]
    for _ in range(600):
        job = client.get(f"/jobs/{job_id}").json()
        if job["state"] in ("done", "error"):
            return job
        time.sleep(0.05)
    raise AssertionError(job)


def test_a_job_writes_the_documents_it_is_asked_for_and_serves_them(client):
    job = _finish(client, fixture=PLANT, documents=["ifc", "xlsx"])
    assert job["state"] == "done", job
    assert client.get(f"/jobs/{job['id']}/artefacts/ifc").content.startswith(b"ISO-10303-21;")
    assert client.get(f"/jobs/{job['id']}/artefacts/xlsx").content.startswith(b"PK")
    assert client.get(f"/jobs/{job['id']}/artefacts/pdf").status_code == 404
    assert client.post("/jobs", json={"fixture": PLANT, "documents": ["dwg"]}).status_code == 422
    ifc = client.get(f"/jobs/{job['id']}/artefacts/ifc")
    for known, status in ((ifc.headers["etag"], 304), (ifc.headers["etag"].strip('"'), 304), ('"other"', 200)):
        again = client.get(f"/jobs/{job['id']}/artefacts/ifc", headers={"If-None-Match": known})
        assert again.status_code == status
    scheduled = _finish(client, fixture=PLANT, schedule="sample_schedule.json", documents=["schedule"])
    assert scheduled["state"] == "done", scheduled
    assert set(json.loads(client.get(f"/jobs/{scheduled['id']}/artefacts/schedule").content)["files"]) == {
        "schedule.xer",
        "schedule.xml",
    }
    unscheduled = _finish(client, fixture=PLANT, documents=["schedule"])
    assert unscheduled["state"] == "error" and "attach_schedule" in unscheduled["error"]


def test_documents_and_obstacles_over_http(client):
    def tool(name, headers=AUTH, **args):
        return client.post(f"/tools/{name}", json=args, headers=headers)

    assert tool("ingest_dexpi", path=PLANT).status_code == 200
    upload = client.post("/upload", content=public_rack_path().read_bytes())
    assert upload.status_code == 200 and upload.json()["path"].endswith(".ifc")
    assert tool("attach_obstacles", path=upload.json()["path"]).json()["structure_count"] > 0
    out = tool("export_documents", formats=["pdf"], output_dir="issue-1").json()
    assert set(out["artefact_hashes"]) and all(name.startswith("pdf/") for name in out["artefact_hashes"])
    assert tool("export_documents", output_dir="../elsewhere").status_code == 403
    assert tool("export_documents", headers={"Authorization": "Bearer eve"}).status_code == 403


def test_health_says_degraded_when_the_schema_is_not_the_servers(client, monkeypatch):
    assert client.get("/health").json()["status"] == "ok"
    monkeypatch.setattr(server, "SCHEMA_VERSION", 99)
    assert client.get("/health").json()["status"] == "degraded"


def test_the_command_line_writes_documents(tmp_path, capsys):
    schedule = str(FIXTURES_DIR / "sample_schedule.json")
    args = ["export", "--path", PLANT, "--schedule", schedule, "--obstacles", str(public_rack_path())]
    with tools.use_session(tools.Session(output_dir=tmp_path)):
        assert main([*args, "--format", "mto", "--format", "schedule", "--output", str(tmp_path / "o")]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert sorted(p.name for p in (tmp_path / "o").iterdir()) == ["mto", "schedule"]
