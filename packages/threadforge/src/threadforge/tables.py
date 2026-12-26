"""Public engineering tables (cited). No invented vendor catalogues.

Sources (public / standards summaries commonly republished):
- ASME B36.10M / B36.19M — schedule wall thickness for steel pipe (NPS → OD and the
  bore-designation parser are in ``eng_common.pipe_sizes``).
- Steel density 7850 kg/m³ — common engineering value for carbon steel.
- MSS SP-58 — pipe support spacing (water-filled steel pipe) guidance.
- ASME B16.9 — long-radius elbow centreline radius = 1.5 × NPS.
- ASME B16.5 — flange bolt count/size (Class 150 to 600), Class 150 flange thickness.
- ASME B16.9 — butt-welding fittings: long-radius elbows; concentric reducer end-to-end.
- ASME B16.10 — valve face-to-face / end-to-end dimensions (Class 150 gate / globe).
- Gasket thickness 3 mm — common compressed non-asbestos sheet practice (not a code table).
- ASME B31.3 paragraph 345.4.2 — hydrostatic test pressure P_T = 1.5 × P × S_T / S.
- ASME B16.5 Table 2-1.1 (Group 1.1) — flange pressure-temperature ratings (bar).
- ASME B31.3 Appendix A Table A-1 — A106 Gr.B basic allowable stress (MPa).
- ASME B31.3 Appendix C Table C-1 — carbon-steel thermal expansion (mm/m from 21 °C).
- ASME B31.3 paragraph 319.4.1 — empirical flexibility criterion (SI K1 = 208 000 S_A/E_a).
"""

from __future__ import annotations

import math
from typing import Literal

from eng_common.pipe_sizes import nominal_diameter_mm, outside_diameter_mm, parse_nps_inch

# Wall thickness (mm) by schedule and NPS. ASME B36.10M (40, 80, 160, STD, XS)
# and ASME B36.19M (10S). 40S and 80S are STD and XS in the sizes B36.19M gives.
WALL_THICKNESS_MM: dict[str, dict[float, float]] = {
    "40": {
        0.125: 1.73,
        0.25: 2.24,
        0.375: 2.31,
        0.5: 2.77,
        0.75: 2.87,
        1.0: 3.38,
        1.25: 3.56,
        1.5: 3.68,
        2.0: 3.91,
        2.5: 5.16,
        3.0: 5.49,
        3.5: 5.74,
        4.0: 6.02,
        5.0: 6.55,
        6.0: 7.11,
        8.0: 8.18,
        10.0: 9.27,
        12.0: 10.31,
        14.0: 11.13,
        16.0: 12.7,
        18.0: 14.27,
        20.0: 15.09,
        24.0: 17.48,
    },
    "80": {
        0.125: 2.41,
        0.25: 3.02,
        0.375: 3.2,
        0.5: 3.73,
        0.75: 3.91,
        1.0: 4.55,
        1.25: 4.85,
        1.5: 5.08,
        2.0: 5.54,
        2.5: 7.01,
        3.0: 7.62,
        3.5: 8.08,
        4.0: 8.56,
        5.0: 9.53,
        6.0: 10.97,
        8.0: 12.7,
        10.0: 15.09,
        12.0: 17.48,
        14.0: 19.05,
        16.0: 21.44,
        18.0: 23.83,
        20.0: 26.19,
        24.0: 30.96,
    },
    "160": {
        0.5: 4.78,
        0.75: 5.56,
        1.0: 6.35,
        1.25: 6.35,
        1.5: 7.14,
        2.0: 8.74,
        2.5: 9.53,
        3.0: 11.13,
        4.0: 13.49,
        5.0: 15.88,
        6.0: 18.26,
        8.0: 23.01,
        10.0: 28.58,
        12.0: 33.32,
        14.0: 35.71,
        16.0: 40.49,
        18.0: 45.24,
        20.0: 50.01,
        24.0: 59.54,
    },
    "STD": {
        0.125: 1.73,
        0.25: 2.24,
        0.375: 2.31,
        0.5: 2.77,
        0.75: 2.87,
        1.0: 3.38,
        1.25: 3.56,
        1.5: 3.68,
        2.0: 3.91,
        2.5: 5.16,
        3.0: 5.49,
        3.5: 5.74,
        4.0: 6.02,
        5.0: 6.55,
        6.0: 7.11,
        8.0: 8.18,
        10.0: 9.27,
        12.0: 9.53,
        14.0: 9.53,
        16.0: 9.53,
        18.0: 9.53,
        20.0: 9.53,
        24.0: 9.53,
    },
    "XS": {
        0.125: 2.41,
        0.25: 3.02,
        0.375: 3.2,
        0.5: 3.73,
        0.75: 3.91,
        1.0: 4.55,
        1.25: 4.85,
        1.5: 5.08,
        2.0: 5.54,
        2.5: 7.01,
        3.0: 7.62,
        3.5: 8.08,
        4.0: 8.56,
        5.0: 9.53,
        6.0: 10.97,
        8.0: 12.7,
        10.0: 12.7,
        12.0: 12.7,
        14.0: 12.7,
        16.0: 12.7,
        18.0: 12.7,
        20.0: 12.7,
        24.0: 12.7,
    },
    "10S": {
        0.5: 2.11,
        0.75: 2.11,
        1.0: 2.77,
        1.25: 2.77,
        1.5: 2.77,
        2.0: 2.77,
        2.5: 3.05,
        3.0: 3.05,
        3.5: 3.05,
        4.0: 3.05,
        5.0: 3.4,
        6.0: 3.4,
        8.0: 3.76,
        10.0: 4.19,
        12.0: 4.57,
        14.0: 4.78,
        16.0: 4.78,
        18.0: 4.78,
        20.0: 5.54,
        24.0: 6.35,
    },
}
_SCHEDULE_ALIASES = {"40S": "STD", "80S": "XS", "S": "STD", "STANDARD": "STD", "XH": "XS"}

