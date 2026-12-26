"""One test per rule, each on geometry where only that rule decides the answer."""

from __future__ import annotations

import json
import math
from pathlib import Path

import ifcopenshell
import ifcopenshell.guid
import pytest

from tests.crafted import crafted_hot_line_graph
from threadforge import generators
from threadforge._paths import FIXTURES_DIR
from threadforge.cascade import CascadeEngine
from threadforge.clash import clash_check
from threadforge.exporters.ifc_in import load_ifc_obstacles
from threadforge.generators import build_work_packages, generate_pcf, regenerate_dirty
from threadforge.graph import TopologyGraph
from threadforge.hydrotest import _pipe_design_temp, build_hydrotest_packs
from threadforge.ingest_dexpi import load_fixture
from threadforge.models import (
    ArtefactKind,
    DesignVolume,
    Discipline,
    FromTo,
    Nozzle,
    Pipeline,
    ScheduleActivity,
    System,
    Tag,
    WorkPackage,
    WPType,
)
from threadforge.mto import build_mto
from threadforge.pcf_reader import (
    PCFComponent,
    PCFDocument,
    PCFEndPoint,
    PCFParseError,
    assert_gasket_flanked_by_flanges,
    structure_problems,
)
from threadforge.routing import (
    _capsule_clearance,
    ensure_routes,
    fitting_stub_xyz,
    get_route,
    has_invented_ends,
    nozzle_point,
    nozzle_xyz_explicit,
    route_astar,
    segment_aabb_distance,
)
from threadforge.schedule_4d import Schedule4D, volumes_adjacent
from threadforge.spooling import is_weldable_joint, segment_length_m
from threadforge.tables import mass_per_m, outside_diameter_mm


