"""The rules that decide a route: gravity fall, priority between lines, clearance."""

from __future__ import annotations

import itertools
import math
from itertools import pairwise

import pytest

from tests.crafted import three_service_rack_graph
from threadforge.clash import capsule_aabb, clash_check
from threadforge.graph import TopologyGraph
from threadforge.models import Equipment, Nozzle, Pipeline
from threadforge.routing import (
    generate_routes_astar,
    measure_route,
    route_astar,
    route_pipeline_astar,
    segment_aabb_distance,
    segment_distance,
)


def _graph(*lines, equipment=()) -> TopologyGraph:
    """Lines as (id, service, bore, start, end); equipment as (id, nozzle position)."""
    g = TopologyGraph()
    for lid, service, bore, start, end in lines:
        ends = []
        for side, xyz in (("A", start), ("B", end)):
            eq, nz = f"{lid}-{side}", f"{lid}-{side}-N"
            g.equipment[eq] = Equipment(id=eq, tag=eq, nozzles=[nz])
            g.nozzles[nz] = Nozzle(id=nz, tag="N", equipment_id=eq, x=xyz[0], y=xyz[1], z=xyz[2])
            ends.append(nz)
        g.pipelines[lid] = Pipeline(
            id=lid, line_number=lid, from_tag=ends[0], to_tag=ends[1], nominal_bore=bore, service=service
        )
    for eq, xyz in equipment:
        g.equipment[eq] = Equipment(id=eq, tag=eq, nozzles=[f"{eq}-N"])
        g.nozzles[f"{eq}-N"] = Nozzle(id=f"{eq}-N", tag="N", equipment_id=eq, x=xyz[0], y=xyz[1], z=xyz[2])
    return g


def _zs(route) -> list[float]:
    return [p["z"] if isinstance(p, dict) else p[2] for p in route["points"]]


def _rises(zs) -> bool:
    return any(b > a + 1e-9 for a, b in pairwise(zs))


# --- gravity drains -------------------------------------------------------

# A wide, low wall down to the ground: the short way past it is over the top.
WALL = (4.0, -6.0, 0.0, 5.0, 6.0, 6.2)


@pytest.mark.parametrize("fall", [0.0, 1.0, 2.5])
def test_a_drain_goes_round_a_wall_that_a_pressure_line_goes_over(fall):
    start, end = (0.0, 0.0, 5.0), (9.0, 0.0, 5.0 - fall)
    obstacles = {"aabbs": [WALL], "capsules": [], "volumes": []}
    pressure = route_astar(start, end, obstacles=obstacles)
    drain = route_astar(start, end, obstacles=obstacles, drain_monotonic=True)
    assert pressure["accuracy"] == drain["accuracy"] == "astar"
    assert _rises(_zs(pressure)), "the wall must make climbing the cheaper way"
    assert not _rises(_zs(drain))
    assert max(abs(p[1]) for p in drain["points"]) > 6.0


@pytest.mark.parametrize("service", ["DRAIN", "SEWER", "VENT", "drain"])
@pytest.mark.parametrize("uphill", [False, True])
@pytest.mark.parametrize("ends", [(5.2, 3.3), (4.8, 3.2)])  # the grid rounds them inwards, then outwards
def test_every_gravity_service_falls_all_the_way_whichever_end_is_drawn_first(service, uphill, ends):
    high, low = (0.0, 0.0, ends[0]), (9.0, 0.0, ends[1])
    start, end = (low, high) if uphill else (high, low)
    g = _graph(("L", service, '3"', start, end))
    g.metadata["ifc_obstacles"] = {"aabbs": [WALL]}
    route = route_pipeline_astar(g, g.pipelines["L"])
    assert route["accuracy"] == "astar"
    zs = _zs(route)
    assert (zs[0], zs[-1]) == (start[2], end[2])
    assert not _rises(zs[::-1] if uphill else zs)
    assert route["drains_monotonic"] is True


def test_a_drain_forced_through_a_low_rack_tier_is_reported_as_not_falling():
    g = three_service_rack_graph()
    generate_routes_astar(g)
    drain = g.routes["L-RACK-D"]
    assert _rises(_zs(drain)) and _rises(_zs(drain)[::-1])
    assert drain["drains_monotonic"] is False
    assert g.routes["L-RACK-P"]["drains_monotonic"] is None


