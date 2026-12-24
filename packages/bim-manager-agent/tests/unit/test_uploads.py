"""Uploads: each one kept apart, each one whole, and a failed run that says so."""
from __future__ import annotations

import io
import re
import time
import zipfile
from pathlib import Path

import ifcopenshell
import pytest
from fastapi import UploadFile
from sqlalchemy import select

from app.config import get_settings
from app.ledger import history
from app.models import ModelVersion, Project, Zone
from eng_common.hashing import file_sha256
from tests.conftest import ALIASES, GENERATED
from tests.fixtures.build_fixtures import BoxSpec, build

WHOLE = GENERATED / "gravity_trap.ifc"
#: Begins and ends as a STEP file must, with nothing readable in between.
UNPARSABLE = b"ISO-10303-21;\nHEADER;garbage;\nDATA;\n#1=foo\nEND-ISO-10303-21;\n"


def _spf(data: str) -> bytes:
    header = "FILE_DESCRIPTION((''),'2;1');\nFILE_NAME('','',(''),(''),'','','');\nFILE_SCHEMA(('IFC4'));"
    return f"ISO-10303-21;\nHEADER;\n{header}\nENDSEC;\nDATA;\n{data}ENDSEC;\nEND-ISO-10303-21;\n".encode()


#: Whole IFC files that open and hold nothing a clash can be found on.
NOTHING_TO_JUDGE = {
    "no elements": _spf(""),
    "a wall without a shape": _spf("#1=IFCWALL('0abcdefghijklmnopqrstu',$,'W1',$,$,$,$,$,$);\n"),
}


def _upload(client, project, content: bytes, filename: str = "model.ifc", programme=None, aliases=None, **form):
    files = {"ifc": (filename, content, "application/octet-stream")}
    if aliases is not None:
        files["aliases"] = ("aliases.json", aliases, "application/json")
    if programme is not None:
        files["programme"] = (programme[0], programme[1], "text/csv")
    return client.post(f"/projects/{project.id}/models", files=files, data=form)


def _files(settings) -> list[Path]:
    return [p for p in Path(settings.upload_dir).rglob("*") if p.is_file()]


def _versions(db) -> list[ModelVersion]:
    return list(db.execute(select(ModelVersion)).scalars())


# -- kept apart -----------------------------------------------------------
def test_two_uploads_of_one_name_are_two_models_that_still_diff_and_review(client, db, project):
    v1_bytes = (GENERATED / "diff_v1.ifc").read_bytes()
    v2_bytes = (GENERATED / "diff_v2.ifc").read_bytes()
    first = _upload(client, project, v1_bytes)
    second = _upload(client, project, v2_bytes)
    assert (first.status_code, second.status_code) == (201, 201), first.text + second.text
    v1 = db.get(ModelVersion, first.json()["model_version"]["id"])
    v2 = db.get(ModelVersion, second.json()["model_version"]["id"])

    assert Path(v1.ifc_path).read_bytes() == v1_bytes, "the second upload replaced the first"
    assert Path(v2.ifc_path).read_bytes() == v2_bytes
    assert Path(v1.ifc_path).parent != Path(v2.ifc_path).parent

    diff = client.get(f"/models/{v2.id}/diff/{v1.id}").json()
    counts = {k: diff[k] for k in ("resolved", "regressed", "new", "persisting")}
    assert counts == {"resolved": 1, "regressed": 0, "new": 0, "persisting": 0}

    # An edit re-opens the first version's own file and judges the vector on it.
    zones = client.get(f"/models/{v1.id}/zones").json()
    proposals = [
        (z["id"], p) for z in zones for p in client.get(f"/zones/{z['id']}/proposals").json()
    ]
    zone_id, proposal = proposals[-1]
    edited = client.post(
        f"/zones/{zone_id}/review",
        json={
            "decision": "edit",
            "reviewer": "an engineer",
            "edits": [{"proposal_id": proposal["id"], "move_vector": proposal["move_vector"]}],
        },
    )
    assert edited.status_code == 200, edited.text
    assert file_sha256(v1.ifc_path) == v1.ifc_sha256


