"""B12: MSS SP-58 kinematic support types, pinned on the rich fixture."""

from __future__ import annotations

import pytest

from threadforge.ingest_dexpi import load_fixture
from threadforge.routing import generate_routes_astar
from threadforge.supports_mss import MSS_TYPE, SPRING_VERTICAL_M, support_types_kinematic, type_counts
from threadforge.tables import support_span_m


def test_mss_types_cited():
    assert MSS_TYPE["anchor"] == "Type 40"
    assert MSS_TYPE["guide"] == "Type 42"
    assert MSS_TYPE["shoe"] == "Type 1"
    assert MSS_TYPE["spring_hanger"] == "Type 51"
    from threadforge import supports_mss as M

    assert "MSS SP-58" in (M.__doc__ or "")


def test_anchor_guide_shoe_spring_rules():
    # 20 m horizontal 6" insulated → anchors + shoes + guides
    pts = [(0.0, 0.0, 5.0), (20.0, 0.0, 5.0)]
    ins = support_types_kinematic(pts, '6"', insulated=True)
    counts = type_counts(ins)
    assert counts["anchor"] == 2
    assert counts["shoe"] >= 1
    assert counts["guide"] >= 1
    assert counts["spring_hanger"] == 0
    bare = support_types_kinematic(pts, '6"', insulated=False)
    assert type_counts(bare)["shoe"] == 0
    # 7 m riser
    riser = [(0.0, 0.0, 0.0), (0.0, 0.0, 7.0)]
    spr = support_types_kinematic(riser, '4"', insulated=False)
    assert type_counts(spr)["spring_hanger"] >= 1
    assert abs(7.0) > SPRING_VERTICAL_M
    assert all(s["mss_sp58"] in MSS_TYPE.values() for s in ins + spr)


def test_rich_supports_mss_pinned():
    g = load_fixture("sample_pid_rich.xml")
    generate_routes_astar(g)
    pinned = {
        lid: type_counts(g.routes[lid]["supports_mss"])
        for lid in g.pipelines
    }
    for lid, c in pinned.items():
        assert c["anchor"] == 2, (lid, c)
        assert all(s.get("standard") == "MSS SP-58" for s in g.routes[lid]["supports_mss"])
    # Measured on sample_pid_rich A* polylines + MSS SP-58 span table.
    # P-1002 has a 6.5 m riser (z 1.5→8.0) → Type 51 spring hanger.
    expected = {
        "LINE-200-P-1001": {"anchor": 2, "guide": 1, "shoe": 0, "spring_hanger": 0},
        "LINE-200-P-1002": {"anchor": 2, "guide": 5, "shoe": 0, "spring_hanger": 1},
        "LINE-210-G-2001": {"anchor": 2, "guide": 2, "shoe": 0, "spring_hanger": 0},
        "LINE-200-D-1010": {"anchor": 2, "guide": 2, "shoe": 0, "spring_hanger": 0},
    }
    assert pinned == expected


@pytest.mark.parametrize("insulated", [True, False])
def test_supports_stand_one_span_apart_along_the_line(insulated):
    """The line runs well above grade and turns, so height and corners both have to be followed."""
    span = support_span_m('6"')
    corner = 3.5 * span
    pts = [(0.0, 0.0, 10.0), (corner, 0.0, 10.0), (corner, 4 * span, 10.0)]
    placed = [s for s in support_types_kinematic(pts, '6"', insulated=insulated) if s["type"] != "anchor"]
    along = [(n * span, 0.0, 10.0) if n * span <= corner else (corner, n * span - corner, 10.0) for n in range(8)]
    expected = [("guide", n) for n in (2, 4, 6)]
    if insulated:
        expected = sorted([*expected, *(("shoe", n) for n in range(1, 8))], key=lambda e: (e[1], e[0] == "guide"))
    assert [(s["type"], s["station_m"]) for s in placed] == [
        (kind, pytest.approx(n * span, abs=1e-3)) for kind, n in expected
    ]
    for support, (_, n) in zip(placed, expected, strict=True):
        assert support["xyz"] == pytest.approx(along[n])