# --- which line gets the space --------------------------------------------


def _length(route) -> float:
    return route["length_m"]


@pytest.mark.parametrize(
    ("first", "second", "winner"),
    [
        (("PROCESS", '8"'), ("PROCESS", '2"'), "A"),
        (("PROCESS", '2"'), ("PROCESS", '8"'), "B"),
        (("DRAIN", '8"'), ("PROCESS", '2"'), "B"),
        (("PROCESS", '2"'), ("DRAIN", '8"'), "A"),
        (("SEWER", '4"'), ("DRAIN", '6"'), "B"),
    ],
)
def test_the_larger_pressure_line_keeps_the_straight_way_and_the_other_goes_round(first, second, winner):
    # The two straight ways cross at one point, so only one line can have it.
    g = _graph(
        ("A", *first, (0.0, 5.0, 5.0), (10.0, 5.0, 5.0)),
        ("B", *second, (5.0, 0.0, 5.0), (5.0, 10.0, 5.0)),
    )
    generate_routes_astar(g)
    loser = "B" if winner == "A" else "A"
    assert _length(g.routes[winner]) == pytest.approx(10.0)
    assert _length(g.routes[loser]) > 10.5


# --- clearance to equipment -----------------------------------------------


def _brute(a, b, box, n=20000) -> float:
    best = math.inf
    for i in range(n + 1):
        p = [a[k] + i / n * (b[k] - a[k]) for k in range(3)]
        best = min(best, math.dist(p, [min(max(p[k], box[k]), box[k + 3]) for k in range(3)]))
    return best


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ((-5.0, 3.0, 0.5), (5.0, 3.0, 0.5)),  # passes beside a face
        ((-5.0, 3.0, 4.0), (5.0, 3.0, 4.0)),  # passes an edge
        ((3.0, 3.0, 3.0), (7.0, 9.0, 4.0)),  # nearest at its own end
        ((-4.0, 2.5, -3.0), (6.0, 1.7, 5.0)),  # skew, nearest part-way along
        ((-300.0, 0.4, 0.4), (500.0, 0.4, 0.4)),  # long, straight through a small box
        ((2.0, 2.0, 2.0), (2.0, 2.0, 2.0)),  # a point
    ],
)
def test_segment_to_box_distance_is_exact(a, b):
    box = (0.0, 0.0, 0.0, 1.0, 1.0, 1.0)
    distance, nearest = segment_aabb_distance(a, b, box)
    assert distance == pytest.approx(_brute(a, b, box), abs=1e-3)
    clamped = [min(max(nearest[k], box[k]), box[k + 3]) for k in range(3)]
    assert math.dist(nearest, clamped) == pytest.approx(distance)


def test_a_long_pipe_through_a_thin_member_is_a_hard_clash():
    hit = capsule_aabb((-93.0, 0.0, 0.0), (107.0, 0.0, 0.0), 0.05, (0.0, -1.0, -1.0, 0.2, 1.0, 1.0))
    assert hit["hard"] and hit["distance"] == 0.0


@pytest.mark.parametrize("bore", ['2"', '12"'])
def test_a_route_keeps_its_clearance_from_equipment_it_does_not_serve(bore):
    g = _graph(("L", "PROCESS", bore, (0.0, 0.0, 5.0), (10.0, 0.0, 5.0)), equipment=[("V", (5.0, 0.3, 5.0))])
    route = route_pipeline_astar(g, g.pipelines["L"], clearance=0.05)
    assert route["accuracy"] == "astar"
    assert route["length_m"] > 10.0
    assert route["clearance_ok"] is True and route["collides_equipment"] is False
    points = [(p["x"], p["y"], p["z"]) for p in route["points"]]
    od_m = {'2"': 0.0603, '12"': 0.3239}[bore]
    body = (4.4, -0.3, 4.4, 5.6, 0.9, 5.6)
    gap = min(segment_aabb_distance(a, b, body)[0] for a, b in pairwise(points)) - od_m / 2
    assert gap >= 0.05
    assert route["equipment_clearance_mm"] == pytest.approx(gap * 1000.0, abs=0.1)
    # The nearest way past leaves 200 mm to the pipe's centre: room for a 2" line only.
    assert (min(p[1] for p in points) == -0.5) is (bore == '2"')


