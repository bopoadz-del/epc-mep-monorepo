"""Hydrotest packs — B31.3 345.4.2 + B16.5 P-T + route vents/drains.

Boundaries stop at isolation valves, blinds, and spec breaks.
Test pressure: P_T = 1.5 × P × S_T / S, capped by the B16.5 Table 2-1.1
rating of the inferred (or declared) flange class at test temperature.
The test medium is water, as 345.4 is a hydrostatic test.
High/low points are the Z extrema of the routes of the pack's lines; a pack none
of whose lines is placed in space reports them as unavailable.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from threadforge.graph import TopologyGraph
from threadforge.models import Pipeline, System, TestPack
from threadforge.routing import ensure_routes, has_invented_ends
from threadforge.tables import (
    B16_5_PT_CITE,
    B31_3_345_4_2_CITE,
    HYDROTEST_MEDIUM,
    HYDROTEST_MEDIUM_CITE,
    b31_3_345_4_2_test_pressure,
    infer_flange_class,
)

ISOLATION_CLASSES = frozenset(
    {
        "VALVE-ISOLATION",
        "BLIND",
        "SPEC-BREAK",
        "SPECBREAK",
        "PIPINGSPECBREAK",
        "BLINDFLANGE",
        "VALVE-GATE",
    }
)

TEST_TEMP_C = 21.0


def _norm_class(value: str | None) -> str:
    return (value or "").upper().replace(" ", "").replace("_", "-")


def is_isolation_tag(graph: TopologyGraph, tag_id: str) -> bool:
    tag = graph.tags.get(tag_id)
    cls = _norm_class(tag.engineering.component_class if tag else "")
    name = (tag.name if tag else tag_id).upper()
    rec = graph.spec_breaks.get(tag_id) or graph.piping_components.get(tag_id)
    rec_cls = _norm_class((rec or {}).get("component_class"))
    if cls in ISOLATION_CLASSES or rec_cls in ISOLATION_CLASSES:
        return True
    if "BLIND" in name or "SPEC-BREAK" in name or "SPECBREAK" in cls:
        return True
    return tag_id in graph.spec_breaks


def _first_number(values: Iterable[Any]) -> float | None:
    """The first value that is a number; a drawing leaves fields blank or writes n/a in them."""
    for raw in values:
        try:
            return float(raw)
        except (TypeError, ValueError):
            continue
    return None


def pipe_design_pressure(pipe: Pipeline) -> float | None:
    meta = pipe.metadata or {}
    return _first_number([meta.get(key) for key in ("DesignPressure", "design_pressure", "design_pressure_barg")])


def _pipe_design_temp(graph: TopologyGraph, pipe: Pipeline) -> float | None:
    meta = pipe.metadata or {}
    keys = ("design_temp_c", "DesignTemperature", "UpperLimitDesignTemperature")
    own = _first_number([source.get(key) for key in keys for source in (meta, meta.get("generics") or {})])
    if own is not None:
        return own
    located = graph.metadata.get("nozzle_located_in") or {}
    for endpoint in (pipe.from_tag, pipe.to_tag):
        if not endpoint:
            continue
        nz = graph.nozzles.get(endpoint)
        eq_id = nz.equipment_id if nz is not None else located.get(endpoint) or endpoint
        tag = graph.tags.get(str(eq_id))
        ga_eq = ((tag.metadata or {}).get("generics") if tag else {}) or {}
        at_vessel = _first_number([ga_eq.get("UpperLimitDesignTemperature"), ga_eq.get("DesignTemperature")])
        if at_vessel is not None:
            return at_vessel
    # A line's pressure may be copied from a vessel chamber; take that chamber's temperature.
    dp = pipe_design_pressure(pipe)
    if dp is not None:
        for tag in graph.tags.values():
            ga_eq = (tag.metadata or {}).get("generics") or {}
            raw_p = ga_eq.get("UpperLimitDesignPressure")
            raw_t = ga_eq.get("UpperLimitDesignTemperature") or ga_eq.get("DesignTemperature")
            try:
                if raw_p not in (None, "") and abs(float(raw_p) - dp) < 1e-6 and raw_t not in (None, ""):
                    return float(raw_t)
            except (TypeError, ValueError):
                continue
    return None


def _pipe_flange_class(pipe: Pipeline) -> int | None:
    meta = pipe.metadata or {}
    raw = meta.get("flange_class") or meta.get("rating")
    if raw in (None, ""):
        return None
    try:
        return int(str(raw).replace("#", "").replace("CL", "").replace("Class", "").strip())
    except (TypeError, ValueError):
        return None


def line_flange_class(graph: TopologyGraph, pipe: Pipeline) -> tuple[int, str]:
    """Flange class of a line and where it comes from.

    ``declared`` on the line, ``inferred`` as the lowest B16.5 class that carries its
    design pressure at its design temperature, or ``assumed`` 150 when neither is known.
    """
    declared = _pipe_flange_class(pipe)
    if declared is not None:
        return declared, "declared"
    pressure = pipe_design_pressure(pipe)
    if pressure is None:
        return 150, "assumed"
    temperature = _pipe_design_temp(graph, pipe)
    return infer_flange_class(pressure, TEST_TEMP_C if temperature is None else temperature), "inferred"


def high_low_points(points: list[tuple[float, float, float]]) -> dict[str, list[dict[str, float]]]:
    """High-point vents and low-point drains = global Z max / min on the polyline."""
    vents: list[dict[str, float]] = []
    drains: list[dict[str, float]] = []
    if not points:
        return {"vents": vents, "drains": drains}
    zmax = max(p[2] for p in points)
    zmin = min(p[2] for p in points)
    seen_hi: set[tuple[float, float, float]] = set()
    seen_lo: set[tuple[float, float, float]] = set()
    for i, (x, y, z) in enumerate(points):
        key = (x, y, z)
        if abs(z - zmax) <= 1e-9 and key not in seen_hi:
            seen_hi.add(key)
            vents.append({"x": x, "y": y, "z": z, "index": float(i)})
        if abs(z - zmin) <= 1e-9 and key not in seen_lo:
            seen_lo.add(key)
            drains.append({"x": x, "y": y, "z": z, "index": float(i)})
    return {"vents": vents, "drains": drains}


def pack_elevations(graph: TopologyGraph, member_lines: list[str]) -> dict[str, Any]:
    """High and low points of a pack, from the routes its lines really have.

    A line whose ends the source does not place in space is routed through
    made-up coordinates, and a tee's position is its place on the flat sheet.
    Such lines are left out and named, because a vent put at an invented
    elevation is worse than none.
    """
    points: list[tuple[float, float, float]] = []
    unknown: list[str] = []
    for lid in member_lines:
        route = graph.routes.get(lid) or {}
        if not route.get("points") or has_invented_ends(route) or route["geometry_source"] == "tee_stub":
            unknown.append(lid)
            continue
        points += [(float(p["x"]), float(p["y"]), float(p["z"])) for p in route["points"]]
    return {
        **high_low_points(points),
        "route_points": [{"x": x, "y": y, "z": z} for x, y, z in points],
        "elevation_status": "unavailable" if not points else "partial" if unknown else "routed",
        "lines_without_elevation": unknown,
    }


def _expand_members(graph: TopologyGraph, sys: System) -> tuple[set[str], list[str], list[str]]:
    member_tags: set[str] = set(sys.boundary_tags)
    frontier = list(sys.boundary_tags)
    seen_edges: set[str] = set()
    boundaries: list[str] = []
    while frontier:
        cur = frontier.pop()
        for edge in graph.from_tos.values():
            if edge.id in seen_edges:
                continue
            other = None
            if edge.from_id == cur:
                other = edge.to_id
            elif edge.to_id == cur:
                other = edge.from_id
            if other is None:
                continue
            seen_edges.add(edge.id)
            member_tags.add(other)
            if is_isolation_tag(graph, other) or (edge.metadata or {}).get("spec_break"):
                boundaries.append(other)
                continue
            frontier.append(other)
    member_lines: list[str] = []
    for pipe in graph.pipelines.values():
        if pipe.from_tag in member_tags or pipe.to_tag in member_tags or pipe.id in member_tags:
            member_lines.append(pipe.id)
            for cid in pipe.component_tags:
                member_tags.add(cid)
                if is_isolation_tag(graph, cid):
                    boundaries.append(cid)
            if pipe.from_tag:
                member_tags.add(pipe.from_tag)
            if pipe.to_tag:
                member_tags.add(pipe.to_tag)
    member_tags = {t for t in member_tags if t in graph.tags or t in graph.nozzles or t in graph.pipelines}
    return member_tags, member_lines, sorted(set(boundaries))


def build_hydrotest_packs(graph: TopologyGraph) -> list[TestPack]:
    """One pack per system; stop at isolation / blind / spec break."""
    ensure_routes(graph)
    packs: list[TestPack] = []
    for sys in graph.systems.values():
        member_tags, member_lines, boundaries = _expand_members(graph, sys)
        design_p: float | None = None
        design_t: float | None = None
        flange_cls: int | None = None
        service = sys.service
        for lid in member_lines:
            pipe = graph.pipelines[lid]
            if design_p is None:
                design_p = pipe_design_pressure(pipe)
            if design_t is None:
                design_t = _pipe_design_temp(graph, pipe)
            if flange_cls is None:
                flange_cls = _pipe_flange_class(pipe)
            if not service:
                service = pipe.service
        meta: dict[str, Any] = {
            "boundary": list(sys.boundary_tags),
            "boundary_stops": boundaries,
            "member_lines": member_lines,
            "citation": B31_3_345_4_2_CITE,
            "pt_table": B16_5_PT_CITE,
            "medium_cite": HYDROTEST_MEDIUM_CITE,
            "test_medium": HYDROTEST_MEDIUM,
            **pack_elevations(graph, member_lines),
        }
        if design_p is not None:
            t_des = float(design_t) if design_t is not None else TEST_TEMP_C
            calc = b31_3_345_4_2_test_pressure(
                design_p, t_des, TEST_TEMP_C, flange_class=flange_cls
            )
            meta.update(calc)
            meta["service"] = service
            if flange_cls is None:
                meta["flange_class_source"] = "inferred_b16_5_pt"
            else:
                meta["flange_class_source"] = "declared"
        else:
            meta["test_pressure_status"] = "missing_design_pressure"
        packs.append(
            TestPack(
                id=f"TP-{sys.id}",
                name=f"Test Pack {sys.name}",
                system_id=sys.id,
                tags=sorted(member_tags),
                status="draft",
                metadata=meta,
            )
        )
    graph.metadata["hydrotest_packs"] = [p.id for p in packs]
    return packs
