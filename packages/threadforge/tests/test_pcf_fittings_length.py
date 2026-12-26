"""E4: non-zero PCF fittings from B16 tables."""

from __future__ import annotations

import math

import pytest

from tests.crafted import _crafted
from threadforge.generators import write_pcf_text
from threadforge.ingest_dexpi import load_fixture
from threadforge.pcf_reader import (
    assert_contiguous,
    assert_gasket_flanked_by_flanges,
    assert_no_zero_length,
    parse_pcf,
    structure_problems,
    total_centreline_length_mm,
)
from threadforge.routing import ensure_routes, get_route
from threadforge.tables import (
    flange_thickness_m,
    gasket_thickness_m,
    long_radius_elbow_m,
    reducer_face_to_face_m,
    valve_face_to_face_m,
)


def test_b16_tables_cited_positive():
    assert flange_thickness_m('6"') > 0.02
    assert gasket_thickness_m() == 0.003
    assert reducer_face_to_face_m('6"', '4"') > 0.1
    assert valve_face_to_face_m('4"') > 0.2
    # docstrings cite standards
    assert "B16.5" in (flange_thickness_m.__doc__ or "")
    assert "B16.9" in (reducer_face_to_face_m.__doc__ or "")
    assert "B16.10" in (valve_face_to_face_m.__doc__ or "")


def test_pcf_fittings_non_zero_reducer_flange_gasket_valve():
    g = load_fixture()
    ensure_routes(g)
    # Line with flange/gasket/reducer
    lid = "LINE-120-P-1001"
    route = get_route(g, lid)
    route_len_m = float(route["length_m"])
    text = write_pcf_text(g, lid)
    doc = parse_pcf(text)
    assert_contiguous(doc, tol_mm=2.0)
    assert_no_zero_length(doc)
    assert_gasket_flanked_by_flanges(doc)

    flanges = [c for c in doc.components if c.kind == "FLANGE"]
    gaskets = [c for c in doc.components if c.kind == "GASKET"]
    reducers = [c for c in doc.components if c.kind == "REDUCER"]
    assert gaskets, "expected gasket"
    assert len(flanges) >= 2 and len(flanges) % 2 == 0
    assert reducers, "expected reducer"
    for red in reducers:
        assert len(red.end_points) >= 2
        b0, b1 = red.end_points[0].bore, red.end_points[1].bore
        assert b0 is not None and b1 is not None
        assert abs(b0 - b1) > 1.0, "reducer bores must differ"

    total_m = total_centreline_length_mm(doc) / 1000.0
    # Fitting spans consume pipe centreline — total should stay within ±0.5% of route
    assert abs(total_m - route_len_m) / max(route_len_m, 1e-6) <= 0.005, (
        f"total {total_m} vs route {route_len_m}"
    )

    # Valve line
    lid_v = "LINE-120-P-1002"
    text_v = write_pcf_text(g, lid_v)
    doc_v = parse_pcf(text_v)
    assert_no_zero_length(doc_v)
    valves = [c for c in doc_v.components if c.kind == "VALVE"]
    assert valves and valves[0].length_mm() > 50.0


def test_pcf_six_inch_flange_uses_25_4():
    from threadforge.tables import flange_thickness_m
    assert abs(flange_thickness_m('6"') * 1000 - 25.4) < 1e-9


@pytest.mark.parametrize("start", [(0.0, 0.0, 0.0), (4.0, -7.0, 12.0)])
@pytest.mark.parametrize("run", [(0.0, 0.0, 10.0), (10.0, 0.0, 0.0), (0.0, -10.0, 0.0), (0.0, 0.0, -10.0)])
@pytest.mark.parametrize("station", [2.5, 6.0])
def test_a_fitting_sits_where_the_drawing_says_whichever_way_the_line_runs(start, run, station):
    end = tuple(a + d for a, d in zip(start, run, strict=True))
    g = _crafted("L", "L", [start, end], '6"')
    tag = g.tags["L-T"]
    tag.engineering.component_class = "VALVE-GATE"
    tag.engineering.station_m = station
    doc = parse_pcf(write_pcf_text(g, "L"))
    assert_contiguous(doc, tol_mm=1.0)
    (valve,) = [c for c in doc.components if c.kind == "VALVE"]
    a, b = (e.as_tuple() for e in valve.end_points[:2])
    middle = [(p + q) / 2 for p, q in zip(a, b, strict=True)]
    assert middle == pytest.approx([1000 * (s + d * station / 10) for s, d in zip(start, run, strict=True)], abs=1)