STEEL_DENSITY_KG_M3 = 7850.0  # carbon steel

# MSS SP-58 maximum support spacing (m), standard-weight steel pipe, water service.
SUPPORT_SPAN_M: dict[float, float] = {
    0.5: 2.1,
    0.75: 2.1,
    1.0: 2.1,
    1.25: 2.1,
    1.5: 2.7,
    2.0: 3.0,
    2.5: 3.4,
    3.0: 3.7,
    3.5: 4.0,
    4.0: 4.3,
    5.0: 4.9,
    6.0: 5.2,
    8.0: 5.8,
    10.0: 6.7,
    12.0: 7.0,
    14.0: 7.6,
    16.0: 8.2,
    18.0: 8.5,
    20.0: 9.1,
    24.0: 9.8,
}

# ASME B16.5 flange bolting: class -> NPS -> (number of bolts, bolt diameter in inches).
FLANGE_BOLTS: dict[int, dict[float, tuple[int, float]]] = {
    150: {
        0.5: (4, 0.5),
        0.75: (4, 0.5),
        1.0: (4, 0.5),
        1.25: (4, 0.5),
        1.5: (4, 0.5),
        2.0: (4, 0.625),
        2.5: (4, 0.625),
        3.0: (4, 0.625),
        3.5: (8, 0.625),
        4.0: (8, 0.625),
        5.0: (8, 0.75),
        6.0: (8, 0.75),
        8.0: (8, 0.75),
        10.0: (12, 0.875),
        12.0: (12, 0.875),
        14.0: (12, 1.0),
        16.0: (16, 1.0),
        18.0: (16, 1.125),
        20.0: (20, 1.125),
        24.0: (20, 1.25),
    },
    300: {
        0.5: (4, 0.5),
        0.75: (4, 0.625),
        1.0: (4, 0.625),
        1.25: (4, 0.625),
        1.5: (4, 0.75),
        2.0: (8, 0.625),
        2.5: (8, 0.75),
        3.0: (8, 0.75),
        3.5: (8, 0.75),
        4.0: (8, 0.75),
        5.0: (8, 0.75),
        6.0: (12, 0.75),
        8.0: (12, 0.875),
        10.0: (16, 1.0),
        12.0: (16, 1.125),
        14.0: (20, 1.125),
        16.0: (20, 1.25),
        18.0: (24, 1.25),
        20.0: (24, 1.25),
        24.0: (24, 1.5),
    },
    400: {
        0.5: (4, 0.5),
        0.75: (4, 0.625),
        1.0: (4, 0.625),
        1.25: (4, 0.625),
        1.5: (4, 0.75),
        2.0: (8, 0.625),
        2.5: (8, 0.75),
        3.0: (8, 0.75),
        3.5: (8, 0.875),
        4.0: (8, 0.875),
        5.0: (8, 0.875),
        6.0: (12, 0.875),
        8.0: (12, 1.0),
        10.0: (16, 1.125),
        12.0: (16, 1.25),
        14.0: (20, 1.25),
        16.0: (20, 1.375),
        18.0: (24, 1.375),
        20.0: (24, 1.5),
        24.0: (24, 1.75),
    },
    600: {
        0.5: (4, 0.5),
        0.75: (4, 0.625),
        1.0: (4, 0.625),
        1.25: (4, 0.625),
        1.5: (4, 0.75),
        2.0: (8, 0.625),
        2.5: (8, 0.75),
        3.0: (8, 0.75),
        3.5: (8, 0.875),
        4.0: (8, 0.875),
        5.0: (8, 1.0),
        6.0: (12, 1.0),
        8.0: (12, 1.125),
        10.0: (16, 1.25),
        12.0: (20, 1.25),
        14.0: (20, 1.375),
        16.0: (20, 1.5),
        18.0: (20, 1.625),
        20.0: (24, 1.625),
        24.0: (24, 1.875),
    },
}