@pytest.mark.parametrize(
    "filename", ["../../../outside.ifc", "/tmp/absolute.ifc", "a/b\\c.ifc", "MODEL.IFC"]
)
def test_a_client_file_name_is_shown_and_never_used_as_a_path(
    client, db, project, settings, filename
):
    response = _upload(client, project, WHOLE.read_bytes(), filename=filename)
    assert response.status_code == 201, response.text

    mv = db.get(ModelVersion, response.json()["model_version"]["id"])
    stored = Path(mv.ifc_path).resolve()
    assert stored.is_relative_to(Path(settings.upload_dir).resolve() / project.id)
    assert stored.suffix == ".ifc"
    assert Path(filename).stem.lower() not in str(stored.relative_to(Path(settings.upload_dir).resolve()))
    assert _files(settings) == [Path(mv.ifc_path)]
    assert response.json()["model_version"]["stats"]["source_filename"] == filename


def test_an_issue_in_the_bcf_still_names_the_file_the_engineer_uploaded(client, project):
    for filename in ("tower-east.ifc", "tower-west.ifc"):
        body = _upload(client, project, WHOLE.read_bytes(), filename=filename).json()
        zone = client.get(f"/models/{body['model_version']['id']}/zones").json()[0]
        archive = zipfile.ZipFile(io.BytesIO(client.get(f"/zones/{zone['id']}/bcf.zip").content))
        markups = [archive.read(n).decode() for n in archive.namelist() if n.endswith("markup.bcf")]
        assert markups
        assert all(f"<Title>{filename}: " in m for m in markups), markups[0]


def test_two_programmes_of_one_name_each_stay_with_their_model(client, db, project):
    programmes = [
        b"zone,planned_install_date\nventilation,2027-01-01\n",
        b"zone,planned_install_date\nventilation,2028-06-30\n",
    ]
    paths = []
    for content in programmes:
        response = _upload(client, project, WHOLE.read_bytes(), programme=("plan.csv", content))
        assert response.status_code == 201, response.text
        paths.append(db.get(ModelVersion, response.json()["model_version"]["id"]).programme_path)

    assert paths[0] != paths[1]
    assert [Path(p).read_bytes() for p in paths] == programmes
    assert all(Path(p).name != "plan.csv" and p.endswith(".csv") for p in paths)


