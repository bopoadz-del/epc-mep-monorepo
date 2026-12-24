"""ASME B31.3 §319.4.1 empirical flexibility screening (SI).

Criterion (SI):

    D · Y / (L − U)²  ≤  K1 = 208 000 · S_A / E_a

- D = outside diameter, mm (ASME B36.10M)
- Y = resultant thermal displacement to be absorbed, mm
      = ε(T) · U   with ε from B31.3 Appendix C **Table C-1** (carbon steel)
- L = developed length of piping between anchors, m
- U = straight-line (anchor-to-anchor) distance, m
- S_A = allowable displacement stress range 1.25 S_c + 0.25 S_h, MPa (302.3.5(d))
- E_a = modulus of elasticity at 21 °C, MPa (Table C-6)

K1 is about 212 for carbon steel up to 204 °C.

Statuses: ``pass`` | ``needs_analysis`` | ``no_design_temp``.

A failing hot line gets a formula-sourced rectangular U-loop proposal
(extra developed length so (L−U) ≥ √(D·Y/K1)). Heuristic — not a
stress analysis.
"""

from __future__ import annotations

import math
from typing import Any

from eng_common.pipe_sizes import outside_diameter_mm
from threadforge.graph import TopologyGraph
from threadforge.models import Pipeline
from threadforge.routing import Point3, polyline_length
from threadforge.tables import flexibility_limit_k1, table_c1_epsilon_mm_per_m

STATUS_PASS = "pass"
STATUS_NEEDS = "needs_analysis"
STATUS_NO_TEMP = "no_design_temp"


def developed_and_anchor(points: list[Point3]) -> tuple[float, float]:
    if len(points) < 2:
        return 0.0, 0.0
    l_m = polyline_length(points)
    a, b = points[0], points[-1]
    u_m = math.sqrt((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2 + (b[2] - a[2]) ** 2)
    return l_m, u_m


def thermal_y_mm(design_temp_c: float, u_m: float) -> float:
    """Y (mm) = Table C-1 ε (mm/m) × U (m)."""
    return table_c1_epsilon_mm_per_m(design_temp_c) * u_m


def flexibility_ratio(d_mm: float, y_mm: float, l_m: float, u_m: float) -> float:
    denom = (l_m - u_m) ** 2
    if denom < 1e-12:
        return float("inf")
    return (d_mm * y_mm) / denom


def u_loop_protrusion_m(d_mm: float, y_mm: float, l_m: float, u_m: float, k: float) -> float:
    """Minimum U-loop protrusion so extra length 2P raises (L−U) to √(D·Y/K).

    Extra developed length of a rectangular U-loop of protrusion P is 2P.
    Required (L−U) = √(D·Y/K). Current slack = L−U. Need 2P ≥ required − slack.
    """
    need = math.sqrt(max(0.0, d_mm * y_mm / k))
    slack = max(0.0, l_m - u_m)
    extra = max(0.0, need - slack)
    return max(0.5, extra / 2.0)  # 0.5 m practical minimum when a loop is proposed


def screen_line(
    points: list[Point3],
    nominal_bore: str | None,
    design_temp_c: float | None,
) -> dict[str, Any]:
    """Screen one anchored polyline. Cite B31.3 319.4.1 + Table C-1."""
    cite = (
        "ASME B31.3 Process Piping, paragraph 319.4.1 "
        "(empirical flexibility criterion, SI K1 = 208 000 S_A/E_a); "
        "thermal expansion Y from Appendix C Table C-1 (carbon steel) × U"
    )
    l_m, u_m = developed_and_anchor(points)
    d_mm = outside_diameter_mm(nominal_bore)
    base: dict[str, Any] = {
        "D_mm": round(d_mm, 3),
        "L_m": round(l_m, 4),
        "U_m": round(u_m, 4),
        "K1": None,
        "citation": cite,
        "standard": "ASME B31.3",
        "paragraph": "319.4.1",
        "table": "C-1",
        "u_loop": None,
    }
    if design_temp_c is None:
        base.update(
            {
                "status": STATUS_NO_TEMP,
                "Y_mm": None,
                "epsilon_mm_per_m": None,
                "design_temp_c": None,
                "ratio": None,
            }
        )
        return base
    eps = table_c1_epsilon_mm_per_m(float(design_temp_c))
    y_mm = thermal_y_mm(float(design_temp_c), u_m)
    ratio = flexibility_ratio(d_mm, y_mm, l_m, u_m)
    k1 = flexibility_limit_k1(float(design_temp_c))
    ok = ratio <= k1
    base.update(
        {
            "status": STATUS_PASS if ok else STATUS_NEEDS,
            "Y_mm": round(y_mm, 4),
            "epsilon_mm_per_m": round(eps, 4),
            "design_temp_c": float(design_temp_c),
            "K1": round(k1, 2),
            "ratio": ratio if math.isfinite(ratio) else "inf",
        }
    )
    if not ok:
        p = u_loop_protrusion_m(d_mm, y_mm, l_m, u_m, k1)
        new_l = l_m + 2.0 * p
        new_ratio = flexibility_ratio(d_mm, y_mm, new_l, u_m)
        base["u_loop"] = {
            "kind": "u_loop",
            "protrusion_m": round(p, 4),
            "extra_length_m": round(2.0 * p, 4),
            "formula": "2P >= sqrt(D*Y/K1) - (L-U)   [B31.3 319.4.1 SI]",
            "source": cite,
            "proposed_L_m": round(new_l, 4),
            "proposed_ratio": new_ratio if math.isfinite(new_ratio) else None,
        }
    return base


def design_temp_of(pipe: Pipeline) -> float | None:
    meta = pipe.metadata or {}
    for key in ("design_temp_c", "DesignTemperature", "design_temperature_c"):
        raw = meta.get(key)
        if raw is None:
            continue
        try:
            return float(raw)
        except (TypeError, ValueError):
            continue
    return None


def screen_graph(graph: TopologyGraph) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for lid, pipe in graph.pipelines.items():
        route = graph.routes.get(lid) or {}
        pts = [(p["x"], p["y"], p["z"]) for p in route.get("points") or []]
        out[lid] = screen_line(pts, pipe.nominal_bore, design_temp_of(pipe))
        out[lid]["line_id"] = lid
        out[lid]["line_number"] = pipe.line_number
    return out
