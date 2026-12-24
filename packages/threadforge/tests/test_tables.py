"""D7: public engineering tables with hand-computed checks."""

from __future__ import annotations

import pytest

from eng_common.pipe_sizes import outside_diameter_mm
from tests.crafted import crafted_hot_line_graph
from threadforge.generators import build_test_packs, generate_quantities, write_pcf_text
from threadforge.ingest_dexpi import load_fixture
from threadforge.models import Tag
from threadforge.mto import build_mto
from threadforge.pcf_reader import parse_pcf
from threadforge.routing import route_pipeline, supports_by_span
from threadforge.tables import (
    flange_bolts,
    flange_thickness_m,
    long_radius_elbow_m,
    mass_per_m,
    next_smaller_bore,
    reducer_face_to_face_m,
    support_span_m,
    valve_face_to_face_m,
    wall_basis,
    wall_thickness_mm,
)


def test_six_inch_sch40_weight_within_1pct():
    # Hand check: OD=168.3 mm, t=7.11 mm → ID=154.08 mm
    # area = π/4*(0.1683²-0.15408²)=0.003599 m²; ×7850 ≈ 28.25 kg/m
    kg = mass_per_m('6"', "40")
    assert abs(kg - 28.26) / 28.26 <= 0.01


def test_od_and_wall_b36():
    assert abs(outside_diameter_mm('6"') - 168.3) < 0.05
    assert abs(wall_thickness_mm('6"', "40") - 7.11) < 0.05


def test_lr_elbow_b16_9():
    # 6" → 1.5*6*0.0254 = 0.2286 m
    assert abs(long_radius_elbow_m('6"') - 0.2286) < 1e-6


def test_quantities_include_weight():
    g = load_fixture("sample_pid_rich.xml")
    art = generate_quantities(g)
    for row in art.payload["rows"]:
        assert "weight_kg" in row
        assert row["mass_kg_per_m"] > 0
        assert "bolts" in row
        assert "gaskets" in row
        assert "surface_m2" in row


def test_supports_use_span_and_bends():
    g = load_fixture("sample_pid.xml")
    pipe = g.pipelines["LINE-120-P-1001"]
    r = route_pipeline(g, pipe)
    pts = [(p["x"], p["y"], p["z"]) for p in r["points"]]
    supports = supports_by_span(pts, pipe.nominal_bore)
    span = support_span_m(pipe.nominal_bore)
    assert [s["station_m"] for s in supports if s["type"] == "interval"] == [
        pytest.approx(span * n, abs=1e-3) for n in range(1, int(r["length_m"] / span) + 1)
    ]
    assert [s["xyz"] for s in supports if s["type"] == "near_nozzle"] == [list(pts[0]), list(pts[-1])]
    assert [s["xyz"] for s in supports if s["type"] == "near_bend"] == [list(p) for p in pts[1:-1]]


def test_test_pack_missing_design_pressure():
    g = load_fixture("sample_pid.xml")
    packs = build_test_packs(g)
    assert packs
    assert any(p.metadata.get("test_pressure_status") == "missing_design_pressure" for p in packs)


def _by_size(sizes: str, values: list) -> list[tuple[str, object]]:
    return list(zip(sizes.split(), values, strict=True))


@pytest.mark.parametrize(
    ("schedule", "walls"),
    [
        ("40", _by_size("1/2 1 1-1/2 2 2-1/2 3 4 5 6 8 10 12 16 20 24",
                        [2.77, 3.38, 3.68, 3.91, 5.16, 5.49, 6.02, 6.55, 7.11, 8.18, 9.27, 10.31, 12.70, 15.09, 17.48])),
        ("80", _by_size("1/2 1 2 4 6 8 10 12 24", [3.73, 4.55, 5.54, 8.56, 10.97, 12.70, 15.09, 17.48, 30.96])),
        ("160", _by_size("1 2 4 6 8 12", [6.35, 8.74, 13.49, 18.26, 23.01, 33.32])),
        ("STD", _by_size("4 10 12 24", [6.02, 9.27, 9.53, 9.53])),
        ("XS", _by_size("4 8 10 24", [8.56, 12.70, 12.70, 12.70])),
        ("10S", _by_size("1 4 6 12", [2.77, 3.05, 3.40, 4.57])),
    ],
)
def test_wall_thickness_b36_10m(schedule, walls):
    for size, wall in walls:
        assert wall_thickness_mm(f'{size}"', schedule) == wall, size
        assert wall_basis(f'{size}"', schedule) == "table"


