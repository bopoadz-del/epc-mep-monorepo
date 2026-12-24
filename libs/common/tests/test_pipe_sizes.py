"""eng_common.pipe_sizes: bore designations, OD (ASME B36.10M), DN (ISO 6708)."""

from __future__ import annotations

import math

import pytest

from eng_common.pipe_sizes import (
    DEFAULT_NPS_INCH,
    NPS_DN_MM,
    NPS_OD_MM,
    UnknownPipeSize,
    nominal_bore_mm,
    nominal_diameter_mm,
    outside_diameter_mm,
    parse_nps_inch,
)


@pytest.mark.parametrize(
    ("designation", "nps"),
    [
        ('6"', 6.0),
        ("6", 6.0),
        ("6''", 6.0),
        (' 2" ', 2.0),
        ('1/2"', 0.5),
        ("3/4", 0.75),
        ("1-1/2", 1.5),
        ("1.5", 1.5),
        ("30", 30.0),  # the largest bare number read as inches
        ("DN150", 150.0 / 25.4),
        ("150NB", 150.0 / 25.4),
        ("dn100", 100.0 / 25.4),
    ],
)
def test_parse_nps_inch(designation: str, nps: float) -> None:
    assert parse_nps_inch(designation) == pytest.approx(nps, abs=1e-12)


@pytest.mark.parametrize("designation", [None, "", "   ", "not-a-size", "DN", 'abc"'])
def test_unreadable_designations_take_the_default_size(designation: str | None) -> None:
    assert parse_nps_inch(designation) == DEFAULT_NPS_INCH == 4.0


@pytest.mark.parametrize(
    ("designation", "od"),
    [('1/2"', 21.3), ('2"', 60.3), ('4"', 114.3), ('6"', 168.3), ('8"', 219.1), ('12"', 323.8), ('24"', 610.0)],
)
def test_outside_diameter_b36_10m(designation: str, od: float) -> None:
    assert outside_diameter_mm(designation) == od


def test_outside_diameter_between_rows_takes_the_nearest_size() -> None:
    assert outside_diameter_mm('5"') == NPS_OD_MM[4.0]  # 5 is 1 from 4 and 1 from 6: first (smaller) wins
    assert outside_diameter_mm('7"') == NPS_OD_MM[6.0]
    assert outside_diameter_mm("99") == NPS_OD_MM[4.0]  # 99 > 30 is millimetres: 3.9" -> nearest 4"
    assert outside_diameter_mm("DN150") == NPS_OD_MM[6.0]  # 5.906" -> nearest 6"
    assert outside_diameter_mm(None) == NPS_OD_MM[4.0]


@pytest.mark.parametrize(
    ("nps", "dn"),
    [(0.5, 15.0), (0.75, 20.0), (1.0, 25.0), (1.25, 32.0), (1.5, 40.0), (2.0, 50.0), (2.5, 65.0),
     (3.0, 80.0), (4.0, 100.0), (6.0, 150.0), (8.0, 200.0), (12.0, 300.0), (24.0, 600.0)],
)
def test_nominal_diameter_for_known_nps(nps: float, dn: float) -> None:
    assert nominal_diameter_mm(nps) == dn


@pytest.mark.parametrize("nps", [7.0, 0.0, 30.0, -2.0, 2.4])
def test_nominal_diameter_for_an_unknown_nps_raises(nps: float) -> None:
    with pytest.raises(UnknownPipeSize) as err:
        nominal_diameter_mm(nps)
    assert err.value.nps == nps
    assert err.value.table == "DN"
    assert str(err.value) == f"NPS {nps:g} has no DN entry"
    assert isinstance(err.value, KeyError)


@pytest.mark.parametrize(
    ("designation", "bore_mm"),
    [
        ('6"', 150.0),
        ('1/2"', 15.0),
        ("3/4", 20.0),
        ("1-1/2", 40.0),
        ("2.0", 50.0),  # the decimal spelling of an inch size maps to its DN too
        ('2.5"', 65.0),
        ('24"', 600.0),
        ("DN100", 100.0),  # millimetres pass through unchanged
        ("150NB", 150.0),
        ("31", 31.0),
    ],
)
def test_nominal_bore_mm_for_known_bores(designation: str, bore_mm: float) -> None:
    assert nominal_bore_mm(designation) == bore_mm


def test_nominal_bore_mm_for_an_inch_size_with_no_dn_converts_at_25_4() -> None:
    assert nominal_bore_mm('7"') == pytest.approx(7.0 * 25.4)
    assert nominal_bore_mm("0") == 0.0


@pytest.mark.parametrize("designation", [None, "", "not-a-size"])
def test_nominal_bore_mm_for_unreadable_designations_is_the_default_dn(designation: str | None) -> None:
    assert nominal_bore_mm(designation) == NPS_DN_MM[DEFAULT_NPS_INCH] == 100.0


def test_non_finite_numbers_are_not_mistaken_for_table_sizes() -> None:
    assert math.isinf(nominal_bore_mm("inf"))
    assert math.isnan(nominal_bore_mm("nan"))


def test_tables_are_read_only() -> None:
    with pytest.raises(TypeError):
        NPS_OD_MM[6.0] = 0.0  # type: ignore[index]
    with pytest.raises(TypeError):
        NPS_DN_MM[6.0] = 0.0  # type: ignore[index]