def _wall(nominal_bore: str | None, schedule: str) -> float | None:
    name = str(schedule).strip().upper()
    for prefix in ("SCHEDULE", "SCH"):
        name = name.removeprefix(prefix).strip(" .")
    name = _SCHEDULE_ALIASES.get(name, name or "40")
    return WALL_THICKNESS_MM.get(name, {}).get(parse_nps_inch(nominal_bore))


def wall_basis(nominal_bore: str | None, schedule: str = "40") -> Literal["table", "estimated"]:
    """Whether ``wall_thickness_mm`` is a tabulated wall or the 4 % estimate."""
    return "estimated" if _wall(nominal_bore, schedule) is None else "table"


def wall_thickness_mm(nominal_bore: str | None, schedule: str = "40") -> float:
    """Wall thickness mm — ASME B36.10M / B36.19M.

    A size and schedule that are not tabulated give 4 % of the outside diameter;
    ``wall_basis`` says so, and the take-offs carry it.
    """
    tabulated = _wall(nominal_bore, schedule)
    return outside_diameter_mm(nominal_bore) * 0.04 if tabulated is None else tabulated


def mass_per_m(nominal_bore: str | None, schedule: str = "40") -> float:
    """Pipe mass kg/m = ρ × π/4 × (OD² − ID²).

    OD/wall from B36.10; density 7850 kg/m³ (CS).
    """
    od = outside_diameter_mm(nominal_bore) / 1000.0
    t = wall_thickness_mm(nominal_bore, schedule) / 1000.0
    id_ = od - 2 * t
    area = math.pi / 4.0 * (od * od - id_ * id_)
    return area * STEEL_DENSITY_KG_M3


def support_span_m(nominal_bore: str | None) -> float:
    """Suggested support spacing (m) — MSS SP-58 water-filled CS guidance."""
    nps = parse_nps_inch(nominal_bore)
    if nps in SUPPORT_SPAN_M:
        return SUPPORT_SPAN_M[nps]
    keys = sorted(SUPPORT_SPAN_M)
    nearest = min(keys, key=lambda k: abs(k - nps))
    return SUPPORT_SPAN_M[nearest]


def _tangent_per_radius(turn_deg: float) -> float:
    return 1.0 if turn_deg == 90.0 else math.tan(math.radians(turn_deg) / 2.0)  # tan(45°) is not quite 1 in floats


def elbow_tangent_m(radius_m: float, turn_deg: float) -> float:
    """From an elbow's end to the point where the two centrelines meet: R·tan(θ/2)."""
    return radius_m * _tangent_per_radius(turn_deg)


def elbow_radius_m(tangent_m: float, turn_deg: float) -> float:
    return tangent_m / _tangent_per_radius(turn_deg)


def long_radius_elbow_m(nominal_bore: str | None) -> float:
    """Long-radius elbow centreline radius (m) — ASME B16.9: R = 1.5 × NPS."""
    nps = parse_nps_inch(nominal_bore)
    return 1.5 * nps * 0.0254


