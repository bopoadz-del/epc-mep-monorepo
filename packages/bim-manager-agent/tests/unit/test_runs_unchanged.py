"""What a whole run decides today, held against what it decided when last checked.

The other tests say what is right. This one says that nothing else moved: every
zone, clash, proposal, monitor answer, ledger line, change set and BCF topic for
every trap model, and for a small plant room with a programme, through the API.

After an intended change, look at the difference and record it with
``MEPJ_RECORD=1 pytest tests/unit/test_runs_unchanged.py -n0``.
"""
from __future__ import annotations

import io
import json
import os
import re
import zipfile
from pathlib import Path

import pytest

from app.config import get_settings
from app.models import Base
from tests.conftest import ALIASES, GENERATED
from tests.fixtures.build_fixtures import BoxSpec, build

RECORDED = Path(__file__).resolve().parents[1] / "recorded"
TRAPS = ("arbitration", "boundary", "connected", "gravity", "rebase", "unsourced")

PLANT_ROOM = [
    BoxSpec("concrete slab SL-01", "IfcSlab", 9.0, 3.0, 0.0, 18.0, 6.0, 0.2),
    BoxSpec("steel beam BM-01", "IfcBeam", 3.0, 3.0, 2.7, 0.2, 6.0, 0.3),
    BoxSpec("ventilation duct D-1", "IfcFlowSegment", 3.0, 2.0, 2.6, 4.0, 0.5, 0.3),
    BoxSpec("electric cable tray T-1", "IfcFlowSegment", 3.5, 2.3, 2.5, 0.3, 4.0, 0.1),
    BoxSpec("vuilwater afvoer F-1", "IfcFlowSegment", 2.2, 2.1, 2.4, 0.15, 5.0, 0.15),
    BoxSpec("gas main G-1", "IfcFlowSegment", 9.0, 2.0, 2.0, 4.0, 0.1, 0.1),
    BoxSpec("electric cable tray T-2", "IfcFlowSegment", 9.0, 2.2, 2.05, 4.0, 0.2, 0.1),
    BoxSpec("ventilation duct D-2", "IfcFlowSegment", 9.4, 2.6, 1.9, 0.4, 3.0, 0.4),
    BoxSpec("ventilation duct D-3", "IfcFlowSegment", 15.0, 2.0, 2.6, 4.0, 0.5, 0.3),
    BoxSpec("electric cable tray T-3", "IfcFlowSegment", 15.5, 2.1, 2.7, 0.3, 4.0, 0.1),
    BoxSpec("vuilwater afvoer F-2", "IfcFlowSegment", 14.5, 2.0, 2.45, 0.15, 5.0, 0.16),
]
PROGRAMME = b"zone,planned_install_date\nelectrical_lv,2027-03-01\nduct,2027-05-01\ngas,2027-01-10\n"