def test_measurements_are_taken_from_the_route_and_not_assumed():
    box = (4.0, -1.0, 4.0, 6.0, 1.0, 6.0)
    od_m = 0.1143
    through = measure_route([(0.0, 0.0, 5.0), (10.0, 0.0, 5.0)], '4"', [box], 0.05, False)
    assert through["collides_equipment"] is True and through["clearance_ok"] is False
    assert through["equipment_clearance_mm"] == pytest.approx(-od_m / 2 * 1000, abs=0.1)
    tight = measure_route([(0.0, 1.08, 5.0), (10.0, 1.08, 5.0)], '4"', [box], 0.05, False)
    assert tight["collides_equipment"] is False and tight["clearance_ok"] is False
    assert tight["equipment_clearance_mm"] == pytest.approx((0.08 - od_m / 2) * 1000, abs=0.1)
    alone = measure_route([(0.0, 0.0, 5.0), (10.0, 0.0, 5.0)], '4"', [], 0.05, False)
    assert alone["clearance_ok"] is True and alone["equipment_clearance_mm"] is None


@pytest.mark.parametrize(
    ("zs", "falls"),
    [((5.0, 5.0, 4.0), True), ((3.0, 4.0, 4.0), True), ((5.0, 4.0, 5.0), False), ((4.0, 5.0, 4.0), False)],
)
def test_a_drain_with_a_pocket_or_a_hump_is_not_monotonic(zs, falls):
    points = [(float(i), 0.0, z) for i, z in enumerate(zs)]
    assert measure_route(points, '3"', [], 0.05, True)["drains_monotonic"] is falls


def test_a_blocked_line_falls_back_and_says_what_it_hits():
    # The nozzle is boxed in on every side, so the search fails and the plain
    # orthogonal route goes through the wall.
    shell = [
        (3.0, -2.0, 3.0, 3.6, 2.0, 7.0), (-2.0, -2.0, 3.0, -1.4, 2.0, 7.0),
        (-2.0, 1.4, 3.0, 3.6, 2.0, 7.0), (-2.0, -2.0, 3.0, 3.6, -1.4, 7.0),
        (-2.0, -2.0, 6.4, 3.6, 2.0, 7.0), (-2.0, -2.0, 3.0, 3.6, 2.0, 3.6),
    ]
    g = _graph(("L", "PROCESS", '4"', (0.0, 0.0, 5.0), (10.0, 0.0, 5.0)))
    g.metadata["ifc_obstacles"] = {"aabbs": shell}
    route = route_pipeline_astar(g, g.pipelines["L"])
    assert route["accuracy"] == "manhattan_fallback"
    assert route["collides_equipment"] is True and route["clearance_ok"] is False


def test_priority_does_not_depend_on_the_order_lines_were_read():
    specs = [
        ("BIG", "PROCESS", '10"', (0.0, 5.0, 5.0), (10.0, 5.0, 5.0)),
        ("MID", "PROCESS", '4"', (5.0, 0.0, 5.0), (5.0, 10.0, 5.0)),
        ("DRN", "DRAIN", '12"', (0.0, 0.0, 5.0), (0.0, 10.0, 5.0)),
    ]
    for order in itertools.permutations(specs):
        art = generate_routes_astar(_graph(*order))
        assert [r["line_id"] for r in art.payload["routes"]] == ["BIG", "MID", "DRN"]


# --- nozzles that are not on the grid ---------------------------------------


def _slants(route) -> list:
    """The legs that run along more than one axis."""
    points = [(p["x"], p["y"], p["z"]) for p in route["points"]]
    return [(a, b) for a, b in pairwise(points) if sum(abs(q - p) > 1e-9 for p, q in zip(a, b, strict=True)) != 1]