def flange_bolts(nominal_bore: str | None, flange_class: int = 150) -> tuple[int, float] | None:
    """(count, bolt_dia_inch) — ASME B16.5 Class 150 / 300 / 400 / 600.

    ``None`` for a class or size that is not tabulated here: a guessed bolt count
    in a purchase list is worse than an open one.
    """
    return FLANGE_BOLTS.get(int(flange_class), {}).get(parse_nps_inch(nominal_bore))


# ASME B31.3 paragraph 345.4.2 — Hydrostatic Test Pressure (metallic piping):
#   P_T = 1.5 × P × S_T / S
#   P_T shall not exceed the test pressure of any component (flange rating).
# Citation: ASME B31.3 Process Piping, paragraph 345.4.2.
B31_3_345_4_2_FACTOR = 1.5
B31_3_345_4_2_CITE = (
    "ASME B31.3 Process Piping, paragraph 345.4.2: hydrostatic test pressure "
    "P_T = 1.5 × P × S_T / S, not exceeding any component (flange) rating"
)

# ASME B31.3 Appendix A Table A-1 — A106 Grade B seamless, basic allowable S (MPa).
# Selected temperatures. Citation: ASME B31.3 Process Piping, Appendix A, Table A-1
# (A106 Gr.B / A53 Gr.B Group). 20.0 ksi = 137.9 MPa through 204 °C (400 °F).
B31_3_A1_A106B_S_MPA: dict[float, float] = {
    21.0: 137.9,
    38.0: 137.9,
    100.0: 137.9,
    149.0: 137.9,
    204.0: 137.9,
    260.0: 130.3,  # 18.9 ksi at 500 °F
    316.0: 119.3,  # 17.3 ksi at 600 °F
    343.0: 115.8,
}

# ASME B16.5-2020 Table 2-1.1 (metric) — Group 1.1 (A105 / A106-B / A53-B)
# working pressure (bar, gauge) vs temperature (°C) and class.
# Citation: ASME B16.5 Pipe Flanges and Flanged Fittings, Table 2-1.1 (Group 1.1).
B16_5_PT_GROUP_1_1_BAR: dict[int, dict[float, float]] = {
    150: {38.0: 19.6, 50.0: 19.2, 100.0: 17.7, 150.0: 15.8, 200.0: 13.8, 250.0: 12.1, 300.0: 10.2, 350.0: 7.6},
    300: {38.0: 51.1, 50.0: 50.1, 100.0: 46.6, 150.0: 45.1, 200.0: 43.8, 250.0: 41.9, 300.0: 39.8, 350.0: 37.6},
    400: {38.0: 68.1, 50.0: 66.8, 100.0: 62.1, 150.0: 60.1, 200.0: 58.4, 250.0: 55.9, 300.0: 53.1, 350.0: 50.1},
    600: {38.0: 102.1, 50.0: 100.2, 100.0: 93.2, 150.0: 90.2, 200.0: 87.6, 250.0: 83.9, 300.0: 79.6, 350.0: 75.1},
    900: {38.0: 153.2, 50.0: 150.4, 100.0: 139.8, 150.0: 135.2, 200.0: 131.4, 250.0: 125.8, 300.0: 119.5, 350.0: 112.7},
    1500: {38.0: 255.3, 50.0: 250.6, 100.0: 233.0, 150.0: 225.4, 200.0: 219.0, 250.0: 209.7, 300.0: 199.1, 350.0: 187.8},
    2500: {38.0: 425.4, 50.0: 417.7, 100.0: 388.3, 150.0: 375.4, 200.0: 365.0, 250.0: 349.5, 300.0: 331.8, 350.0: 313.0},
}
B16_5_PT_CITE = (
    "ASME B16.5 Pipe Flanges and Flanged Fittings, Table 2-1.1 "
    "(Group 1.1 pressure-temperature ratings, bar)"
)
B16_5_PT_CLASSES: tuple[int, ...] = (150, 300, 400, 600, 900, 1500, 2500)

# B31.3 345.4 is a hydrostatic (liquid) test, whatever the line carries in service.
HYDROTEST_MEDIUM = "water"
HYDROTEST_MEDIUM_CITE = "ASME B31.3 paragraph 345.4 hydrostatic test (liquid)"