def test_a_schedule_is_read_however_it_is_written():
    assert {wall_thickness_mm('6"', s) for s in ("80", "Sch 80", "SCH80", "Schedule 80", "sch. 80")} == {10.97}
    assert wall_thickness_mm('12"', "40S") == wall_thickness_mm('12"', "STD") == 9.53
    assert wall_thickness_mm('12"', "80S") == wall_thickness_mm('12"', "XS") == 12.70
    assert wall_thickness_mm('6"', "") == 7.11


def test_a_wall_that_is_not_tabulated_is_an_estimate_and_says_so():
    for size, schedule in (('6"', "17"), ('48"', "40"), ('7"', "40")):
        assert wall_basis(size, schedule) == "estimated"
        assert wall_thickness_mm(size, schedule) == pytest.approx(0.04 * outside_diameter_mm(size))


@pytest.mark.parametrize(
    ("bore", "schedule", "kg_m"),
    # Mass per metre as ASME B36.10M prints it.
    [('2"', "40", 5.44), ('4"', "40", 16.08), ('8"', "40", 42.55), ('10"', "40", 60.29), ('12"', "40", 79.71),
     ('6"', "80", 42.56), ('2-1/2"', "40", 8.63), ('16"', "STD", 93.27), ("DN500", "40", 183.43)],
)
def test_mass_per_metre_is_the_one_in_the_standard(bore, schedule, kg_m):
    assert mass_per_m(bore, schedule) == pytest.approx(kg_m, rel=0.002)


@pytest.mark.parametrize(
    ("flange_class", "rows"),
    [
        (150, _by_size("1/2 2 3 4 6 8 10 12 16 24",
                       [(4, 0.5), (4, 0.625), (4, 0.625), (8, 0.625), (8, 0.75), (8, 0.75), (12, 0.875), (12, 0.875),
                        (16, 1.0), (20, 1.25)])),
        (300, _by_size("1 2 3 4 6 8 10 24",
                       [(4, 0.625), (8, 0.625), (8, 0.75), (8, 0.75), (12, 0.75), (12, 0.875), (16, 1.0), (24, 1.5)])),
        (400, _by_size("2 4 6 10", [(8, 0.625), (8, 0.875), (12, 0.875), (16, 1.125)])),
        (600, _by_size("2 4 6 8 12", [(8, 0.625), (8, 0.875), (12, 1.0), (12, 1.125), (20, 1.25)])),
    ],
)
def test_flange_bolting_b16_5(flange_class, rows):
    for size, bolting in rows:
        assert flange_bolts(f'{size}"', flange_class) == bolting, size


def test_bolting_that_is_not_tabulated_is_left_open():
    assert flange_bolts('6"', 900) is None
    assert flange_bolts('7"', 150) is None
    assert flange_bolts('30"', 150) is None


def test_support_spacing_mss_sp_58():
    spans = _by_size("1/2 1 1-1/2 2 3 4 6 8 10 12 16 24", [2.1, 2.1, 2.7, 3.0, 3.7, 4.3, 5.2, 5.8, 6.7, 7.0, 8.2, 9.8])
    for size, metres in spans:
        assert support_span_m(f'{size}"') == metres, size


