"""ASME B31.3 319.4.1 flexibility screen, against figures worked out by hand."""

from __future__ import annotations

import math

import pytest

from tests.crafted import crafted_hot_line_graph
from threadforge.flexibility import (
    STATUS_NEEDS,
    STATUS_NO_TEMP,
    STATUS_PASS,
    screen_graph,
    screen_line,
)
from threadforge.ingest_dexpi import load_fixture
from threadforge.routing import generate_routes_astar
from threadforge.tables import flexibility_limit_k1, table_c1_epsilon_mm_per_m

# An L: 8 m along x, 6 m along y. Developed length L = 14, anchors U = 10 apart, L - U = 4.
ELL = [(0.0, 0.0, 0.0), (8.0, 0.0, 0.0), (8.0, 6.0, 0.0)]
# Out 3 m, across 12 m, up 4 m: L = 19, U = 13, L - U = 6.
SPACE_BEND = [(1.0, 2.0, 3.0), (4.0, 2.0, 3.0), (4.0, 14.0, 3.0), (4.0, 14.0, 7.0)]


@pytest.mark.parametrize(
    ("celsius", "k1"),
    [
        # 208 000 x 1.5 x 137.9 / 203 400: hot and cold allowable stress are the same.
        (21.0, 211.528), (100.0, 211.528), (204.0, 211.528),
        # 208 000 x (1.25 x 137.9 + 0.25 x 119.3) / 203 400
        (316.0, 206.773),
    ],
)
def test_the_limit_is_about_two_hundred_for_carbon_steel(celsius, k1):
    assert flexibility_limit_k1(celsius) == pytest.approx(k1, abs=0.001)


@pytest.mark.parametrize(
    ("celsius", "mm_per_m"), [(21.0, 0.0), (93.0, 0.86), (149.0, 1.50), (204.0, 2.16), (176.5, 1.83), (260.0, 2.88)]
)
def test_expansion_per_metre_is_read_from_table_c1(celsius, mm_per_m):
    assert table_c1_epsilon_mm_per_m(celsius) == pytest.approx(mm_per_m, abs=1e-9)


@pytest.mark.parametrize(
    ("points", "bore", "celsius", "d", "length", "anchors", "y", "ratio", "status"),
    [
        # Y = 2.16 x 10; 168.3 x 21.6 / 4^2
        (ELL, '6"', 204.0, 168.3, 14.0, 10.0, 21.6, 227.205, STATUS_NEEDS),
        # Y = 1.50 x 10; 168.3 x 15 / 16
        (ELL, '6"', 149.0, 168.3, 14.0, 10.0, 15.0, 157.78125, STATUS_PASS),
        # Y = 2.16 x 10; 114.3 x 21.6 / 16
        (ELL, "DN100", 204.0, 114.3, 14.0, 10.0, 21.6, 154.305, STATUS_PASS),
        # Y = 2.16 x 13; 273.0 x 28.08 / 36
        (SPACE_BEND, '10"', 204.0, 273.0, 19.0, 13.0, 28.08, 212.94, STATUS_NEEDS),
        # Y = 2.16 x 13; 219.1 x 28.08 / 36
        (SPACE_BEND, '8"', 204.0, 219.1, 19.0, 13.0, 28.08, 170.898, STATUS_PASS),
    ],
)
def test_a_line_is_screened_with_its_own_figures(points, bore, celsius, d, length, anchors, y, ratio, status):
    screen = screen_line(points, bore, celsius)
    assert (screen["D_mm"], screen["L_m"], screen["U_m"]) == (d, length, anchors)
    assert screen["Y_mm"] == pytest.approx(y, abs=1e-4)
    assert screen["ratio"] == pytest.approx(ratio, rel=1e-9)
    assert screen["K1"] == 211.53
    assert screen["status"] == status
    assert (screen["u_loop"] is None) is (status == STATUS_PASS)


@pytest.mark.parametrize(
    ("points", "protrusion"),
    [
        # sqrt(168.3 x 21.6 / 211.528) = 4.14551; the bend already gives 4, so half a metre is enough.
        (ELL, 0.5),
        # Straight, 10 m: nothing given, so (4.14551 - 0) / 2.
        ([(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)], 2.0728),
        # An L of 9 and sqrt(19): U is 10 again, L - U = 3.35890; (4.14551 - 3.35890) / 2 is under half a metre.
        ([(0.0, 0.0, 0.0), (9.0, 0.0, 0.0), (9.0, math.sqrt(19.0), 0.0)], 0.5),
        # An L of 9.9 and sqrt(1.99): L - U = 1.31067; (4.14551 - 1.31067) / 2.
        ([(0.0, 0.0, 0.0), (9.9, 0.0, 0.0), (9.9, math.sqrt(1.99), 0.0)], 1.4174),
    ],
)
def test_the_loop_offered_is_the_smallest_that_passes(points, protrusion):
    screen = screen_line(points, '6"', 204.0)
    loop = screen["u_loop"]
    assert loop["protrusion_m"] == pytest.approx(protrusion, abs=2e-4)
    assert loop["extra_length_m"] == pytest.approx(2 * loop["protrusion_m"], abs=2e-4)
    assert loop["proposed_L_m"] == pytest.approx(screen["L_m"] + loop["extra_length_m"], abs=2e-4)
    slack = screen["L_m"] - screen["U_m"] + loop["extra_length_m"]
    assert loop["proposed_ratio"] == pytest.approx(168.3 * 21.6 / slack**2, rel=1e-3)
    assert loop["proposed_ratio"] <= flexibility_limit_k1(204.0) * (1 + 1e-9)


def test_a_straight_hot_line_always_needs_a_look():
    screen = screen_graph(crafted_hot_line_graph(200.0, 10.0))["LINE-HOT-200C"]
    assert (screen["status"], screen["ratio"]) == (STATUS_NEEDS, "inf")
    assert screen["design_temp_c"] == 200.0
    # 1.50 + 51/55 x 0.66 = 2.112 mm/m over 10 m
    assert screen["Y_mm"] == pytest.approx(21.12, abs=1e-3)
    assert "319.4.1" in screen["citation"] and "C-1" in screen["citation"]
    assert "319.4.1" in screen["u_loop"]["formula"]


def test_a_line_with_no_design_temperature_is_not_judged():
    screen = screen_line(ELL, '6"', None)
    assert (screen["status"], screen["ratio"], screen["Y_mm"], screen["u_loop"]) == (STATUS_NO_TEMP, None, None, None)
    g = load_fixture("sample_pid_rich.xml")
    generate_routes_astar(g)
    screens = screen_graph(g)
    assert set(screens) == set(g.pipelines)
    assert {s["status"] for s in screens.values()} == {STATUS_NO_TEMP}
    assert {r["flex_screen"]["status"] for r in g.routes.values()} == {STATUS_NO_TEMP}