def _interp_table(table: dict[float, float], temp_c: float) -> float:
    t = float(temp_c)
    if t in table:
        return table[t]
    keys = sorted(table)
    if t <= keys[0]:
        return table[keys[0]]
    if t >= keys[-1]:
        return table[keys[-1]]
    lo = max(k for k in keys if k <= t)
    hi = min(k for k in keys if k >= t)
    if hi == lo:
        return table[lo]
    frac = (t - lo) / (hi - lo)
    return table[lo] + frac * (table[hi] - table[lo])


def allowable_stress_mpa(temp_c: float, material: str = "A106B") -> float:
    """Basic allowable stress S (MPa) — B31.3 Appendix A Table A-1 (A106 Gr.B).

    Citation: ASME B31.3 Process Piping, Appendix A, **Table A-1** (A106 Grade B).
    ``material`` other than A106-family still uses this public A106-B row (no
    vendor catalogue).
    """
    _ = material
    return _interp_table(B31_3_A1_A106B_S_MPA, temp_c)


def b16_5_pt_rating_bar(flange_class: int, temp_c: float) -> float:
    """Flange working pressure (bar) — B16.5 Table 2-1.1 Group 1.1.

    Citation: ASME B16.5, **Table 2-1.1** (Group 1.1).
    """
    cls = int(flange_class)
    if cls not in B16_5_PT_GROUP_1_1_BAR:
        nearest = min(B16_5_PT_CLASSES, key=lambda c: abs(c - cls))
        cls = nearest
    return _interp_table(B16_5_PT_GROUP_1_1_BAR[cls], temp_c)


def infer_flange_class(design_pressure_barg: float, design_temp_c: float) -> int:
    """Lowest B16.5 class whose Table 2-1.1 rating at T ≥ design P."""
    p = float(design_pressure_barg)
    t = float(design_temp_c)
    for cls in B16_5_PT_CLASSES:
        if b16_5_pt_rating_bar(cls, t) + 1e-9 >= p:
            return cls
    return B16_5_PT_CLASSES[-1]


def b31_3_345_4_2_test_pressure(
    design_pressure_barg: float,
    design_temp_c: float,
    test_temp_c: float = 21.0,
    flange_class: int | None = None,
    material: str = "A106B",
) -> dict[str, float | int | str | bool]:
    """Hydrostatic test pressure per B31.3 345.4.2, capped by B16.5 P-T.

    P_T_uncapped = 1.5 × P × S_T / S
    P_T = min(P_T_uncapped, B16.5 Table 2-1.1 rating of the class at test T)
    """
    p = float(design_pressure_barg)
    s = allowable_stress_mpa(design_temp_c, material)
    s_t = allowable_stress_mpa(test_temp_c, material)
    ratio = s_t / s if s > 0 else 1.0
    uncapped = B31_3_345_4_2_FACTOR * p * ratio
    cls = int(flange_class) if flange_class is not None else infer_flange_class(p, design_temp_c)
    cap = b16_5_pt_rating_bar(cls, test_temp_c)
    pt = min(uncapped, cap)
    return {
        "design_pressure_barg": p,
        "design_temp_c": float(design_temp_c),
        "test_temp_c": float(test_temp_c),
        "S_mpa": round(s, 3),
        "S_T_mpa": round(s_t, 3),
        "St_over_S": round(ratio, 6),
        "P_T_uncapped_barg": round(uncapped, 4),
        "flange_class": cls,
        "flange_rating_barg": round(cap, 4),
        "test_pressure_barg": round(pt, 4),
        "capped": uncapped > cap + 1e-9,
        "citation": B31_3_345_4_2_CITE,
        "pt_table": B16_5_PT_CITE,
        "stress_table": "ASME B31.3 Appendix A Table A-1 (A106 Gr.B)",
    }


# ASME B16.5 Class 150 minimum flange thickness tf (mm), 1.6 mm raised face included.
# Citation: ASME B16.5 Pipe Flanges and Flanged Fittings, Table 8 (Class 150).
FLANGE_THICKNESS_MM_CL150: dict[float, float] = {
    0.5: 11.2,
    0.75: 12.7,
    1.0: 14.3,
    1.25: 15.9,
    1.5: 17.5,
    2.0: 19.1,
    2.5: 22.3,
    3.0: 23.9,
    3.5: 23.9,
    4.0: 23.9,
    5.0: 23.9,
    6.0: 25.4,
    8.0: 28.4,
    10.0: 30.2,
    12.0: 31.8,
    14.0: 35.1,
    16.0: 36.6,
    18.0: 39.6,
    20.0: 42.9,
    24.0: 47.8,
}

