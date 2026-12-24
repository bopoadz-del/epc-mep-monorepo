"""B10: IFC-in structure/equipment → AABB/capsule; 4 lines clear obstacles."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.crafted import four_line_ifc_graph, pipe_and_box_hits
from threadforge.exporters.ifc_in import (
    attach_ifc_obstacles,
    load_ifc_obstacles,
    public_rack_path,
)
from threadforge.routing import generate_routes_astar

pytest.importorskip("ifcopenshell")

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("suffix", [".nwd", ".nwc", ".rvt", ".DWG", ".dgn"])
def test_walled_cad_returns_empty(caplog, suffix):
    import logging

    dummy = ROOT / "tests" / f"no_such{suffix}"
    logging.getLogger("threadforge.ifc_in").disabled = False
    with caplog.at_level(logging.WARNING, logger="threadforge.ifc_in"):
        obs = load_ifc_obstacles(dummy)
    assert obs["wall"] == "cad_reader"
    assert obs["aabbs"] == []
    assert any(
        "WALL" in r.message and suffix.lstrip(".").upper() in r.message and "Export" in r.message
        for r in caplog.records
    )


def test_ifc_in_reads_structure_and_equipment():
    path = public_rack_path()
    obs = load_ifc_obstacles(path)
    assert obs["wall"] is None
    assert obs["structure_count"] >= 7
    assert obs["equipment_count"] >= 1
    assert len(obs["aabbs"]) == len(obs["products"])
    assert len(obs["capsules"]) == len(obs["products"])
    kinds = {p["ifc_class"] for p in obs["products"]}
    assert "IfcColumn" in kinds
    assert "IfcBeam" in kinds
    assert "IfcTank" in kinds
    # Bounding-box transform must be computed (non-zero extent)
    for box in obs["aabbs"]:
        assert box[3] > box[0] and box[5] > box[2]


def test_a_model_cut_short_is_an_error_not_a_smaller_set_of_obstacles(tmp_path):
    from eng_common.ifc import IncompleteModel

    whole = public_rack_path().read_bytes()
    cut = tmp_path / "rack.ifc"
    cut.write_bytes(whole[: len(whole) * 9 // 10])
    with pytest.raises(IncompleteModel, match="cut short"):
        load_ifc_obstacles(cut)


@pytest.mark.parametrize(
    ("sound", "damage"), [(b"=IFCCOLUMN(", b"=IFCCOLUMM("), (b",$,'COL-SW'", b"$,'COL-SW'")], ids=["type", "comma"]
)
def test_a_damaged_model_is_an_error_not_a_smaller_set_of_obstacles(tmp_path, sound, damage):
    """Either way the library reads the file without an error, and one column fewer is in the way of the pipes."""
    from eng_common.ifc import IncompleteModel

    damaged = tmp_path / "rack.ifc"
    damaged.write_bytes(public_rack_path().read_bytes().replace(sound, damage, 1))
    with pytest.raises(IncompleteModel, match="damaged"):
        load_ifc_obstacles(damaged)


def test_four_lines_zero_ifc_penetration():
    path = public_rack_path()
    obs = load_ifc_obstacles(path)
    g = four_line_ifc_graph()
    attach_ifc_obstacles(g, path)
    art = generate_routes_astar(g, grid=0.5)
    routes = art.payload["routes"]
    assert len(routes) == 4
    assert all(r.get("accuracy") == "astar" for r in routes)
    hits = pipe_and_box_hits(routes, obs["aabbs"])
    assert hits == 0, (hits, [(r["line_id"], r["points"]) for r in routes])