def write_box_ifc(path, ifc_class: str, size: tuple[float, float, float]) -> None:
    """One box of that size, a corner at the origin."""
    f = ifcopenshell.file(schema="IFC4")
    unit = f.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Name="METRE")

    def place(x=0.0, y=0.0):
        return f.create_entity(
            "IfcAxis2Placement3D", Location=f.create_entity("IfcCartesianPoint", Coordinates=(x, y, 0.0))
        )

    context = f.create_entity(
        "IfcGeometricRepresentationContext", ContextType="Model", CoordinateSpaceDimension=3,
        Precision=1e-5, WorldCoordinateSystem=place(),
    )
    f.create_entity(
        "IfcProject", GlobalId=ifcopenshell.guid.new(), Name="one box",
        UnitsInContext=f.create_entity("IfcUnitAssignment", Units=[unit]), RepresentationContexts=[context],
    )
    solid = f.create_entity(
        "IfcExtrudedAreaSolid",
        SweptArea=f.create_entity("IfcRectangleProfileDef", ProfileType="AREA", XDim=size[0], YDim=size[1]),
        Position=place(size[0] / 2, size[1] / 2),
        ExtrudedDirection=f.create_entity("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0)),
        Depth=size[2],
    )
    body = f.create_entity(
        "IfcShapeRepresentation", ContextOfItems=context, RepresentationIdentifier="Body",
        RepresentationType="SweptSolid", Items=[solid],
    )
    f.create_entity(
        ifc_class, GlobalId=ifcopenshell.guid.new(), Name="box",
        ObjectPlacement=f.create_entity("IfcLocalPlacement", RelativePlacement=place()),
        Representation=f.create_entity("IfcProductDefinitionShape", Representations=[body]),
    )
    f.write(str(path))


WHEEL = (5.0, 0.0, 3.0)
PIPE_R = outside_diameter_mm('2"') / 2000.0


def _access_clashes(start, end) -> list[dict]:
    g = TopologyGraph()
    g.metadata["access_valves"] = [{"id": "V-1", "line_id": "other", "xyz": WHEEL}]
    line = {
        "line_id": "L",
        "line_number": "L",
        "nominal_bore": '2"',
        "points": [dict(zip("xyz", p, strict=True)) for p in (start, end)],
    }
    return [c for c in clash_check(g, routes=[line])["hard"] if c["category"] == "access"]


@pytest.mark.parametrize(
    ("what", "start", "end", "reach"),
    [
        ("just above the wheel", (0, 0, 3.3), (10, 0, 3.3), 0.3),
        ("level with the wheel, to one side", (0, 0.4, 3.0), (10, 0.4, 3.0), 0.2),
        ("climbing from under it out through the top", (5.2, 0, 0), (5.2, 0, 9), 0.4),
        ("slanting up from below, inside only above the wheel", (4.9, 0, 2.0), (5.5, 0, 4.0), None),
        ("just inside the edge", (0, 0, 3.62), (10, 0, 3.62), 0.6 - 0.62),
    ],
)
def test_a_pipe_in_the_half_sphere_above_a_handwheel_blocks_it(what, start, end, reach):
    clashes = _access_clashes(start, end)
    assert len(clashes) == 1, what
    if reach is not None:
        assert clashes[0]["penetration_m"] == pytest.approx(reach + PIPE_R, abs=1e-6)


@pytest.mark.parametrize(
    ("what", "start", "end"),
    [
        ("below the wheel, closer than its radius", (0, 0, 2.9), (10, 0, 2.9)),
        ("a riser that stops under the wheel", (5, 0, 0), (5, 0, 2.8)),
        ("above, out of reach", (0, 0, 3.64), (10, 0, 3.64)),
        ("to one side, out of reach", (0, 0.64, 3.0), (10, 0.64, 3.0)),
        ("near below, far once above", (5, 0, 2.9), (9, 0, 3.4)),
    ],
)
def test_a_pipe_outside_that_half_sphere_does_not(what, start, end):
    assert _access_clashes(start, end) == [], what


def test_the_router_takes_a_longer_way_to_save_bends():
    low_wall = {"aabbs": [(2, -10, -10, 3, 1.4, 10)]}  # passable from y = 1.5 up
    cheap = route_astar((0, 0, 0), (8, 1, 0), low_wall, bend_penalty=0.0)
    default = route_astar((0, 0, 0), (8, 1, 0), low_wall)
    assert cheap["bends"] > default["bends"] == 2
    assert len(default["points"]) == 4


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_a_plate_thinner_than_the_grid_still_stops_the_router(axis):
    # Half-metre grid, 5 cm plate between two grid planes: no grid point is inside it.
    lo, hi = [-1.6] * 3, [1.6] * 3
    lo[axis], hi[axis] = 1.21, 1.26
    end = [0.0, 0.0, 0.0]
    end[axis] = 3.0
    plate = (*lo, *hi)
    found = route_astar((0, 0, 0), tuple(end), {"aabbs": [plate]}, clearance=0.05)
    assert found["accuracy"] == "astar"
    points = found["points"]
    assert min(segment_aabb_distance(a, b, plate)[0] for a, b in zip(points, points[1:], strict=False)) >= 0.05 - 1e-9
    assert len(points) > 2


def test_insulation_area_is_the_outside_of_the_insulation():
    g = crafted_hot_line_graph(length_m=10.0)
    bare = build_mto(g)["per_line"][0]
    g = crafted_hot_line_graph(length_m=10.0)
    g.pipelines["LINE-HOT-200C"].metadata["insulation"] = "PU"
    g.pipelines["LINE-HOT-200C"].metadata["insulation_mm"] = 50
    lagged = build_mto(g)["per_line"][0]
    od = outside_diameter_mm('6"') / 1000.0
    assert bare["insulation_m2"] == 0
    assert bare["paint_m2"] == pytest.approx(math.pi * od * bare["pipe_m"], rel=1e-3)
    assert lagged["insulation_m2"] == pytest.approx(math.pi * (od + 0.1) * lagged["pipe_m"], rel=1e-3)
    assert lagged["pipe_kg"] == pytest.approx(mass_per_m('6"') * lagged["pipe_m"], rel=1e-3)


def _volume(vid: str, lo: tuple, hi: tuple) -> DesignVolume:
    return DesignVolume(
        id=vid, name=vid, xmin=lo[0], ymin=lo[1], zmin=lo[2], xmax=hi[0], ymax=hi[1], zmax=hi[2]
    )


@pytest.mark.parametrize("axis", [0, 1, 2])
@pytest.mark.parametrize(("gap", "adjacent"), [(0.0, True), (1.9, True), (2.0, True), (2.1, False), (30.0, False)])
def test_volumes_are_neighbours_only_when_near_in_every_direction(axis, gap, adjacent):
    lo, hi = [0.0] * 3, [10.0] * 3
    lo2, hi2 = [0.0] * 3, [10.0] * 3
    lo2[axis], hi2[axis] = 10.0 + gap, 20.0 + gap
    a, b = _volume("A", tuple(lo), tuple(hi)), _volume("B", tuple(lo2), tuple(hi2))
    assert volumes_adjacent(a, b) is adjacent
    assert volumes_adjacent(b, a) is adjacent


@pytest.mark.parametrize(("floor", "soft"), [(11.0, 1), (15.0, 0)])
def test_work_one_floor_up_is_a_soft_conflict_only_when_near(floor, soft):
    g = TopologyGraph()
    g.add_volume(_volume("LOW", (0, 0, 0), (10, 10, 10)))
    g.add_volume(_volume("HIGH", (0, 0, floor), (10, 10, floor + 5)))
    schedule = Schedule4D(g)
    for vid in ("LOW", "HIGH"):
        g.add_work_package(WorkPackage(id=f"WP-{vid}", name=vid, wp_type=WPType.CWP, volume_id=vid))
        schedule.add_activity(
            ScheduleActivity(id=f"A-{vid}", name=vid, wp_id=f"WP-{vid}", start="2027-03-01", finish="2027-03-05")
        )
    assert schedule.co_activity_check()["soft_count"] == soft


def test_a_change_reaches_the_other_packages_of_the_same_volume():
    g = TopologyGraph()
    g.add_tag(Tag(id="T-1", name="T-1", discipline=Discipline.PIP, volume_id="A"))
    g.add_tag(Tag(id="T-LOOSE", name="T-LOOSE", discipline=Discipline.PIP))
    for wid, vid, tags in (("HOLDS-IT", "A", ["T-1"]), ("SAME-VOLUME", "A", []), ("ELSEWHERE", "B", [])):
        g.add_work_package(WorkPackage(id=wid, name=wid, wp_type=WPType.CWP, volume_id=vid, tags=tags))
    g.add_work_package(WorkPackage(id="NO-VOLUME", name="n", wp_type=WPType.CWP, tags=["T-LOOSE"]))
    cascade = CascadeEngine(g)
    cascade.record_change("tag", "T-1")
    assert sorted(cascade.last_dirty.affected_wp_ids) == ["HOLDS-IT", "SAME-VOLUME"]
    cascade.record_change("tag", "T-LOOSE")
    assert cascade.last_dirty.affected_wp_ids == ["NO-VOLUME"]


def test_every_line_gets_a_new_piping_file_after_a_change(tmp_path):
    g = load_fixture("C01V04-VER.EX01.xml")
    result = regenerate_dirty(g, [ArtefactKind.PCF, ArtefactKind.ISOMETRIC], output_dir=tmp_path)
    assert len(result["regenerated"]) == 2 * len(g.pipelines) > 10


def test_work_packages_count_each_tag_line_and_kilo_once():
    g = load_fixture("C01V04-VER.EX01.xml")
    packages = build_work_packages(g)
    iwps = [w for w in packages if w.wp_type == WPType.IWP]
    for cwp in (w for w in packages if w.wp_type == WPType.CWP):
        parts = [w for w in iwps if w.metadata["parent_cwp"] == cwp.id]
        assert sorted(t for w in parts for t in w.tags) == sorted(cwp.tags)
    assert all(len(w.tags) <= 25 for w in iwps)
    held = {t for w in iwps for t in w.tags}
    lines = [p for p in g.pipelines.values() if held.intersection({*p.component_tags, p.from_tag, p.to_tag})]
    metres = {p.id: get_route(g, p.id)["length_m"] for p in lines}
    assert sum(w.metadata["length_m"] for w in iwps) == pytest.approx(sum(metres.values()), abs=0.01 * len(iwps))
    kilos = sum(mass_per_m(p.nominal_bore) * metres[p.id] for p in lines)
    assert sum(w.metadata["weight_kg"] for w in iwps) == pytest.approx(kilos, abs=0.01 * len(iwps))


def test_work_packages_split_by_five_metre_band():
    g = TopologyGraph()
    g.add_volume(_volume("A", (0, 0, 0), (10, 10, 30)))
    for tag, z in (("N-0", 0.0), ("N-4", 4.9), ("N-5", 5.0), ("N-12", 12.0)):
        g.add_tag(Tag(id=tag, name=tag, discipline=Discipline.PIP, volume_id="A"))
        g.add_nozzle(Nozzle(id=tag, tag=tag, equipment_id="E", x=0, y=0, z=z))
    g.add_tag(Tag(id="NO-NOZZLE", name="NO-NOZZLE", discipline=Discipline.PIP, volume_id="A"))
    iwps = [w for w in build_work_packages(g) if w.wp_type == WPType.IWP]
    assert {tuple(w.metadata["elevation_band_m"]): w.tags for w in iwps} == {
        (0.0, 5.0): ["N-0", "N-4"],
        (5.0, 10.0): ["N-5"],
        (10.0, 15.0): ["N-12"],
        (15.0, 20.0): ["NO-NOZZLE"],  # the middle of its 30 m volume
    }


def _pack_graph(points: dict[str, tuple[float, float, float] | None]) -> TopologyGraph:
    g = TopologyGraph()
    for name, xyz in points.items():
        x, y, z = xyz or (None, None, None)
        g.add_nozzle(Nozzle(id=name, tag=name, equipment_id="E", x=x, y=y, z=z))
    for lid, a, b in (("L-1", "N-1", "N-2"), ("L-2", "N-3", "N-4")):
        g.add_pipeline(
            Pipeline(id=lid, line_number=lid, from_tag=a, to_tag=b, nominal_bore='4"', service="W",
                     metadata={"DesignPressure": "10"})
        )
    g.add_system(System(id="SYS-W", name="W", service="W", boundary_tags=["N-1", "N-4"]))
    return g


def test_vents_and_drains_come_from_the_real_route():
    placed = {"N-1": (0, 0, 2), "N-2": (6, 0, 7), "N-3": (0, 9, 1), "N-4": (6, 9, 3)}
    for lift in (0.0, 4.5):
        g = _pack_graph({n: (x, y, z + lift) for n, (x, y, z) in placed.items()})
        (pack,) = build_hydrotest_packs(g)
        assert {v["z"] for v in pack.metadata["vents"]} == {7 + lift}
        assert {d["z"] for d in pack.metadata["drains"]} == {1 + lift}
        assert pack.metadata["elevation_status"] == "routed"
        assert pack.metadata["lines_without_elevation"] == []


def test_a_line_with_no_place_in_space_gives_no_vents_or_drains():
    half = _pack_graph({"N-1": (0, 0, 2), "N-2": (6, 0, 7), "N-3": (0, 9, 50), "N-4": None})
    (pack,) = build_hydrotest_packs(half)
    assert has_invented_ends(half.routes["L-2"])
    assert not has_invented_ends(half.routes["L-1"])
    assert {v["z"] for v in pack.metadata["vents"]} == {7}
    assert pack.metadata["elevation_status"] == "partial"
    assert pack.metadata["lines_without_elevation"] == ["L-2"]

    none = _pack_graph(dict.fromkeys(("N-1", "N-2", "N-3", "N-4")))
    (pack,) = build_hydrotest_packs(none)
    assert pack.metadata["vents"] == pack.metadata["drains"] == []
    assert pack.metadata["elevation_status"] == "unavailable"


def test_a_tee_needs_both_its_ends_placed_or_one_end_stays_invented():
    """One stub and one unknown end is still a line nobody placed."""
    g = load_fixture("C01V04-VER.EX01.xml")
    ensure_routes(g)
    invented = {lid for lid, r in g.routes.items() if has_invented_ends(r)}
    for lid, route in g.routes.items():
        pipe = g.pipelines[lid]
        known = [
            nozzle_xyz_explicit(g, end) is not None or fitting_stub_xyz(g, end) is not None
            for end in (pipe.from_tag, pipe.to_tag)
        ]
        assert (lid in invented) is (not all(known)), (lid, route.get("invented_ends"))


@pytest.mark.parametrize(
    ("temp", "expected"), [(-50, 10.0), (0, 10.0), (25, 12.5), (50, 15.0), (100, 20.0), (400, 20.0), (300, 20.0)]
)
def test_values_between_table_rows_are_interpolated(temp, expected):
    from threadforge.tables import _interp_table

    assert _interp_table({0.0: 10.0, 100.0: 20.0, 300.0: 20.0}, temp) == pytest.approx(expected)
    shifted = {40.0: 10.0, 140.0: 20.0, 340.0: 20.0}
    assert _interp_table(shifted, temp + 40) == pytest.approx(expected)


def test_a_loop_is_only_as_deep_as_the_missing_flexibility():
    from threadforge.flexibility import u_loop_protrusion_m

    # sqrt(D*Y/K) = sqrt(400 * 100 / 100) = 20 m of L - U needed.
    assert u_loop_protrusion_m(400.0, 100.0, 10.0, 10.0, k=100.0) == pytest.approx(10.0)
    assert u_loop_protrusion_m(400.0, 100.0, 22.0, 10.0, k=100.0) == pytest.approx(4.0)
    assert u_loop_protrusion_m(400.0, 100.0, 90.0, 10.0, k=100.0) == 0.5


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_the_router_stays_inside_the_plot_when_it_can(axis):
    # The straight way leaves the design volume; a slightly longer one does not.
    outside = [0.0, 0.0, 0.0]
    outside[axis] = -1.0
    lo, hi = [-0.2] * 3, [20.0] * 3
    volume = _volume("A", tuple(lo), tuple(hi))
    along, across = (axis + 1) % 3, axis
    box_lo, box_hi = [-9.0] * 3, [9.0] * 3
    box_lo[along], box_hi[along] = 2.8, 3.2
    box_lo[across], box_hi[across] = -0.4, 1.4  # same length round either side, but for the volume
    end = [0.0, 0.0, 0.0]
    end[along] = 6.0
    third = 3 - along - across
    box_lo[third], box_hi[third] = -9.0, 30.0
    route = route_astar((0, 0, 0), tuple(end), {"aabbs": [tuple(box_lo)+tuple(box_hi)], "volumes": [volume]})
    assert min(p[across] for p in route["points"]) >= 0.0


def test_reading_a_pcf_keeps_every_field():
    from threadforge.pcf_reader import parse_pcf

    doc = parse_pcf(
        "ISOGEN-FILES ISOGEN.FLS\nUNITS-BORE INCH\nPIPELINE-REFERENCE L-1\n"
        "PIPE\n    END-POINT 0.0 0.0 0.0 6.0\n    END-POINT 1000.0 0.0 0.0\n    ITEM-CODE P1\n"
        "ELBOW\n    END-POINT 1000.0 0.0 0.0 6.0\n    END-POINT 1200.0 200.0 0.0 4.0\n"
        "    CENTRE-POINT 1200.0 0.0 0.0\n    SKEY ELBW\n    ANGLE 9000\n"
        "SUPPORT\n    CO-ORDS 500.0 0.0 0.0\n"
        "MATERIALS\nITEM-CODE P1\n    DESCRIPTION Pipe 6 inch\n"
    )
    pipe, elbow, support = doc.components
    assert [(e.x, e.y, e.z, e.bore) for e in pipe.end_points] == [(0, 0, 0, 6.0), (1000, 0, 0, 6.0)]
    assert pipe.item_code == "P1"
    assert (elbow.centre_point, elbow.skey, elbow.angle, elbow.bore) == ((1200, 0, 0), "ELBW", 9000, 4.0)
    assert support.co_ords == (500, 0, 0)
    assert doc.materials == [("P1", "Pipe 6 inch")]


@pytest.mark.parametrize(
    ("size", "a", "b", "radius"),
    [
        ((1, 2, 9), (0.5, 1, 0), (0.5, 1, 9), 1.0),
        ((9, 2, 1), (0, 1, 0.5), (9, 1, 0.5), 1.0),
        ((2, 9, 1), (1, 0, 0.5), (1, 9, 0.5), 1.0),
    ],
)
def test_a_member_of_an_ifc_becomes_a_capsule_along_its_length(tmp_path, size, a, b, radius):
    path = tmp_path / "one.ifc"
    write_box_ifc(path, "IfcMember", size)
    (tank,) = load_ifc_obstacles(path)["products"]
    assert tank["aabb"] == pytest.approx((0, 0, 0, *size))
    (capsule,) = load_ifc_obstacles(path)["capsules"]
    assert (capsule["a"], capsule["b"], capsule["radius"]) == (pytest.approx(a), pytest.approx(b), pytest.approx(radius))


def test_ifc_steel_and_vessels_are_counted_apart(tmp_path):
    for kind, counts in (("IfcMember", (1, 0)), ("IfcTank", (0, 1))):
        path = tmp_path / f"{kind}.ifc"
        write_box_ifc(path, kind, (1, 1, 1))
        found = load_ifc_obstacles(path)
        assert (found["structure_count"], found["equipment_count"]) == counts


def test_a_flat_drawing_gives_no_elevations():
    """The public P&ID places tees on a sheet with Is3D="no", and nothing else in space."""
    for pack in build_hydrotest_packs(load_fixture("C01V04-VER.EX01.xml")):
        assert pack.metadata["elevation_status"] == "unavailable", pack.id
        assert pack.metadata["vents"] == pack.metadata["drains"] == []
        assert pack.metadata["lines_without_elevation"] == pack.metadata["member_lines"]


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_the_distance_to_another_pipe_counts_every_direction(axis):
    along = (axis + 1) % 3
    a, b, p = [0.0] * 3, [0.0] * 3, [0.0] * 3
    b[along], p[along], p[axis] = 10.0, 4.0, 3.0
    pipe = {"a": tuple(a), "b": tuple(b), "radius": 0.5}
    assert _capsule_clearance(tuple(p), [pipe]) == pytest.approx(2.5)
    p[along] = 14.0  # past the end: 3-4-5
    assert _capsule_clearance(tuple(p), [pipe]) == pytest.approx(4.5)
    assert _capsule_clearance(tuple(p), [pipe], grid=2.0) == pytest.approx(5.0 - 1.2)
    assert _capsule_clearance(tuple(p), [{**pipe, "b": tuple(a)}]) == pytest.approx(math.sqrt(9 + 196) - 0.5)


def test_a_test_pack_stops_at_a_blind_and_says_so():
    g = _pack_graph({"N-1": (0, 0, 2), "N-2": (6, 0, 7), "N-3": (0, 9, 1), "N-4": (6, 9, 3)})
    for tag, name in (("N-1", "N-1"), ("N-2", "N-2"), ("BL-1", "BLIND 1"), ("N-3", "N-3"), ("N-9", "N-9")):
        g.add_tag(Tag(id=tag, name=name, discipline=Discipline.PIP))
    g.systems["SYS-W"].boundary_tags = ["N-1"]
    for a, b in (("N-1", "N-2"), ("N-2", "BL-1"), ("BL-1", "N-9")):
        g.add_from_to(FromTo(id=f"{a}>{b}", from_id=a, to_id=b))
    (pack,) = build_hydrotest_packs(g)
    assert pack.metadata["boundary_stops"] == ["BL-1"]
    assert "BL-1" in pack.tags
    assert "N-9" not in pack.tags


def test_a_job_runs_on_the_file_it_was_given_or_the_built_in_plant(tmp_path, monkeypatch):
    from threadforge.server import _run_job, create_app

    monkeypatch.setenv("TF_DATA", str(tmp_path))
    monkeypatch.delenv("TF_DATABASE_URL", raising=False)
    create_app()  # makes the job registry
    lines = {}
    for job, fixture in (("built-in", None), ("rich", "sample_pid_rich.xml")):
        _run_job(job, str(FIXTURES_DIR / fixture) if fixture else None, None, None)
        quantities = json.loads((tmp_path / "jobs" / job / "qty" / "quantities.json").read_text(encoding="utf-8"))
        lines[job] = len(quantities["rows"])
    assert lines == {"built-in": 3, "rich": 4}


# -- two pipes side by side: steel, insulation, and the space between ------------
def _side_by_side(gap_m: float, insulation: dict[str, float], bores: tuple[str, str], clearance: float):
    """Two parallel lines whose steel is ``gap_m`` apart."""
    g = TopologyGraph()
    centre = (outside_diameter_mm(bores[0]) + outside_diameter_mm(bores[1])) / 2000.0 + gap_m
    routes = []
    for lid, bore, y in (("A", bores[0], 0.0), ("B", bores[1], centre)):
        metadata = {"insulation_mm": insulation[lid]} if lid in insulation else {}
        g.pipelines[lid] = Pipeline(id=lid, line_number=lid, nominal_bore=bore, metadata=metadata)
        routes.append({
            "line_id": lid, "line_number": lid, "nominal_bore": bore,
            "points": [{"x": x, "y": y, "z": 0.0} for x in (0.0, 5.0)],
        })
    return centre, clash_check(g, routes=routes, clearance=clearance)


@pytest.mark.parametrize("bores", [('6"', '6"'), ('2"', '10"'), ('10"', '2"')])
@pytest.mark.parametrize("clearance", [0.025, 0.1])
@pytest.mark.parametrize(
    "insulation", [{}, {"A": 50.0}, {"B": 50.0}, {"A": 50.0, "B": 80.0}, {"A": 80.0, "B": 50.0}, {"A": 0.0, "B": 30.0}],
    ids=["bare", "first insulated", "second insulated", "thin and thick", "thick and thin", "zero and thin"],
)
def test_what_two_neighbouring_pipes_are_told(insulation, clearance, bores):
    lagging = sum(insulation.values()) / 1000.0
    mm = 0.001
    cases = [
        (-0.02, "hard", "pipe_vs_pipe", 0.02),
        (-mm, "hard", "pipe_vs_pipe", mm),
        (lagging + mm, "soft", "pipe_vs_pipe", clearance - mm),
        (lagging + clearance - mm, "soft", "pipe_vs_pipe", mm),
        (lagging + clearance + mm, None, None, None),
    ]
    if lagging:
        cases += [(mm, "hard", "insulation", lagging - mm), (lagging - mm, "hard", "insulation", mm)]
    for gap, kind, category, depth in cases:
        centre, report = _side_by_side(gap, insulation, bores, clearance)
        if kind is None:
            assert report["clashes"] == [], gap
            continue
        (clash,) = report["clashes"]
        assert (clash["kind"], clash["category"]) == (kind, category), gap
        assert clash["distance_m"] == pytest.approx(centre, abs=1e-6)
        assert clash["penetration_m"] == pytest.approx(depth, abs=2e-6)
        assert clash["line_ids"] == ["A", "B"]
        assert (report["hard_count"], report["soft_count"]) == ((1, 0) if kind == "hard" else (0, 1))


# -- a gasket sits between two flanges --------------------------------------------
def _chain(kinds: str) -> PCFDocument:
    return PCFDocument(components=[PCFComponent(kind=k, tag=f"T{i}") for i, k in enumerate(kinds.split())])


@pytest.mark.parametrize(
    "kinds",
    [
        "PIPE FLANGE GASKET FLANGE PIPE",
        "FLANGE GASKET FLANGE",
        "PIPE FLANGE WELD GASKET SUPPORT FLANGE PIPE",  # welds and supports are not parts of the chain
        "FLANGE GASKET FLANGE PIPE FLANGE GASKET FLANGE",
        "PIPE ELBOW PIPE",
    ],
)
def test_a_gasket_between_two_flanges_is_accepted(kinds):
    assert_gasket_flanked_by_flanges(_chain(kinds))


@pytest.mark.parametrize(
    ("kinds", "says"),
    [
        ("GASKET FLANGE PIPE", "edge of chain tag=T0"),
        ("PIPE FLANGE GASKET", "edge of chain tag=T2"),
        ("GASKET", "edge of chain tag=T0"),
        ("SUPPORT GASKET FLANGE", "edge of chain tag=T1"),
        ("FLANGE GASKET WELD", "edge of chain tag=T1"),
        ("PIPE GASKET FLANGE", "prev=PIPE, next=FLANGE"),
        ("FLANGE GASKET PIPE", "prev=FLANGE, next=PIPE"),
        ("PIPE GASKET VALVE", "prev=PIPE, next=VALVE"),
        ("FLANGE GASKET GASKET FLANGE", "prev=FLANGE, next=GASKET"),
        ("FLANGE GASKET FLANGE PIPE GASKET FLANGE", "prev=PIPE, next=FLANGE"),
        ("FLANGE WELD GASKET WELD PIPE FLANGE", "prev=FLANGE, next=PIPE"),
    ],
)
def test_a_gasket_anywhere_else_is_refused(kinds, says):
    with pytest.raises(PCFParseError, match=says):
        assert_gasket_flanked_by_flanges(_chain(kinds))


def test_a_pcf_is_read_back_before_it_is_called_ready(monkeypatch, tmp_path):
    g = load_fixture()
    good = generate_pcf(g, "LINE-120-P-1001", tmp_path)
    assert (good.status, good.payload["structure_problems"]) == ("ready", [])

    # The same file with its second pipe moved 40 mm away.
    text = Path(good.path).read_text(encoding="utf-8")
    ends = [i for i, line in enumerate(text.splitlines()) if "END-POINT" in line]
    lines = text.splitlines()
    parts = lines[ends[2]].split()
    parts[1] = f"{float(parts[1]) + 40.0:.3f}"
    lines[ends[2]] = "    " + " ".join(parts)
    monkeypatch.setattr(generators, "write_pcf_text", lambda *_: "\n".join(lines))
    bad = generate_pcf(g, "LINE-120-P-1001", tmp_path)
    assert bad.status == "degraded"
    assert "gap 40.000 mm" in bad.payload["structure_problems"][0]
    assert "gap 40.000 mm" in bad.message
    assert Path(bad.path).is_file()


def test_structure_problems_lists_every_kind():
    def part(kind, a, b, bores=(150.0, 150.0)):
        ends = [PCFEndPoint(*p, bore) for p, bore in zip((a, b), bores, strict=True)]
        return PCFComponent(kind=kind, tag=kind, end_points=ends)

    sound = [part("PIPE", (0, 0, 0), (100, 0, 0)), part("REDUCER", (100, 0, 0), (200, 0, 0), (150.0, 100.0)),
             part("PIPE", (200, 0, 0), (300, 0, 0), (100.0, 100.0))]
    assert structure_problems(PCFDocument(components=sound)) == []
    broken = [part("PIPE", (0, 0, 0), (100, 0, 0)), part("GASKET", (103, 0, 0), (103, 0, 0)),
              part("PIPE", (103, 0, 0), (200, 0, 0), (100.0, 100.0))]
    text = " | ".join(structure_problems(PCFDocument(components=broken)))
    for expected in ("gap 3.000 mm", "zero-length GASKET", "not flanked", "bore jump 150.0"):
        assert expected in text


# -- which joints are welded, and how long an elbow is ----------------------------
def test_only_metal_to_metal_joints_are_welded():
    kinds = ("PIPE", "ELBOW", "TEE", "REDUCER", "FLANGE", "GASKET", "VALVE")
    welded = {(a, b) for a in kinds for b in kinds if is_weldable_joint(a, b)}
    metal = ("PIPE", "ELBOW", "TEE", "REDUCER")
    assert welded == {(a, b) for a in (*metal, "FLANGE") for b in (*metal, "FLANGE")} - {("FLANGE", "FLANGE")}


@pytest.mark.parametrize(("angle", "degrees"), [(None, 90), (9000, 90), (4500, 45), (3000, 30)])
def test_an_elbow_is_as_long_as_its_arc(angle, degrees):
    elbow = {"kind": "ELBOW", "a": (0, 0, 0), "b": (1, 1, 0), "centre": (0.3, 0, 0), "angle": angle}
    # The centre point is the corner of the centrelines: radius * tan(half the turn) from the end.
    radius = 0.3 / math.tan(math.radians(degrees) / 2)
    assert segment_length_m(elbow) == pytest.approx(math.radians(degrees) * radius)
    assert segment_length_m({**elbow, "r": 0.5}) == pytest.approx(math.radians(degrees) * 0.5)


# -- where a line starts -----------------------------------------------------------
@pytest.mark.parametrize(
    ("branch", "point"),
    [
        ({"xyz": [1, 2, 3]}, (1.0, 2.0, 3.0)),
        ({"xyz": [1, 2]}, (1.0, 2.0, 5.0)),  # a flat sheet gives no height
        ({"xyz": [1, 2, None]}, (1.0, 2.0, 5.0)),
        ({"xyz": [1]}, None),
        ({"stubs": [{"role": "run"}, {"role": "branch", "xyz": [4, 5, 6]}]}, (4.0, 5.0, 6.0)),
        ({"stubs": [{"role": "run", "xyz": [7, 8, 9]}]}, (7.0, 8.0, 9.0)),
        ({"xyz": [1, 2, 3], "stubs": [{"role": "branch", "xyz": [4, 5, 6]}]}, (1.0, 2.0, 3.0)),
        ({"stubs": []}, None),
    ],
)
def test_a_branch_starts_at_its_tee(branch, point):
    g = TopologyGraph()
    g.branches["T"] = branch
    assert fitting_stub_xyz(g, "T") == point
    assert fitting_stub_xyz(g, "elsewhere") is None and fitting_stub_xyz(g, None) is None


@pytest.mark.parametrize("missing", ["x", "y", "z"])
def test_a_nozzle_with_a_coordinate_missing_is_not_placed(missing):
    at = {"x": 1.0, "y": 0.0, "z": 3.0}
    g = TopologyGraph()
    g.nozzles["N"] = Nozzle(id="N", equipment_id="E", tag="N", **at)
    g.nozzles["M"] = Nozzle(id="M", equipment_id="E", tag="M", **{**at, missing: None})
    for resolve in (nozzle_xyz_explicit, nozzle_point):
        assert resolve(g, "N") == (1.0, 0.0, 3.0)
        assert resolve(g, "M") is None


@pytest.mark.parametrize(
    ("generics", "celsius"),
    [
        ({"UpperLimitDesignTemperature": "180", "DesignTemperature": "150"}, 180.0),
        ({"UpperLimitDesignTemperature": "", "DesignTemperature": "150"}, 150.0),
        ({"DesignTemperature": "n/a"}, None),
        ({}, None),
    ],
)
def test_a_line_takes_its_design_temperature_from_the_vessel_it_leaves(generics, celsius):
    g = TopologyGraph()
    g.tags["V-1"] = Tag(id="V-1", name="V-1", type="equipment", metadata={"generics": generics})
    g.tags["P-1"] = Tag(id="P-1", name="P-1", type="equipment", metadata={"generics": {"DesignTemperature": "60"}})
    line = Pipeline(id="L", line_number="L", nominal_bore='4"', from_tag="V-1", to_tag="P-1")
    # The far end only counts when the near one says nothing.
    assert _pipe_design_temp(g, line) == (60.0 if celsius is None else celsius)
    g.nozzles["N1"] = Nozzle(id="N1", equipment_id="V-1", tag="N1")
    line.from_tag, line.to_tag = "N1", None
    assert _pipe_design_temp(g, line) == celsius
    for own in (90, 0, "-20"):  # freezing is a design temperature like any other
        line.metadata["design_temp_c"] = own
        assert _pipe_design_temp(g, line) == float(own)