# ASME B16.9 concentric / eccentric reducer end-to-end length H (mm). The standard
# gives H by the large end alone.
REDUCER_LENGTH_MM: dict[float, float] = {
    0.75: 38.0,
    1.0: 51.0,
    1.25: 51.0,
    1.5: 64.0,
    2.0: 76.0,
    2.5: 89.0,
    3.0: 89.0,
    3.5: 102.0,
    4.0: 102.0,
    5.0: 127.0,
    6.0: 140.0,
    8.0: 152.0,
    10.0: 178.0,
    12.0: 203.0,
    14.0: 330.0,
    16.0: 356.0,
    18.0: 381.0,
    20.0: 508.0,
    22.0: 508.0,
    24.0: 508.0,
    26.0: 610.0,
    28.0: 610.0,
    30.0: 610.0,
    32.0: 610.0,
    34.0: 610.0,
    36.0: 610.0,
    42.0: 610.0,
    48.0: 711.0,
}

# ASME B16.10 Class 150 gate valve face-to-face (mm) — flanged ends.
# Citation: ASME B16.10 Table 1 (Class 150).
VALVE_F2F_MM_CL150_GATE: dict[float, float] = {
    0.5: 108.0,
    0.75: 117.0,
    1.0: 127.0,
    1.25: 140.0,
    1.5: 165.0,
    2.0: 178.0,
    2.5: 190.0,
    3.0: 203.0,
    4.0: 229.0,
    5.0: 254.0,
    6.0: 267.0,
    8.0: 292.0,
    10.0: 330.0,
    12.0: 356.0,
    14.0: 381.0,
    16.0: 406.0,
    18.0: 432.0,
    20.0: 457.0,
    24.0: 508.0,
}

# Sizes a line is usually reduced to; 1-1/4, 2-1/2, 3-1/2, 5 and 22 inch are rarely stocked.
_REDUCED_NPS = (0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 10.0, 12.0, 14.0, 16.0, 18.0, 20.0, 24.0, 30.0, 36.0, 42.0)

GASKET_THICKNESS_MM = 3.0  # common compressed sheet practice

# ASME B31.3 Appendix C Table C-1 — carbon steel (A53 / A106 group).
# Total linear thermal expansion, mm/m, from 21 °C (70 °F). Selected rows.
# Citation: ASME B31.3 Process Piping, Appendix C, Table C-1.
B31_3_C1_CS_MM_PER_M: dict[float, float] = {
    21.0: 0.00,
    38.0: 0.18,
    93.0: 0.86,
    149.0: 1.50,
    204.0: 2.16,
    260.0: 2.88,
    316.0: 3.62,
    371.0: 4.41,
}

# ASME B31.3 paragraph 319.4.1: K1 = 208 000 × S_A / E_a, in (mm/m)², with D and Y in
# mm and L and U in m. S_A = f (1.25 S_c + 0.25 S_h) is the allowable displacement stress
# range of paragraph 302.3.5(d), equation (1a), at f = 1 (up to 7000 cycles).
B31_3_319_4_1_FACTOR_SI = 208_000.0
# Modulus of elasticity of carbon steel (C ≤ 0.3 %) at 21 °C, MPa: Appendix C, Table C-6.
B31_3_C6_CS_EA_MPA = 203_400.0


def flexibility_limit_k1(design_temp_c: float) -> float:
    """K1 of ASME B31.3 319.4.1 (SI) for carbon steel at a design temperature.

    About 212 up to 204 °C, and lower above it as the hot allowable stress falls.
    """
    cold = allowable_stress_mpa(21.0)
    hot = allowable_stress_mpa(design_temp_c)
    stress_range = 1.25 * cold + 0.25 * hot
    return B31_3_319_4_1_FACTOR_SI * stress_range / B31_3_C6_CS_EA_MPA