@pytest.mark.parametrize(
    ("bore", "flange_mm", "reducer_mm", "valve_mm"),
    [('2"', 19.1, 76, 178), ('3"', 23.9, 89, 203), ('4"', 23.9, 102, 229), ('6"', 25.4, 140, 267),
     ('8"', 28.4, 152, 292), ('10"', 30.2, 178, 330), ('12"', 31.8, 203, 356), ('16"', 36.6, 356, 406),
     ('24"', 47.8, 508, 508)],
)
def test_lengths_of_the_parts_in_a_line(bore, flange_mm, reducer_mm, valve_mm):
    """ASME B16.5 flange thickness, B16.9 reducer length by its large end, B16.10 gate valve."""
    assert flange_thickness_m(bore) * 1000 == pytest.approx(flange_mm)
    assert reducer_face_to_face_m(bore, next_smaller_bore(bore)) * 1000 == pytest.approx(reducer_mm)
    assert reducer_face_to_face_m('1"', bore) * 1000 == pytest.approx(reducer_mm)
    assert valve_face_to_face_m(bore) * 1000 == pytest.approx(valve_mm)


def test_the_next_smaller_bore_is_written_like_the_lines_own():
    steps = {'6"': '4"', '3"': '2"', '2"': '1.5"', "DN150": "DN100", "DN80": "DN50", "DN50": "DN40", '24"': '20"'}
    assert {bore: next_smaller_bore(bore) for bore in steps} == steps


# -- the take-offs say what their figures rest on ----------------------------
@pytest.fixture
def flanged_line():
    """10 m of 6 inch with one lone flange tag, and one gasket with its mate: two joints."""
    g = crafted_hot_line_graph(length_m=10.0)
    pipe = g.pipelines["LINE-HOT-200C"]
    for tag_id, kind in (("F-1", "FLANGE"), ("F-2", "FLANGE"), ("G-1", "GASKET")):
        g.tags[tag_id] = Tag(id=tag_id, name=tag_id, type="component", engineering={"component_class": kind})
        pipe.component_tags.append(tag_id)
    return g, pipe


@pytest.mark.parametrize(
    ("line", "flange_class", "basis", "bolts", "bolt_dia"),
    [
        ({}, 150, "assumed", 16, 0.75),
        ({"flange_class": "300"}, 300, "declared", 24, 0.75),
        # 60 bar at 200 C: Class 400 carries 58.4, Class 600 carries 87.6.
        ({"design_pressure_barg": 60.0}, 600, "inferred", 24, 1.0),
        ({"design_pressure_barg": 12.0}, 150, "inferred", 16, 0.75),
        ({"flange_class": 900}, 900, "declared", None, None),
    ],
)
def test_bolts_are_those_of_the_lines_own_class(flanged_line, line, flange_class, basis, bolts, bolt_dia):
    g, pipe = flanged_line
    pipe.metadata.update(line)
    (row,) = generate_quantities(g).payload["rows"]
    assert (row["flange_class"], row["flange_class_basis"]) == (flange_class, basis)
    assert (row["bolts"], row["bolt_dia_in"], row["gaskets"]) == (bolts, bolt_dia, 2)
    mto = build_mto(g)
    (listed,) = mto["per_line"]
    assert (listed["flanges"], listed["gaskets"], listed["bolts"]) == (4, 2, bolts or 0)
    assert (listed["flange_class"], listed["flange_class_basis"]) == (flange_class, basis)
    open_items = [] if bolts else [{"line_id": pipe.id, "joints": 2, "flange_class": 900}]
    assert mto["bolts_not_listed"] == open_items
    drawn = parse_pcf(write_pcf_text(g, pipe.id)).components
    assert [sum(c.kind == k for c in drawn) for k in ("FLANGE", "GASKET")] == [4, 2]


@pytest.mark.parametrize(
    ("bore", "schedule", "bore_basis", "wall"),
    [('6"', "40", "standard", "table"), ('7"', "40", "nearest", "estimated"), (None, "40", "assumed", "table"),
     ('6"', "17", "standard", "estimated")],
)
def test_a_take_off_marks_a_size_it_had_to_guess(bore, schedule, bore_basis, wall):
    g = crafted_hot_line_graph(length_m=10.0)
    pipe = g.pipelines["LINE-HOT-200C"]
    pipe.nominal_bore = bore
    pipe.metadata["schedule"] = schedule
    (row,) = generate_quantities(g).payload["rows"]
    (listed,) = build_mto(g)["per_line"]
    for found in (row, listed):
        assert (found["bore_basis"], found["wall_basis"]) == (bore_basis, wall)