@pytest.mark.parametrize("turn", [90.0, 45.0, 30.0, 8.13, 120.0])
def test_an_elbow_is_written_with_the_angle_the_line_turns_by(turn):
    corner, u = (20.0, 0.0, 5.0), (math.cos(math.radians(turn)), math.sin(math.radians(turn)))
    g = _crafted("L", "L", [(0.0, 0.0, 5.0), corner, (20.0 + 20.0 * u[0], 20.0 * u[1], 5.0)], '6"')
    text = write_pcf_text(g, "L")
    doc = parse_pcf(text)
    assert_contiguous(doc, tol_mm=1.0)
    (elbow,) = [c for c in doc.components if c.kind == "ELBOW"]
    assert elbow.angle == round(turn * 100)
    radius = long_radius_elbow_m('6"') * 1000
    tangent = radius * math.tan(math.radians(turn) / 2)
    # The end points say the same as the angle: both a tangent away from the corner.
    for point in elbow.end_points[:2]:
        assert math.dist(point.as_tuple(), elbow.centre_point) == pytest.approx(tangent, abs=1)
    assert elbow.length_mm() == pytest.approx(radius * math.radians(turn), abs=3)
    elbow.angle = None  # a file may leave it out
    assert elbow.length_mm() == pytest.approx(radius * math.radians(turn), abs=3)
    assert "TIGHTER" not in text
    # What the shop cuts and bends: two straights short of the corner by a tangent each, and the arc.
    spools = g.routes["L"]["spools"]["spools"]
    assert sum(s["length_m"] for s in spools) * 1000 == pytest.approx(
        40000 - 2 * tangent + radius * math.radians(turn), abs=1
    )


def test_a_line_that_goes_straight_on_has_no_elbow():
    g = _crafted("L", "L", [(0.0, 0.0, 5.0), (3.0, 4.0, 5.0), (6.0, 8.0, 5.0)], '6"')
    assert "ELBOW" not in write_pcf_text(g, "L")


def test_corners_too_close_for_long_radius_elbows_are_said_to_be():
    g = _crafted("L", "L", [(0.0, 0.0, 5.0), (5.0, 0.0, 5.0), (5.0, 0.2, 5.0), (9.0, 0.2, 5.0)], '6"')
    text = write_pcf_text(g, "L")
    assert "ATTRIBUTE8               ELBOWS TIGHTER THAN LONG RADIUS 2" in text
    assert_contiguous(parse_pcf(text), tol_mm=1.0)


def test_an_elbow_may_take_the_whole_of_a_leg_that_ends_the_line():
    # 8": R = 305 mm fits in the last 0.5 m, where no other elbow needs any of it.
    g = _crafted("L", "L", [(0.0, 0.0, 5.0), (6.0, 0.0, 5.0), (6.0, 0.0, 5.5)], '8"')
    text = write_pcf_text(g, "L")
    assert "TIGHTER" not in text
    (elbow,) = [c for c in parse_pcf(text).components if c.kind == "ELBOW"]
    assert [p.as_tuple() for p in elbow.end_points[:2]] == [(5695, 0, 5000), (6000, 0, 5305)]


def test_two_elbows_that_fill_the_leg_between_them_have_no_pipe_there():
    radius = long_radius_elbow_m('6"')
    legs = [(0.0, 0.0, 5.0), (5.0, 0.0, 5.0), (5.0, 2 * radius, 5.0), (9.0, 2 * radius, 5.0)]
    for points, tight in ((legs, False), ([legs[0], legs[1], (5.0, 0.005, 5.0), (9.0, 0.005, 5.0)], True)):
        text = write_pcf_text(_crafted("L", "L", points, '6"'), "L")
        doc = parse_pcf(text)
        assert structure_problems(doc) == []
        assert [c.kind for c in doc.components if c.kind in ("PIPE", "ELBOW")] == ["PIPE", "ELBOW", "ELBOW", "PIPE"]
        assert ("TIGHTER THAN LONG RADIUS 2" in text) is tight
