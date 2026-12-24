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
    size_basis,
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
        ('2-1/2"', 2.5),
        ("2 1/2", 2.5),
        ('1-1/4"', 1.25),
        ('3 - 1/2 "', 3.5),
        ("1/8", 0.125),
        ('10-3/4"', 10.75),
        ('36"', 36.0),  # an inch mark is an inch mark, whatever the number
        ("DN150", 6.0),
        ("150NB", 6.0),
        ("dn100", 4.0),
        ("DN25", 1.0),  # and DN is millimetres, whatever the number
        ("DN 15", 0.5),
        ("65", 2.5),
        ("DN110", 110.0 / 25.4),
    ],
)
def test_parse_nps_inch(designation: str, nps: float) -> None:
    assert parse_nps_inch(designation) == pytest.approx(nps, abs=1e-12)


@pytest.mark.parametrize("designation", [None, "", "   ", "not-a-size", "DN", 'abc"', "1/0", "1/2/3"])
def test_unreadable_designations_take_the_default_size(designation: str | None) -> None:
    assert parse_nps_inch(designation) == DEFAULT_NPS_INCH == 4.0


#: ASME B36.10M: NPS as written on a drawing, DN, outside diameter in mm.
B36_10M = [
    ("1/8", 6, 10.3), ("1/4", 8, 13.7), ("3/8", 10, 17.1), ("1/2", 15, 21.3), ("3/4", 20, 26.7),
    ("1", 25, 33.4), ("1-1/4", 32, 42.2), ("1-1/2", 40, 48.3), ("2", 50, 60.3), ("2-1/2", 65, 73.0),
    ("3", 80, 88.9), ("3-1/2", 90, 101.6), ("4", 100, 114.3), ("5", 125, 141.3), ("6", 150, 168.3),
    ("8", 200, 219.1), ("10", 250, 273.0), ("12", 300, 323.8), ("14", 350, 355.6), ("16", 400, 406.4),
    ("18", 450, 457.0), ("20", 500, 508.0), ("22", 550, 559.0), ("24", 600, 610.0), ("26", 650, 660.0),
    ("28", 700, 711.0), ("30", 750, 762.0), ("32", 800, 813.0), ("34", 850, 864.0), ("36", 900, 914.0),
    ("42", 1050, 1067.0), ("48", 1200, 1219.0),
]


@pytest.mark.parametrize(("nps", "dn", "od"), B36_10M)
def test_every_size_reads_the_same_in_inches_and_as_dn(nps: str, dn: int, od: float) -> None:
    for designation in (f'{nps}"', f"DN{dn}", f"DN {dn}", f"{dn}NB"):
        assert outside_diameter_mm(designation) == od, designation
        assert nominal_bore_mm(designation) == dn, designation
        assert size_basis(designation) == "standard", designation


def test_the_tables_hold_those_sizes_and_no_others() -> None:
    assert list(NPS_OD_MM.values()) == [od for _, _, od in B36_10M]
    assert list(NPS_DN_MM.values()) == [dn for _, dn, _ in B36_10M]
    assert list(NPS_OD_MM) == list(NPS_DN_MM)


def test_a_size_that_does_not_exist_takes_the_nearest_and_says_so() -> None:
    assert outside_diameter_mm('7"') == NPS_OD_MM[6.0]  # 7 is 1 from 6 and 1 from 8: the smaller wins
    assert outside_diameter_mm('4.4"') == NPS_OD_MM[4.0]
    assert outside_diameter_mm("DN110") == NPS_OD_MM[4.0]
    assert outside_diameter_mm('99"') == NPS_OD_MM[48.0]
    assert outside_diameter_mm(None) == NPS_OD_MM[4.0]
    assert [size_basis(d) for d in ('7"', "DN110", '99"')] == ["nearest"] * 3
    assert [size_basis(d) for d in (None, "", "not-a-size")] == ["assumed"] * 3


@pytest.mark.parametrize(
    ("nps", "dn"),
    [(0.5, 15.0), (0.75, 20.0), (1.0, 25.0), (1.25, 32.0), (1.5, 40.0), (2.0, 50.0), (2.5, 65.0),
     (3.0, 80.0), (4.0, 100.0), (6.0, 150.0), (8.0, 200.0), (12.0, 300.0), (24.0, 600.0)],
)
def test_nominal_diameter_for_known_nps(nps: float, dn: float) -> None:
    assert nominal_diameter_mm(nps) == dn


@pytest.mark.parametrize("nps", [7.0, 0.0, 31.0, -2.0, 2.4])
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