@pytest.mark.parametrize("service", ["PROCESS", "DRAIN"])
@pytest.mark.parametrize(
    ("start", "end"),
    [
        ((0.3, 0.2, 5.1), (6.2, 4.1, 5.0)),  # both off the grid on every axis
        ((0.0, 0.0, 5.2), (9.0, 0.0, 5.0)),  # one grid line is nearest to both heights
        ((0.0, 0.0, 5.0), (9.0, 0.0, 5.2)),
        ((0.25, 0.75, 5.24), (0.74, 0.26, 4.76)),  # one cell apart
        ((-0.3, -6.2, 5.1), (-7.1, 3.33, 3.3)),
        ((4.0, 1.0, 5.0), (4.1, 1.0, 5.0)),  # nothing but a short step
    ],
)
def test_a_route_leaves_and_reaches_a_nozzle_squarely_wherever_it_sits(service, start, end):
    g = _graph(("L", service, '6"', start, end))
    route = route_pipeline_astar(g, g.pipelines["L"])
    points = [(p["x"], p["y"], p["z"]) for p in route["points"]]
    assert route["accuracy"] == "astar"
    assert (points[0], points[-1]) == (start, end)
    assert _slants(route) == []
    # Nothing in the way, so no leg goes back on another.
    assert route["length_m"] == pytest.approx(sum(abs(a - b) for a, b in zip(start, end, strict=True)), abs=1e-3)
    assert route["bends"] == len(points) - 2


def test_ends_a_few_millimetres_out_of_line_are_joined_without_a_step():
    points = route_astar((0.0, 0.0, 5.0), (9.0, 0.003, 5.0))["points"]
    assert points == [(0.0, 0.0, 5.0), (9.0, 0.003, 5.0)]
    (corner,) = route_astar((0.0, 0.0, 5.0), (9.0, 4.0, 5.002))["points"][1:-1]
    assert corner[2] == 5.0
    assert len(route_astar((0.0, 0.0, 5.0), (9.0, 0.004, 5.0))["points"]) > 2


def test_an_off_grid_line_is_kept_clear_of_equipment_where_it_really_runs():
    # The nearest grid line, y = 0, is clear of the box. The nozzles' own line is not.
    box = (4.0, 0.2, 4.0, 5.0, 1.0, 6.0)
    route = route_astar((0.0, 0.24, 5.0), (9.0, 0.24, 5.0), obstacles={"aabbs": [box]}, clearance=0.05)
    assert route["accuracy"] == "astar" and len(route["points"]) > 2
    assert min(segment_aabb_distance(a, b, box)[0] for a, b in pairwise(route["points"])) >= 0.05


@pytest.mark.parametrize(
    ("bore", "height", "other"),
    [
        ('8"', 5.0, '4"'),  # the line on x = 0.63 lies between the two next to it, and is on neither
        ('8"', 5.2, '8"'),  # as near, and not at the same height: the pipes touch, their centrelines do not
        ('12"', 5.25, '12"'),
    ],
)
def test_an_off_grid_line_does_not_run_through_a_pipe_between_two_grid_lines(bore, height, other):
    g = _graph(
        ("A", "PROCESS", bore, (0.63, -10.0, height), (0.63, 10.0, height)),
        ("B", "PROCESS", other, (5.0, 0.0, 5.0), (0.26, 3.0, 5.0)),
    )
    generate_routes_astar(g)
    assert [r["accuracy"] for r in g.routes.values()] == ["astar", "astar"]
    assert clash_check(g)["hard_count"] == 0


def test_a_large_branch_can_leave_the_large_header_it_starts_on():
    header = {"a": (0.0, 0.0, 5.0), "b": (20.0, 0.0, 5.0), "radius": 0.33}
    obstacles = {"aabbs": [], "capsules": [header], "volumes": []}
    route = route_astar((10.0, 0.0, 5.0), (10.0, 6.0, 5.0), obstacles=obstacles, clearance=0.25)
    assert (route["accuracy"], route["points"]) == ("astar", [(10.0, 0.0, 5.0), (10.0, 6.0, 5.0)])
    # The same the other way round, and nowhere else: past the tee it keeps its distance.
    assert route_astar((10.0, 6.0, 5.0), (10.0, 0.0, 5.0), obstacles=obstacles, clearance=0.25)["accuracy"] == "astar"
    past = route_astar((-2.0, 0.6, 5.0), (22.0, 0.55, 5.0), obstacles=obstacles, clearance=0.25)["points"]
    assert min(segment_distance(a, b, header["a"], header["b"])[0] for a, b in pairwise(past)) >= 0.55
