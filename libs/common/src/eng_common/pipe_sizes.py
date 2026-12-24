"""Nominal pipe sizes: parsing a bore designation, outside diameter, DN.

Sources:
- ASME B36.10M Table 1 -- NPS to outside diameter for welded and seamless
  wrought steel pipe, and the DN designation that corresponds to each NPS.
- ISO 6708 -- DN designations.

A bore designation is a string as it appears on a line list or P&ID:
``'6"'``, ``"6"``, ``"1-1/2"``, ``"DN150"``, ``"150NB"``. A bare number up to
30 is read as inches (NPS); above 30 it is read as millimetres (DN).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

#: NPS (inch) -> outside diameter (mm). ASME B36.10M Table 1 (selected common sizes).
NPS_OD_MM: Mapping[float, float] = MappingProxyType(
    {
        0.5: 21.3,
        0.75: 26.7,
        1.0: 33.4,
        1.5: 48.3,
        2.0: 60.3,
        3.0: 88.9,
        4.0: 114.3,
        6.0: 168.3,
        8.0: 219.1,
        10.0: 273.0,
        12.0: 323.8,
        24.0: 610.0,
    }
)

#: NPS (inch) -> DN (mm). ASME B36.10M Table 1 / ISO 6708 designations.
NPS_DN_MM: Mapping[float, float] = MappingProxyType(
    {
        0.125: 6.0,
        0.25: 8.0,
        0.375: 10.0,
        0.5: 15.0,
        0.75: 20.0,
        1.0: 25.0,
        1.25: 32.0,
        1.5: 40.0,
        2.0: 50.0,
        2.5: 65.0,
        3.0: 80.0,
        3.5: 90.0,
        4.0: 100.0,
        5.0: 125.0,
        6.0: 150.0,
        8.0: 200.0,
        10.0: 250.0,
        12.0: 300.0,
        14.0: 350.0,
        16.0: 400.0,
        18.0: 450.0,
        20.0: 500.0,
        24.0: 600.0,
    }
)

#: The size assumed for a missing or unreadable designation (NPS 4 / DN100).
DEFAULT_NPS_INCH: float = 4.0

#: Largest bare number read as inches; anything above is millimetres.
INCH_LIMIT: float = 30.0

MM_PER_INCH: float = 25.4

_FRACTIONS: Mapping[str, float] = MappingProxyType({"1/2": 0.5, "3/4": 0.75, "1-1/2": 1.5})


class UnknownPipeSize(KeyError):
    """An NPS with no entry in the size table that was asked for."""

    def __init__(self, nps: float, table: str) -> None:
        super().__init__(nps)
        self.nps = nps
        self.table = table

    def __str__(self) -> str:
        return f"NPS {self.nps:g} has no {self.table} entry"


def _parse(nominal_bore: str | None) -> tuple[float, Literal["inch", "mm"]] | None:
    """Value and unit of a designation; ``None`` when it is empty or unreadable."""
    if not nominal_bore:
        return None
    s = nominal_bore.replace('"', "").replace("''", "").strip().upper()
    s = s.replace("DN", "").replace("NB", "").strip()
    if s in _FRACTIONS:
        return _FRACTIONS[s], "inch"
    try:
        value = float(s)
    except ValueError:
        return None
    if value > INCH_LIMIT:
        return value, "mm"
    return value, "inch"


def parse_nps_inch(nominal_bore: str | None) -> float:
    """NPS in inches for a bore designation.

    A millimetre designation is converted (``"DN150"`` -> 150 / 25.4). A missing
    or unreadable designation gives ``DEFAULT_NPS_INCH``.
    """
    parsed = _parse(nominal_bore)
    if parsed is None:
        return DEFAULT_NPS_INCH
    value, unit = parsed
    return value / MM_PER_INCH if unit == "mm" else value


def outside_diameter_mm(nominal_bore: str | None) -> float:
    """Outside diameter in mm (ASME B36.10M) for a bore designation.

    An NPS between table rows takes the nearest tabulated size.
    """
    nps = parse_nps_inch(nominal_bore)
    if nps in NPS_OD_MM:
        return NPS_OD_MM[nps]
    nearest = min(sorted(NPS_OD_MM), key=lambda k: abs(k - nps))
    return NPS_OD_MM[nearest]


def nominal_diameter_mm(nps: float) -> float:
    """DN in mm for an NPS in inches. Raises ``UnknownPipeSize`` off the table."""
    try:
        return NPS_DN_MM[nps]
    except KeyError:
        raise UnknownPipeSize(nps, "DN") from None


def nominal_bore_mm(nominal_bore: str | None) -> float:
    """Nominal bore in mm (DN) for a bore designation, as written into PCF.

    A millimetre designation is returned as given. An inch designation maps to
    its DN; an inch size with no DN designation is converted at 25.4 mm/inch.
    A missing or unreadable designation gives the DN of ``DEFAULT_NPS_INCH``.
    """
    parsed = _parse(nominal_bore)
    if parsed is None:
        return nominal_diameter_mm(DEFAULT_NPS_INCH)
    value, unit = parsed
    if unit == "mm":
        return value
    try:
        return nominal_diameter_mm(value)
    except UnknownPipeSize:
        return value * MM_PER_INCH


__all__ = [
    "DEFAULT_NPS_INCH",
    "INCH_LIMIT",
    "MM_PER_INCH",
    "NPS_DN_MM",
    "NPS_OD_MM",
    "UnknownPipeSize",
    "nominal_bore_mm",
    "nominal_diameter_mm",
    "outside_diameter_mm",
    "parse_nps_inch",
]