# ASME B31.3 paragraph 341.4.1 — Examination, Normal Fluid Service.
# (a) visual examination of all fabrication.
# (b)(1) not less than 5% of circumferential butt and miter groove welds
#     shall be examined by random radiography or ultrasonic examination.
# Citation: ASME B31.3 Process Piping, paragraph 341.4.1 (Normal Fluid Service).
B31_3_341_4_1_NORMAL_RT_PCT = 5.0
B31_3_341_4_1_CITE = (
    "ASME B31.3 Process Piping, paragraph 341.4.1 Normal Fluid Service "
    "(b)(1): not less than 5% of circumferential butt and miter groove welds "
    "shall be examined by random radiography or ultrasonic examination"
)


def table_c1_epsilon_mm_per_m(design_temp_c: float) -> float:
    """Carbon-steel thermal expansion mm/m from 21 °C — B31.3 Table C-1 (interpolated).

    Citation: ASME B31.3 Process Piping, Appendix C, **Table C-1** (carbon steel).
    """
    t = float(design_temp_c)
    table = B31_3_C1_CS_MM_PER_M
    if t in table:
        return table[t]
    keys = sorted(table)
    if t <= keys[0]:
        return table[keys[0]]
    if t >= keys[-1]:
        return table[keys[-1]]
    lo = max(k for k in keys if k <= t)
    hi = min(k for k in keys if k >= t)
    if hi == lo:
        return table[lo]
    frac = (t - lo) / (hi - lo)
    return table[lo] + frac * (table[hi] - table[lo])


def insulation_od_mm(nominal_bore: str | None, insulation_mm: float = 0.0) -> float:
    """Outside diameter over insulation (mm) = B36.10 OD + 2 × insulation."""
    return outside_diameter_mm(nominal_bore) + 2.0 * float(insulation_mm)


def flange_thickness_m(nominal_bore: str | None, flange_class: int = 150) -> float:
    """Flange thickness (m) — ASME B16.5 Class 150 minimum tf (selected NPS).

    Citation: ASME B16.5 Pipe Flanges and Flanged Fittings, **Table 8** (Class 150
    minimum flange thickness tf). Class 300 not tabulated here → Class 150 used.
    """
    nps = parse_nps_inch(nominal_bore)
    table = FLANGE_THICKNESS_MM_CL150
    if nps in table:
        return table[nps] / 1000.0
    nearest = min(table, key=lambda k: abs(k - nps))
    return table[nearest] / 1000.0


def gasket_thickness_m() -> float:
    """Gasket thickness (m) — 3 mm compressed non-asbestos sheet practice.

    Not an ASME dimensional table; documented plant/practice default for PCF span.
    """
    return GASKET_THICKNESS_MM / 1000.0


def reducer_face_to_face_m(
    bore_large: str | None,
    bore_small: str | None = None,
) -> float:
    """Concentric reducer end-to-end length (m) — ASME B16.9.

    Citation: ASME B16.9 Factory-Made Wrought Buttwelding Fittings, reducers:
    the end-to-end length depends on the large end alone.
    """
    n_large = parse_nps_inch(bore_large)
    if bore_small is not None:
        n_large = max(n_large, parse_nps_inch(bore_small))
    nearest = min(REDUCER_LENGTH_MM, key=lambda k: abs(k - n_large))
    return REDUCER_LENGTH_MM[nearest] / 1000.0


def valve_face_to_face_m(nominal_bore: str | None, flange_class: int = 150) -> float:
    """Valve face-to-face (m) — ASME B16.10 Class 150 gate (flanged).

    Citation: ASME B16.10 Face-to-Face and End-to-End Dimensions of Valves,
    Table 1 Class 150 gate valves (selected NPS).
    """
    nps = parse_nps_inch(nominal_bore)
    table = VALVE_F2F_MM_CL150_GATE
    if nps in table:
        return table[nps] / 1000.0
    nearest = min(table, key=lambda k: abs(k - nps))
    return table[nearest] / 1000.0


def next_smaller_bore(nominal_bore: str | None) -> str:
    """The next smaller stocked size, written the way the line's own bore is."""
    nps = parse_nps_inch(nominal_bore)
    smaller = max((s for s in _REDUCED_NPS if s < nps - 1e-9), default=_REDUCED_NPS[0])
    if nominal_bore and "DN" in nominal_bore.upper():
        return f"DN{nominal_diameter_mm(smaller):.0f}"
    return f'{smaller:g}"'