def _stable(value) -> list[str]:
    text = json.dumps(value, indent=1, sort_keys=True, default=str)
    text = re.sub(r"\b[0-9a-f]{64}\b", "<sha>", text)
    text = re.sub(r"\b[0-9a-f]{32}\b|\b[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", "<id>", text)
    text = re.sub(r"\b[0-9a-f]{12}\b", "<id>", text)
    text = re.sub(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?(\+00:00|Z)?", "<time>", text)
    text = re.sub(r"\"/[^\"\n]*/", '"<dir>/', text)
    text = re.sub(r"-?\d+\.\d{6,}(e-?\d+)?", lambda m: f"{round(float(m[0]), 4) + 0.0:.4f}", text)
    return text.splitlines()


def _everything_decided(client, db, project, model: Path, programme: bytes | None) -> dict[str, list[str]]:
    files = {
        "ifc": (model.name, model.read_bytes(), "application/octet-stream"),
        "aliases": (ALIASES.name, ALIASES.read_bytes(), "application/json"),
    }
    if programme:
        files["programme"] = ("plan.csv", programme, "text/csv")
    answer = client.post(f"/projects/{project.id}/models", files=files)
    assert answer.status_code == 201, answer.text
    version = answer.json()["model_version"]["id"]
    zones = client.get(f"/models/{version}/zones").json()
    out = {"upload": answer.json(), "zones": zones}
    for zone in zones:
        key, zid = zone["zone_key"], zone["id"]
        for part in ("clashes", "proposals"):
            out[f"{key} {part}"] = client.get(f"/zones/{zid}/{part}").json()
        change_set = client.get(f"/zones/{zid}/change_set.json")
        out[f"{key} change set"] = [change_set.status_code, change_set.json()]
        bcf = client.get(f"/zones/{zid}/bcf.zip")
        if bcf.status_code == 200:
            with zipfile.ZipFile(io.BytesIO(bcf.content)) as z:
                out[f"{key} bcf"] = sorted(_stable(z.read(n).decode("utf-8")) for n in z.namelist())
    for i, zone in enumerate(zones):
        for n, body in enumerate(_reviews(client, zone["id"], i)):
            out[f"{zone['zone_key']} review {n}"] = client.post(f"/zones/{zone['id']}/review", json=body).json()
    out.update(_tables(db))
    return {name: _stable(value) for name, value in out.items()}


def _reviews(client, zone_id: str, i: int):
    """What an engineer might do with a zone: edit its moves, then turn it down or take it."""
    by = {"reviewer": "an engineer", "notes": "seen on site"}
    moves = [p for p in client.get(f"/zones/{zone_id}/proposals").json() if p["verdict"].startswith("verified")]
    for move in moves[:1]:
        yield {**by, "decision": "edit", "edits": [{"proposal_id": move["id"], "move_vector": move["move_vector"]}]}
    for move in moves[1:2]:
        yield {**by, "decision": "edit", "edits": [{"proposal_id": move["id"], "move_vector": [0, 0, 60]}]}
    if i % 2:
        yield {**by, "decision": "reject"}
        return
    checks = sorted({c for p in client.get(f"/zones/{zone_id}/proposals").json() for c in p["unprovable_checks"]})
    yield {**by, "decision": "approve", "acknowledge_unprovable": checks[1:]}
    yield {**by, "decision": "approve", "acknowledge_unprovable": checks}


def _tables(db) -> dict:
    out = {}
    db.expire_all()
    for table in Base.metadata.sorted_tables:
        if table.name not in ("api_key", "project"):
            rows = [dict(r._mapping) for r in db.execute(table.select())]
            out[f"table {table.name}"] = sorted("\n".join(_stable(r)).split("\n") for r in rows)
    return {name: _stable(value) for name, value in out.items()}


def _hold(name: str, decided: dict[str, list[str]]) -> None:
    path = RECORDED / f"{name}.json"
    if os.environ.get("MEPJ_RECORD"):
        path.write_text(json.dumps(decided, indent=0) + "\n", encoding="utf-8")
    recorded = json.loads(path.read_text(encoding="utf-8"))
    assert set(decided) == set(recorded)
    for part, lines in recorded.items():
        assert decided[part] == lines, part


@pytest.mark.parametrize("name", [*TRAPS, "plant_room"])
def test_a_run_still_decides_the_same(name, settings, client, db, project, tmp_path, monkeypatch):
    if name == "plant_room":
        monkeypatch.setenv("MEPJ_MAX_ELEMENTS_PER_ZONE", "4")  # three bays, three zones
        get_settings.cache_clear()
        model, programme = build(PLANT_ROOM, tmp_path / "plant_room.ifc"), PROGRAMME
    else:
        model, programme = GENERATED / f"{name}_trap.ifc", None
    decided = _everything_decided(client, db, project, model, programme)
    _hold(name, decided)


def test_a_second_version_is_still_compared_the_same(client, db, project):
    versions = []
    for model in (GENERATED / "diff_v1.ifc", GENERATED / "diff_v2.ifc"):
        files = {"ifc": (model.name, model.read_bytes()), "aliases": (ALIASES.name, ALIASES.read_bytes())}
        versions.append(client.post(f"/projects/{project.id}/models", files=files).json()["model_version"]["id"])
    first, second = versions
    out = {
        "forward": client.get(f"/models/{second}/diff/{first}").json(),
        "backward": client.get(f"/models/{first}/diff/{second}").json(),
        **_tables(db),
    }
    _hold("two_versions", {name: _stable(value) for name, value in out.items()})