# -- whole, or refused and gone -------------------------------------------
@pytest.mark.parametrize(
    ("content", "says"),
    [
        (lambda whole: b"", "does not begin with ISO-10303-21"),
        (lambda whole: b"PK\x03\x04 a renamed zip", "does not begin with ISO-10303-21"),
        (lambda whole: whole[: len(whole) // 2], "cut short"),
        (lambda whole: re.sub(rb"(?m)^#\d+=IFCFLOWSEGMENT.*\n", b"", whole, count=1), "damaged: it refers to #"),
        (lambda whole: whole[:3000] + bytes(400) + whole[3400:], "damaged: it holds zero bytes"),
    ],
    ids=["empty", "not-ifc", "cut-off", "an-element-lost", "zeroed-block"],
)
@pytest.mark.parametrize("background", ["false", "true"])
def test_a_file_that_is_no_whole_model_is_refused_and_leaves_nothing(
    client, db, project, settings, content, says, background
):
    response = _upload(
        client, project, content(WHOLE.read_bytes()), filename="site.ifc", background=background
    )

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "unprocessable_model"
    assert says in body["message"]
    assert "Upload the complete IFC" in body["message"], "the message must say what to do"
    assert body["detail"] == {"filename": "site.ifc"}
    assert _files(settings) == []
    assert _versions(db) == []


@pytest.mark.parametrize(
    ("programme", "says"),
    [
        (("plan.xlsx", b"PK\x03\x04"), "expected a .csv programme"),
        (("plan.csv", b"zone,planned_install_date\n\xff\xfe\x00,2027\n"), "not a readable CSV"),
    ],
)
def test_an_unreadable_programme_is_refused_before_the_run_and_leaves_nothing(
    client, db, project, settings, programme, says
):
    response = _upload(client, project, WHOLE.read_bytes(), programme=programme)
    assert response.status_code == 422
    assert says in response.json()["message"]
    assert response.json()["detail"] == {"filename": programme[0]}
    assert _files(settings) == []
    assert _versions(db) == []


def test_a_projects_own_names_let_its_rules_apply(client, project):
    """The trap model's gas main is gas only to someone who is told how this project names it."""
    unnamed = _upload(client, project, (GENERATED / "diff_v2.ifc").read_bytes()).json()
    named = _upload(
        client, project, (GENERATED / "diff_v2.ifc").read_bytes(), aliases=ALIASES.read_bytes()
    ).json()

    def idle(body) -> set[str]:
        return {r["rule_id"] for r in body["model_version"]["stats"]["rules_never_applied"]}

    assert "MEP-GAS-LV-400" in idle(unnamed)
    assert "MEP-GAS-LV-400" not in idle(named)
    assert (unnamed["clashes_created"], named["clashes_created"]) == (0, 1), "the tray is too close to the gas main"


@pytest.mark.parametrize(
    ("table", "said"),
    [
        (b"{", "not valid JSON"),
        (b"[]", "expected an 'aliases' array"),
        (b'{"aliases": [{"pattern": "gas"}]}', "needs both"),
        (b'{"aliases": [{"pattern": "(", "system": "gas_main"}]}', "not a regex"),
        (b"\xff\xfe", "cannot be used"),
    ],
)
def test_an_alias_table_that_cannot_be_used_is_refused_and_leaves_nothing(
    client, db, project, settings, table, said
):
    response = _upload(client, project, WHOLE.read_bytes(), aliases=table)
    assert response.status_code == 422, response.text
    assert said in response.json()["message"]
    assert settings.upload_dir not in response.json()["message"], "a server path was shown to the client"
    assert _files(settings) == [] and _versions(db) == []


def test_a_parent_must_be_a_version_of_the_same_project(client, db, project, settings):
    other = Project(name="another project")
    db.add(other)
    db.commit()
    foreign = _upload(client, other, WHOLE.read_bytes()).json()["model_version"]["id"]
    kept = _files(settings)
    for parent in ("no-such-version", foreign):
        refused = _upload(client, project, WHOLE.read_bytes(), parent_id=parent)
        assert (refused.status_code, refused.json()["code"]) == (404, "not_found")
    assert _files(settings) == kept

    first = _upload(client, project, WHOLE.read_bytes()).json()["model_version"]["id"]
    second = _upload(client, project, WHOLE.read_bytes(), parent_id=first)
    assert second.status_code == 201
    assert db.get(ModelVersion, second.json()["model_version"]["id"]).parent_id == first


def test_an_upload_whose_row_cannot_be_written_leaves_no_file(
    client, db, project, settings, monkeypatch
):
    def refuse():
        raise RuntimeError("the database went away")

    monkeypatch.setattr(db, "commit", refuse)
    with pytest.raises(RuntimeError, match="the database went away"):
        _upload(client, project, WHOLE.read_bytes())
    monkeypatch.undo()
    assert _files(settings) == []


# -- a run that fails -----------------------------------------------------
def test_a_model_the_kit_cannot_open_ends_failed_with_the_reason(client, db, project):
    response = _upload(client, project, UNPARSABLE)

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "unprocessable_model"
    assert "Unable to parse IFC SPF header" in body["message"]

    version_id = body["detail"]["model_version_id"]
    seen = client.get(f"/models/{version_id}").json()
    assert seen["status"] == "failed"
    assert seen["stats"]["failure"]["reason"] == body["detail"]["reason"]

    last = history(db, "model_version", version_id)[-1]
    assert (last.from_state, last.to_state) == ("ingesting", "failed")
    assert last.payload == {"reason": body["detail"]["reason"]}


@pytest.mark.parametrize("content", NOTHING_TO_JUDGE.values(), ids=NOTHING_TO_JUDGE.keys())
def test_a_model_with_nothing_to_judge_is_refused_and_never_reads_reviewed(client, db, project, content):
    # Twice: the second run finds the first one's mesh cache.
    for _ in range(2):
        response = _upload(client, project, content, filename="site.ifc")

        assert response.status_code == 422, response.text
        body = response.json()
        assert body["code"] == "unprocessable_model"
        assert "nothing was judged" in body["message"] and "Export it again" in body["message"]
        assert body["detail"]["filename"] == "site.ifc"

        version_id = body["detail"]["model_version_id"]
        seen = client.get(f"/models/{version_id}").json()
        assert (seen["status"], seen["element_count"]) == ("failed", 0)
        assert seen["stats"]["failure"]["reason"] == body["detail"]["reason"]
        assert client.get(f"/models/{version_id}/zones").json() == []


def _first_duct(old: bytes, new: bytes):
    def damage(whole: bytes) -> bytes:
        assert re.search(old, whole)
        return re.sub(old, new, whole, count=1)

    return damage


#: Whole as a text; what is wrong shows only once the library reads it.
DAMAGED_ENTRY = {
    "passed-over-by-the-library": (_first_duct(rb"=IFCFLOWSEGMENT\(", b"=IFCFLOWSEGMEMT("), "cannot be read"),
    "refused-by-the-library": (_first_duct(rb"=IFCFLOWSEGMENT\('", b"=IFCFLOWSEGMENT(?'"), "Syntax error"),
    # Its GlobalId and the comma behind it lost: the owner and the values behind it each move up one place.
    "values-in-the-wrong-place": (
        _first_duct(rb"=IFCFLOWSEGMENT\('[^']*',(#\d+),", rb"=IFCFLOWSEGMENT(\1,"),
        "no text where its GlobalId and name belong",
    ),
}


@pytest.mark.parametrize(("damage", "says"), DAMAGED_ENTRY.values(), ids=DAMAGED_ENTRY.keys())
def test_a_model_with_a_damaged_entry_is_refused_by_the_run(client, db, project, settings, damage, says):
    response = _upload(client, project, damage(WHOLE.read_bytes()), filename="site.ifc")

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "unprocessable_model"
    assert says in body["message"] and "xport" in body["message"], "the message must say what is wrong and what to do"
    assert list(Path(settings.artifacts_dir).rglob("*.partial")) == []
    seen = client.get(f"/models/{body['detail']['model_version_id']}").json()
    assert seen["status"] == "failed"
    assert seen["stats"]["failure"]["reason"] == body["detail"]["reason"]


def test_a_signed_model_is_judged(client, project):
    """A digital signature stands behind the end mark, and the kit looks for the mark in the last 4 KB."""
    signed = WHOLE.read_bytes() + b"SIGNATURE;\n" + b"MIIB" * 2000 + b"\nENDSEC;\n"
    plain, answer = (_upload(client, project, content) for content in (WHOLE.read_bytes(), signed))
    assert answer.status_code == 201, answer.text
    assert answer.json()["model_version"]["element_count"] == plain.json()["model_version"]["element_count"]


def test_a_version_without_a_result_is_compared_with_nothing(client, db, project):
    """It has no clashes, and a clash that is not there reads as a clash somebody resolved."""
    first = _upload(client, project, (GENERATED / "diff_v1.ifc").read_bytes()).json()["model_version"]["id"]
    refused = _upload(client, project, NOTHING_TO_JUDGE["no elements"], parent_id=first).json()
    failed = refused["detail"]["model_version_id"]
    waiting = ModelVersion(project_id=project.id, ifc_sha256="0" * 64, ifc_path=str(WHOLE), status="waiting")
    db.add(waiting)
    db.commit()
    for version_id, status in ((failed, "failed"), (waiting.id, "waiting")):
        for pair in ((version_id, first), (first, version_id)):
            answer = client.get("/models/{}/diff/{}".format(*pair))
            assert (answer.status_code, answer.json()["code"]) == (409, "conflict"), answer.text
            assert answer.json()["detail"] == {"model_version_id": version_id, "status": status}


@pytest.mark.parametrize("damage", [d for d, _ in DAMAGED_ENTRY.values()], ids=DAMAGED_ENTRY.keys())
def test_a_stored_model_that_is_damaged_since_is_not_judged_again(client, db, project, settings, damage):
    """An edit re-opens the model. One taken in before damage was looked for must not be read in part now."""
    body = _upload(client, project, (GENERATED / "diff_v1.ifc").read_bytes()).json()
    version = db.get(ModelVersion, body["model_version"]["id"])
    zones = client.get(f"/models/{version.id}/zones").json()
    zone_id, proposal = [(z["id"], p) for z in zones for p in client.get(f"/zones/{z['id']}/proposals").json()][-1]
    Path(version.ifc_path).write_bytes(damage(Path(version.ifc_path).read_bytes()))

    edited = client.post(
        f"/zones/{zone_id}/review",
        json={
            "decision": "edit",
            "reviewer": "an engineer",
            "edits": [{"proposal_id": proposal["id"], "move_vector": proposal["move_vector"]}],
        },
    )
    assert (edited.status_code, edited.json()["code"]) == (409, "conflict"), edited.text
    assert "xport" in edited.json()["message"], "the message must say what to do"


# -- elements that cannot be judged ---------------------------------------
def _named(model, name: str):
    return next(p for p in model.by_type("IfcElement") if p.Name == name)


@pytest.fixture
def partly_shapeless(tmp_path) -> Path:
    """Ducts and slabs with and without a shape, and wholes with and without judged parts."""
    ducts = ("plain", "no shape", "flat", "twin", "twin of it", "same", "same as it", "nameless")
    boxes = [BoxSpec(name, "IfcFlowSegment", 5.0 * i, 0.0, 0.0, 1.0, 1.0, 1.0) for i, name in enumerate(ducts)]
    boxes += [
        BoxSpec(name, kind, 5.0 * i, 9.0, 0.0, 1.0, 1.0, 1.0)
        for i, (name, kind) in enumerate(
            [("slab", "IfcSlab"), ("lintel", "IfcBeam"), ("block", "IfcBuildingElementProxy"), ("post", "IfcColumn")]
        )
    ]
    path = build(boxes, tmp_path / "shapeless.ifc")
    model = ifcopenshell.open(str(path))
    _named(model, "no shape").Representation = None
    _named(model, "flat").Representation.Representations[0].Items[0].Depth = 0.0
    # Two elements of a real export can share a GlobalId, and a name too; one of each two has a shape.
    twin, same = _named(model, "twin"), _named(model, "same")
    twin.GlobalId, twin.Representation = _named(model, "twin of it").GlobalId, None
    other = _named(model, "same as it")
    same.GlobalId, same.Name, same.Representation = other.GlobalId, other.Name, None
    _named(model, "nameless").Name = None

    def whole(name: str | None, parts, kind: str = "IfcRoof", **attributes):
        made = model.create_entity(kind, Name=name, **attributes) if name else None
        model.create_entity(
            "IfcRelAggregates", GlobalId=ifcopenshell.guid.new(), RelatingObject=made, RelatedObjects=parts
        )
        return made

    # A roof is often no more than its slabs, or than roofs that are, and those are judged.
    inner = whole("roof of a slab", [_named(model, "slab")])
    whole("roof of a roof", [inner], GlobalId=ifcopenshell.guid.new())
    # The kit looks for the lintel and not for the block, so nobody has judged this wall.
    whole("wall of blocks", [_named(model, "lintel"), _named(model, "block")], "IfcWall")
    # This one has a body of its own, and it cannot be built.
    whole("cast wall", [_named(model, "post")], "IfcWall", Representation=_named(model, "flat").Representation)
    # Relations that lost their parts, and what they are parts of.
    whole("roof of nothing", None)
    whole(None, [_named(model, "plain")])
    model.write(str(path))
    return path


def test_every_element_that_could_not_be_judged_is_named(client, project, partly_shapeless, caplog):
    # Twice: the second run finds the first one's mesh cache.
    for _ in range(2):
        caplog.clear()
        response = _upload(client, project, partly_shapeless.read_bytes())
        assert response.status_code == 201, response.text
        version = response.json()["model_version"]
        assert version["element_count"] == 7
        unjudged = version["stats"]["elements_unjudged"]
        assert unjudged["count"] == 7
        assert unjudged["by_type"] == {"IfcFlowSegment": 4, "IfcWall": 2, "IfcRoof": 1}
        assert {e["name"] for e in unjudged["elements"]} == {
            "no shape", "flat", "twin", "same as it", "wall of blocks", "cast wall", "roof of nothing"
        }
        assert all(e["global_id"] for e in unjudged["elements"])
        assert "7 element(s) have no shape that can be judged" in caplog.text


def test_a_long_list_of_unjudged_elements_is_counted_in_full(client, project, partly_shapeless, monkeypatch):
    monkeypatch.setattr("app.agents.coordinator.MAX_UNJUDGED_LISTED", 2)
    unjudged = _upload(client, project, partly_shapeless.read_bytes()).json()["model_version"]["stats"][
        "elements_unjudged"
    ]
    assert (unjudged["count"], sum(unjudged["by_type"].values()), len(unjudged["elements"])) == (7, 7, 2)


def test_uploads_are_checked_one_at_a_time(client, project, monkeypatch):
    """Each check holds the text of a whole model in the API's memory."""
    from concurrent.futures import ThreadPoolExecutor

    from app.api import uploads

    at_once = [0, 0]

    def check(path):
        at_once[0] += 1
        at_once[1] = max(at_once)
        time.sleep(0.05)
        at_once[0] -= 1

    monkeypatch.setattr(uploads, "require_whole_model", check)
    with ThreadPoolExecutor(4) as pool:
        files = [UploadFile(io.BytesIO(WHOLE.read_bytes()), filename="model.ifc") for _ in range(4)]
        stored = list(pool.map(lambda file: uploads.store_upload(Path(get_settings().upload_dir), file), files))
    assert len({s.ifc for s in stored}) == 4
    assert at_once == [0, 1]


def test_a_run_that_fails_at_its_last_step_leaves_no_half_judged_model(
    client, db, project, monkeypatch
):
    from app.agents.coordinator import Coordinator

    def disk_full(self, zone, model):
        raise OSError("no space left on device\nsecond line, for the log only")

    monkeypatch.setattr(Coordinator, "assemble_review_package", disk_full)
    response = _upload(client, project, WHOLE.read_bytes())

    assert response.status_code == 500
    assert response.json()["detail"]["reason"] == "OSError: no space left on device"
    version_id = response.json()["detail"]["model_version_id"]
    assert client.get(f"/models/{version_id}").json()["status"] == "failed"
    assert client.get(f"/models/{version_id}/zones").json() == []
    assert db.execute(select(Zone)).scalars().all() == []


def test_a_finished_run_reads_as_one_path_in_the_ledger(client, db, project):
    version_id = _upload(client, project, WHOLE.read_bytes()).json()["model_version"]["id"]
    path = [
        (e.from_state, e.to_state)
        for e in history(db, "model_version", version_id)
        if e.from_state is not None
    ]
    assert path == [("ingesting", "queued"), ("queued", "reviewed")]


def test_packages_annotated_at_the_same_time_do_not_mix(tmp_path):
    """Several runs finish at once in one deployment; each BCF keeps its own content."""
    from concurrent.futures import ThreadPoolExecutor

    from app.review_package import annotate_bcf

    def package(i: int) -> Path:
        path = tmp_path / str(i) / "issues.bcfzip"
        path.parent.mkdir()
        with zipfile.ZipFile(path, "w") as zf:
            for topic in range(40):
                markup = f"<Markup><Topic><Title>A{i} and B{i}</Title></Topic></Markup>"
                zf.writestr(f"{i}-{topic}/markup.bcf", markup)
        return path

    paths = [package(i) for i in range(12)]
    pairs = [{frozenset((f"A{i}", f"B{i}")): {"verification": "full"}} for i in range(12)]
    with ThreadPoolExecutor(12) as pool:
        list(pool.map(annotate_bcf, paths, pairs))

    for i, path in enumerate(paths):
        assert [p.name for p in path.parent.iterdir()] == ["issues.bcfzip"]
        with zipfile.ZipFile(path) as zf:
            assert {n.split("-")[0] for n in zf.namelist()} == {str(i)}
            assert len(zf.namelist()) == 40
            assert all(b"Verification: full" in zf.read(n) for n in zf.namelist())
