"""Piping routes: shared A* geometry with Manhattan fallback + supports.

Primary entry: ``generate_routes_astar`` → ``graph.routes`` (single geometry).
``route_pipeline`` is Manhattan-only and may be called solely as A* fallback
(``accuracy="manhattan_fallback"``) or for fabricated endpoints.

Accuracy limits (see WALLS.md):
- Shared routes are axis-aligned polylines between nozzle/equipment points.
- Obstacle-aware A* uses equipment AABBs + prior capsules; no B-rep solids.
- No stress analysis or spec-driven elbow catalogues in the router itself.
- Coordinates from nozzle XYZ (fabricated flag when missing).
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Callable
from itertools import pairwise
from typing import Any

from eng_common.pipe_sizes import nominal_bore_mm, outside_diameter_mm
from threadforge.graph import TopologyGraph
from threadforge.models import ArtefactDescriptor, ArtefactKind, DesignVolume, Pipeline
from threadforge.tables import support_span_m as table_support_span


def _aid(prefix: str) -> str:
    import uuid

    return f"{prefix}-{uuid.uuid4().hex[:8]}"


Point3 = tuple[float, float, float]



def fitting_stub_xyz(graph: TopologyGraph, tag_id: str | None) -> Point3 | None:
    """Tee/cross stub Location — branch routes start here, not at a nozzle."""
    if not tag_id:
        return None
    br = graph.branches.get(tag_id)
    if not br:
        return None
    xyz = br.get("xyz")
    if not xyz:
        for stub in br.get("stubs") or []:
            if stub.get("role") == "branch" and stub.get("xyz"):
                xyz = stub["xyz"]
                break
            if stub.get("xyz"):
                xyz = stub["xyz"]
                break
    if not xyz or len(xyz) < 2:
        return None
    z = float(xyz[2]) if len(xyz) > 2 and xyz[2] is not None else 5.0
    return (float(xyz[0]), float(xyz[1]), z)


def nozzle_xyz_explicit(graph: TopologyGraph, nozzle_or_tag_id: str | None) -> Point3 | None:
    """Return XYZ only when the nozzle record itself carries coordinates."""
    if not nozzle_or_tag_id:
        return None
    nz = graph.nozzles.get(nozzle_or_tag_id)
    if nz and nz.x is not None and nz.y is not None and nz.z is not None:
        return (float(nz.x), float(nz.y), float(nz.z))
    return None

def nozzle_point(graph: TopologyGraph, nozzle_or_tag_id: str | None) -> Point3 | None:
    """Resolve a tag/nozzle id to a 3D point."""
    if not nozzle_or_tag_id:
        return None
    nz = graph.nozzles.get(nozzle_or_tag_id)
    if nz and nz.x is not None and nz.y is not None and nz.z is not None:
        return (float(nz.x), float(nz.y), float(nz.z))
    # Equipment centroid from volume or bounds
    tag = graph.tags.get(nozzle_or_tag_id)
    eq_id = None
    if nz:
        eq_id = nz.equipment_id
    elif tag and tag.metadata.get("equipment_id"):
        eq_id = tag.metadata["equipment_id"]
    elif nozzle_or_tag_id in graph.equipment:
        eq_id = nozzle_or_tag_id
    if eq_id and eq_id in graph.equipment:
        eq = graph.equipment[eq_id]
        if eq.volume_id and eq.volume_id in graph.volumes:
            v = graph.volumes[eq.volume_id]
            return _volume_centroid(v)
        t = graph.tags.get(eq_id)
        if t and t.geometry_bounds:
            b = t.geometry_bounds
            return (
                (b.get("xmin", 0) + b.get("xmax", 0)) / 2.0 / 10.0,  # sheet px → rough m
                (b.get("ymin", 0) + b.get("ymax", 0)) / 2.0 / 10.0,
                5.0,
            )
    if tag and tag.volume_id and tag.volume_id in graph.volumes:
        return _volume_centroid(graph.volumes[tag.volume_id])
    return None


def _volume_centroid(v: DesignVolume) -> Point3:
    return (
        (v.xmin + v.xmax) / 2.0,
        (v.ymin + v.ymax) / 2.0,
        (v.zmin + v.zmax) / 2.0,
    )


def manhattan_route(start: Point3, end: Point3, prefer_order: str = "xyz") -> list[Point3]:
    """Build an orthogonal polyline from start to end (up to 4 points).

    prefer_order: permutation of x/y/z indicating bend priority.
    """
    if start == end:
        return [start]
    sx, sy, sz = start
    ex, ey, ez = end
    pts: list[Point3] = [start]
    order = prefer_order.lower()
    cur = [sx, sy, sz]
    target = [ex, ey, ez]
    axis_map = {"x": 0, "y": 1, "z": 2}
    for axis in order:
        i = axis_map[axis]
        if abs(cur[i] - target[i]) > 1e-9:
            cur = list(cur)
            cur[i] = target[i]
            pts.append((cur[0], cur[1], cur[2]))
    if pts[-1] != end:
        pts.append(end)
    # Deduplicate consecutive identical points
    cleaned: list[Point3] = [pts[0]]
    for p in pts[1:]:
        if p != cleaned[-1]:
            cleaned.append(p)
    return cleaned


def polyline_length(points: list[Point3]) -> float:
    total = 0.0
    for a, b in pairwise(points):
        total += math.sqrt(sum((b[i] - a[i]) ** 2 for i in range(3)))
    return total


def interval_supports(
    points: list[Point3],
    spacing: float = 3.0,
) -> list[dict[str, Any]]:
    """Place supports along the route at a regular interval."""
    if len(points) < 2 or spacing <= 0:
        return []
    supports: list[dict[str, Any]] = []
    dist_accum = 0.0
    next_at = spacing
    for a, b in pairwise(points):
        seg_len = math.sqrt(sum((b[i] - a[i]) ** 2 for i in range(3)))
        if seg_len < 1e-9:
            continue
        while next_at <= dist_accum + seg_len:
            t = (next_at - dist_accum) / seg_len
            pos = tuple(a[i] + t * (b[i] - a[i]) for i in range(3))
            supports.append(
                {
                    "id": f"SUP-{len(supports)+1:03d}",
                    "type": "interval",
                    "xyz": list(pos),
                    "station_m": round(next_at, 3),
                    "note": "Support at a regular interval — no load calculation behind it",
                }
            )
            next_at += spacing
        dist_accum += seg_len
    return supports


def has_invented_ends(route: dict[str, Any]) -> bool:
    """True when the drawing places at most one end of the line in space."""
    return route.get("geometry_source") == "fabricated" or bool(route.get("invented_ends"))


def route_pipeline(
    graph: TopologyGraph,
    pipe: Pipeline,
    support_spacing: float = 3.0,
) -> dict[str, Any]:
    """Compute Manhattan route + supports for one pipeline.

    If either endpoint lacks explicit nozzle XYZ, geometry is marked
    ``fabricated`` / ``degraded`` (never silent). Fallback coordinates may
    still be produced for sketching, but downstream artefacts must carry the flag.
    """
    start_stub = fitting_stub_xyz(graph, pipe.from_tag)
    end_stub = fitting_stub_xyz(graph, pipe.to_tag)
    start_explicit = start_stub or nozzle_xyz_explicit(graph, pipe.from_tag)
    end_explicit = end_stub or nozzle_xyz_explicit(graph, pipe.to_tag)
    fabricated = (start_explicit is None or end_explicit is None) and not (start_stub or end_stub)

    start = start_explicit if start_explicit is not None else nozzle_point(graph, pipe.from_tag)
    end = end_explicit if end_explicit is not None else nozzle_point(graph, pipe.to_tag)
    if start is None:
        start = (0.0, 0.0, 5.0)
        fabricated = True
    if end is None:
        end = (start[0] + 10.0, start[1] + 5.0, start[2])
        fabricated = True
    if start == end:
        # Degenerate — nudge fabricated end so artefacts have a segment
        end = (start[0] + 1.0, start[1], start[2])
        fabricated = True

    points = manhattan_route(start, end, prefer_order="xzy")
    length = polyline_length(points)
    supports = supports_by_span(points, nominal_bore=pipe.nominal_bore)
    if support_spacing != 3.0:
        # explicit override still honoured via interval merge
        supports = interval_supports(points, spacing=support_spacing) + [
            s for s in supports if s.get("type") in {"near_bend", "near_nozzle"}
        ]
    out: dict[str, Any] = {
        "line_id": pipe.id,
        "line_number": pipe.line_number,
        "from": pipe.from_tag,
        "to": pipe.to_tag,
        "nominal_bore": pipe.nominal_bore,
        "points": [{"x": p[0], "y": p[1], "z": p[2]} for p in points],
        "length_m": round(length, 3),
        "supports": supports,
        "accuracy": "manhattan_fallback",
        "limits": (
            "Manhattan orthogonal fallback (or fabricated endpoints); "
            "prefer shared A* graph.routes for artefacts. "
            "Coordinates from nozzle XYZ or volume centroids."
        ),
    }
    out["invented_ends"] = [
        end for end, xyz in (("from", start_explicit), ("to", end_explicit)) if xyz is None
    ]
    if start_stub:
        out["start_source"] = "tee_stub"
    if end_stub:
        out["end_source"] = "tee_stub"
    if start_stub or end_stub:
        out["status"] = "ok"
        out["geometry_source"] = "tee_stub"
        out["accuracy"] = "tee_stub"
    elif fabricated:
        out["status"] = "degraded"
        out["geometry_source"] = "fabricated"
        out["accuracy"] = "fabricated_fallback"
    else:
        out["status"] = "ok"
        out["geometry_source"] = "nozzle_xyz"
    return out


def generate_routes(graph: TopologyGraph, support_spacing: float = 3.0) -> ArtefactDescriptor:
    """Generate routes for all pipelines (A* obstacle-aware; Manhattan fallback)."""
    return generate_routes_astar(graph, support_spacing=support_spacing)


def generate_supports_from_routes(graph: TopologyGraph, support_spacing: float = 3.0) -> ArtefactDescriptor:
    ensure_routes(graph, support_spacing=support_spacing)
    all_supports = []
    for r in graph.routes.values():
        for s in r.get("supports", []):
            all_supports.append({**s, "line_id": r["line_id"], "line_number": r["line_number"]})
    return ArtefactDescriptor(
        id=_aid("SUP"),
        kind=ArtefactKind.SUPPORTS,
        status="ready" if all_supports else "stub",
        related_lines=list(graph.pipelines.keys()),
        payload={
            "supports": all_supports,
            "count": len(all_supports),
            "spacing_m": support_spacing,
            "note": "Supports at regular intervals — not load-rated",
        },
        message=f"{len(all_supports)} supports",
    )


# ---------------------------------------------------------------------------
# D3 — Obstacle-aware A* routing
# ---------------------------------------------------------------------------


def _bore_rank(nominal_bore: str | None) -> float:
    return nominal_bore_mm(nominal_bore)


def equipment_aabb(graph: TopologyGraph, eq_id: str, pad: float = 0.25) -> tuple[float, float, float, float, float, float] | None:
    """Return (xmin,ymin,zmin,xmax,ymax,zmax) for equipment body, metres.

    Built from nozzle cluster centroid with a body radius that deliberately
    excludes nozzle tips (so routing may leave/enter at nozzles).
    """
    eq = graph.equipment.get(eq_id)
    if not eq:
        return None
    nozzle_pts = []
    for nid in eq.nozzles:
        nz = graph.nozzles.get(nid)
        if nz and nz.x is not None and nz.y is not None and nz.z is not None:
            nozzle_pts.append((float(nz.x), float(nz.y), float(nz.z)))
    if len(nozzle_pts) >= 1:
        cx = sum(p[0] for p in nozzle_pts) / len(nozzle_pts)
        cy = sum(p[1] for p in nozzle_pts) / len(nozzle_pts)
        cz = sum(p[2] for p in nozzle_pts) / len(nozzle_pts)
        # Body is inward from nozzles: 0.6 m cube around centroid, shrunk so nozzles sit outside
        body = 0.6
        return (cx - body, cy - body, cz - body, cx + body, cy + body, cz + body)
    if eq.volume_id and eq.volume_id in graph.volumes:
        v = graph.volumes[eq.volume_id]
        cx, cy, cz = _volume_centroid(v)
        body = 1.0
        return (cx - body, cy - body, cz - body, cx + body, cy + body, cz + body)
    return None


def collect_obstacles(
    graph: TopologyGraph,
    exclude_line: str | None = None,
    prior_routes: list[dict[str, Any]] | None = None,
    clearance: float = 0.05,
    exclude_equipment: set[str] | None = None,
) -> dict[str, Any]:
    """Build obstacle set: equipment AABBs + prior pipe capsules."""
    exclude_equipment = exclude_equipment or set()
    aabbs: list[tuple[float, float, float, float, float, float]] = []
    for eq_id in graph.equipment:
        if eq_id in exclude_equipment:
            continue
        box = equipment_aabb(graph, eq_id)
        if box:
            aabbs.append(box)
    capsules: list[dict[str, Any]] = []
    for r in prior_routes or []:
        if r.get("line_id") == exclude_line:
            continue
        pts = [(p["x"], p["y"], p["z"]) for p in r.get("points") or []]
        radius = outside_diameter_mm(r.get("nominal_bore")) / 2000.0 + clearance
        for a, b in pairwise(pts):
            capsules.append({"a": a, "b": b, "radius": radius, "line_id": r.get("line_id")})
    volumes = [v for v in graph.volumes.values()]
    ifc = (graph.metadata or {}).get("ifc_obstacles") or {}
    for box in ifc.get("aabbs") or []:
        aabbs.append((float(box[0]), float(box[1]), float(box[2]), float(box[3]), float(box[4]), float(box[5])))
    for cap in ifc.get("capsules") or []:
        capsules.append(cap)
    out: dict[str, Any] = {"aabbs": aabbs, "capsules": capsules, "volumes": volumes}
    rack = (graph.metadata or {}).get("rack") or {}
    if rack.get("enforce"):
        from threadforge.rack import rack_tier_z, rack_xy_aabb

        out["preferred_z"] = None  # filled per-line in route_pipeline_astar
        out["rack_aabb"] = rack_xy_aabb(graph)
        out["tier_weight"] = float(rack.get("tier_weight") or 4.0)
        out["rack_tier_z_fn"] = rack_tier_z
    return out


def _point_in_aabb(p: Point3, box: tuple[float, float, float, float, float, float]) -> bool:
    return box[0] <= p[0] <= box[3] and box[1] <= p[1] <= box[4] and box[2] <= p[2] <= box[5]


def _axis_segment_hits_aabb(a: Point3, b: Point3, box: tuple[float, float, float, float, float, float]) -> bool:
    """Exact test for an axis-aligned segment against a closed AABB.

    A* moves along one axis per step, so a box thinner than the grid can sit
    entirely between two nodes; checking the nodes alone lets the route pass
    straight through it. The segment hits the box when, on every axis, the
    segment's extent overlaps the box's (boundaries count, as in _point_in_aabb).
    """
    for i in range(3):
        lo, hi = (a[i], b[i]) if a[i] <= b[i] else (b[i], a[i])
        if hi < box[i] or lo > box[i + 3]:
            return False
    return True


def segment_aabb_distance(
    a: Point3, b: Point3, box: tuple[float, float, float, float, float, float]
) -> tuple[float, Point3]:
    """Exact distance from segment a–b to a closed AABB, and the nearest point on the segment.

    The squared distance is convex along the segment and quadratic between the
    points where it crosses one of the six face planes, so each piece has its
    minimum at an end or where its derivative is zero.
    """
    d = (b[0] - a[0], b[1] - a[1], b[2] - a[2])

    def at(t: float) -> Point3:
        return (a[0] + t * d[0], a[1] + t * d[1], a[2] + t * d[2])

    def distance(p: Point3) -> float:
        return math.sqrt(sum(max(box[i] - p[i], 0.0, p[i] - box[i + 3]) ** 2 for i in range(3)))

    breaks = {0.0, 1.0}
    for i in range(3):
        if d[i]:
            breaks.update(t for t in ((box[i] - a[i]) / d[i], (box[i + 3] - a[i]) / d[i]) if 0.0 < t < 1.0)
    candidates = sorted(breaks)
    for t0, t1 in pairwise(list(candidates)):
        middle = at((t0 + t1) / 2.0)
        slope = curvature = 0.0
        for i in range(3):
            if middle[i] < box[i]:
                face = box[i]
            elif middle[i] > box[i + 3]:
                face = box[i + 3]
            else:
                continue
            slope += (a[i] - face) * d[i]
            curvature += d[i] * d[i]
        if curvature:
            candidates.append(min(max(-slope / curvature, t0), t1))
    nearest = min((at(t) for t in candidates), key=distance)
    return distance(nearest), nearest


def segment_distance(
    p1: Point3, q1: Point3, p2: Point3, q2: Point3
) -> tuple[float, Point3, Point3]:
    """Closest points between segments p1–q1 and p2–q2 (Ericson,
    Real-Time Collision Detection, §5.1.9).

    Returns (distance, closest_on_1, closest_on_2).
    """
    # Direction vectors
    d1 = (q1[0] - p1[0], q1[1] - p1[1], q1[2] - p1[2])
    d2 = (q2[0] - p2[0], q2[1] - p2[1], q2[2] - p2[2])
    r = (p1[0] - p2[0], p1[1] - p2[1], p1[2] - p2[2])
    a = d1[0] * d1[0] + d1[1] * d1[1] + d1[2] * d1[2]
    e = d2[0] * d2[0] + d2[1] * d2[1] + d2[2] * d2[2]
    f = d2[0] * r[0] + d2[1] * r[1] + d2[2] * r[2]
    eps = 1e-12

    if a <= eps and e <= eps:
        # both segments degenerate to points
        c1, c2 = p1, p2
    elif a <= eps:
        s = 0.0
        t = max(0.0, min(1.0, f / e))
        c1 = p1
        c2 = (p2[0] + t * d2[0], p2[1] + t * d2[1], p2[2] + t * d2[2])
    else:
        c = d1[0] * r[0] + d1[1] * r[1] + d1[2] * r[2]
        if e <= eps:
            t = 0.0
            s = max(0.0, min(1.0, -c / a))
        else:
            b = d1[0] * d2[0] + d1[1] * d2[1] + d1[2] * d2[2]
            denom = a * e - b * b
            if denom > eps:
                s = max(0.0, min(1.0, (b * f - c * e) / denom))
            else:
                s = 0.0
            t = (b * s + f) / e
            if t < 0.0:
                t = 0.0
                s = max(0.0, min(1.0, -c / a))
            elif t > 1.0:
                t = 1.0
                s = max(0.0, min(1.0, (b - c) / a))
        c1 = (p1[0] + s * d1[0], p1[1] + s * d1[1], p1[2] + s * d1[2])
        c2 = (p2[0] + t * d2[0], p2[1] + t * d2[1], p2[2] + t * d2[2])

    dx, dy, dz = c1[0] - c2[0], c1[1] - c2[1], c1[2] - c2[2]
    dist = math.sqrt(dx * dx + dy * dy + dz * dz)
    return dist, c1, c2


def _manhattan(a: Point3, b: Point3) -> float:
    return abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])


def _capsule_clearance(p: Point3, capsules: list[dict[str, Any]], grid: float = 0.0) -> float:
    """Min distance from point to any capsule surface (negative = penetration).

    When ``grid`` > 0, inflate radius to at least ~0.6·grid, so that a route on
    grid points keeps some distance. What lies between two of them is not seen
    here; route_astar measures the whole step.
    """
    best = 1e9
    for cap in capsules:
        rad = cap["radius"]
        if grid > 0:
            rad = max(rad, grid * 0.6)
        d = _point_segment_distance(p, cap["a"], cap["b"]) - rad
        if d < best:
            best = d
    return best


def _point_segment_distance(p: Point3, a: Point3, b: Point3) -> float:
    ax, ay, az = a
    bx, by, bz = b
    px, py, pz = p
    vx, vy, vz = bx - ax, by - ay, bz - az
    leng2 = vx * vx + vy * vy + vz * vz
    if leng2 < 1e-18:
        return math.sqrt((px - ax) ** 2 + (py - ay) ** 2 + (pz - az) ** 2)
    t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy + (pz - az) * vz) / leng2))
    qx, qy, qz = ax + t * vx, ay + t * vy, az + t * vz
    return math.sqrt((px - qx) ** 2 + (py - qy) ** 2 + (pz - qz) ** 2)


#: Two ends this close on an axis, in metres, are in line: no two elbows make so small a step.
IN_LINE_M = 0.003


def _axis_lines(start: float, end: float, grid: float) -> tuple[int, int, Callable[[int], float]]:
    """The grid on one axis, with a line through each end: their numbers, and where line k is.

    The line nearest an end is moved onto it. A nozzle rarely sits on the grid,
    and a route that is squared up only from the first grid point on would reach
    it at a slant. When one line is nearest to both ends, it becomes two.
    """
    first, last = round(start / grid), round(end / grid)
    if abs(start - end) <= IN_LINE_M:
        return first, first, lambda k: start if k == first else k * grid
    if first != last:
        own = {first: start, last: end}
        return first, last, lambda k: own.get(k, k * grid)

    low, high = min(start, end), max(start, end)

    def line(k: int) -> float:
        if k == first:
            return low
        return high if k == first + 1 else (k if k < first else k - 1) * grid

    return first + (start > end), first + (end > start), line


def _with_line(
    at: float, first: int, last: int, line: Callable[[int], float], grid: float
) -> tuple[int, int, Callable[[int], float]]:
    """The same lines with one more at ``at``, unless there is one already."""
    below = math.floor(at / grid) + 2
    while line(below) > at + IN_LINE_M:
        below -= 1
    if abs(line(below) - at) <= IN_LINE_M:
        return first, last, line

    def with_it(k: int) -> float:
        if k <= below:
            return line(k)
        return at if k == below + 1 else line(k - 1)

    return first + (first > below), last + (last > below), with_it


def route_astar(
    start: Point3,
    end: Point3,
    obstacles: dict[str, Any] | None = None,
    grid: float = 0.5,
    clearance: float = 0.05,
    bend_penalty: float = 0.75,
    max_expansions: int = 80000,
    drain_monotonic: bool = False,
) -> dict[str, Any]:
    """3D grid A* with 6-connected Manhattan moves and bend penalty.

    Every leg runs along an axis, up to both ends; see :func:`_axis_lines`.
    Obstacles: equipment AABBs and prior capsules (hard, kept ``clearance`` away
    from the route's centreline all along each step), volume exterior as soft
    cost. Returns points + accuracy.
    """
    obstacles = obstacles or {"aabbs": [], "capsules": [], "volumes": []}
    aabbs = [
        (b[0] - clearance, b[1] - clearance, b[2] - clearance, b[3] + clearance, b[4] + clearance, b[5] + clearance)
        for b in obstacles.get("aabbs") or []
    ]
    capsules = obstacles.get("capsules") or []
    # Each capsule with how near a centreline may come, the box around that, and
    # whether the route starts or ends inside it: at a tee, or at a crowded nozzle.
    pipes: list[tuple[Point3, Point3, float, tuple[float, float, float, float, float, float], bool, bool]] = []
    for cap in capsules:
        p, q, reach = cap["a"], cap["b"], cap["radius"] + clearance
        lo = [min(u, v) - reach for u, v in zip(p, q, strict=True)]
        hi = [max(u, v) + reach for u, v in zip(p, q, strict=True)]
        starts, ends = (_point_segment_distance(at, p, q) < reach for at in (start, end))
        pipes.append((p, q, reach, (lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]), starts, ends))
    volumes = obstacles.get("volumes") or []
    preferred_z = obstacles.get("preferred_z")

    (x0, x1, x_at), (y0, y1, y_at), (z0, z1, z_at) = (
        _axis_lines(a, b, grid) for a, b in zip(start, end, strict=True)
    )
    if preferred_z is not None:
        z0, z1, z_at = _with_line(float(preferred_z), z0, z1, z_at, grid)
    start_g, end_g = (x0, y0, z0), (x1, y1, z1)

    def dequant(g: tuple[int, int, int]) -> Point3:
        return (x_at(g[0]), y_at(g[1]), z_at(g[2]))

    if start_g == end_g:
        return {"points": [start, end], "accuracy": "astar", "expansions": 0}

    allow = {start_g, end_g}

    def blocked(g: tuple[int, int, int]) -> bool:
        if g in allow:
            return False
        p = dequant(g)
        for box in aabbs:
            if _point_in_aabb(p, box):
                return True
        if _capsule_clearance(p, capsules, grid=grid) < 0:
            return True
        return False

    def edge_blocked(a_g: tuple[int, int, int], b_g: tuple[int, int, int]) -> bool:
        a, b = dequant(a_g), dequant(b_g)
        for box in aabbs:
            # A route may start or end at a nozzle inside its own (padded)
            # equipment box; the box holding an allowed endpoint cannot block
            # the step that leaves or reaches it.
            if (a_g in allow and _point_in_aabb(a, box)) or (b_g in allow and _point_in_aabb(b, box)):
                continue
            if _axis_segment_hits_aabb(a, b, box):
                return True
        # The same for the pipes: the lines are up to two grids apart, and one can lie between them.
        for p, q, reach, around, starts, ends in pipes:
            if not _axis_segment_hits_aabb(a, b, around):
                continue
            near = segment_distance(a, b, p, q)[0]
            if near >= reach:
                continue
            # A route that starts or ends that near may go away from the pipe, or come to it.
            if (starts and near >= _point_segment_distance(a, p, q) - 1e-9) or (
                ends and near >= _point_segment_distance(b, p, q) - 1e-9
            ):
                continue
            return True
        return False

    rack_aabb = obstacles.get("rack_aabb")
    tier_weight = float(obstacles.get("tier_weight") or 4.0)

    def soft_cost(g: tuple[int, int, int]) -> float:
        p = dequant(g)
        cost = 0.0
        # Prefer staying inside some design volume
        if volumes:
            inside = any(
                v.xmin <= p[0] <= v.xmax and v.ymin <= p[1] <= v.ymax and v.zmin <= p[2] <= v.zmax
                for v in volumes
            )
            if not inside:
                cost += 2.0 * grid
        if preferred_z is not None:
            # Global Z bias so A* cannot dodge the rack XY to skip the tier.
            in_rack = True
            if rack_aabb is not None:
                xmin, ymin, xmax, ymax = rack_aabb[0], rack_aabb[1], rack_aabb[2], rack_aabb[3]
                in_rack = xmin <= p[0] <= xmax and ymin <= p[1] <= ymax
            cost += abs(p[2] - float(preferred_z)) * (tier_weight if in_rack else tier_weight * 0.75)
        return cost

    # node: (f, g_cost, gx,gy,gz, parent_dir)
    # parent_dir: 0=none, 1=±x, 2=±y, 3=±z
    open_heap: list[tuple[float, float, int, int, int, int]] = []
    heapq.heappush(open_heap, (0.0, 0.0, start_g[0], start_g[1], start_g[2], 0))
    came_from: dict[tuple[int, int, int], tuple[int, int, int]] = {}
    g_score: dict[tuple[int, int, int], float] = {start_g: 0.0}
    expansions = 0
    neighbors = [(1, 0, 0, 1), (-1, 0, 0, 1), (0, 1, 0, 2), (0, -1, 0, 2), (0, 0, 1, 3), (0, 0, -1, 3)]

    found = False
    while open_heap and expansions < max_expansions:
        f, cost, x, y, z, pdir = heapq.heappop(open_heap)
        expansions += 1
        cur = (x, y, z)
        if cur == end_g:
            found = True
            break
        if cost > g_score.get(cur, 1e18) + 1e-9:
            continue
        for dx, dy, dz, ndir in neighbors:
            nxt = (x + dx, y + dy, z + dz)
            if blocked(nxt) or edge_blocked(cur, nxt):
                continue
            parent_p, np = dequant(cur), dequant(nxt)
            # drain: non-increasing z from start toward end when end is lower
            if drain_monotonic and np[2] > parent_p[2] + 1e-9:
                continue
            step = _manhattan(parent_p, np) + soft_cost(nxt) + (bend_penalty if (pdir and pdir != ndir) else 0.0)
            tentative = cost + step
            if tentative + 1e-12 < g_score.get(nxt, 1e18):
                g_score[nxt] = tentative
                came_from[nxt] = cur
                h = _manhattan(np, dequant(end_g))
                heapq.heappush(open_heap, (tentative + h, tentative, nxt[0], nxt[1], nxt[2], ndir))

    if not found:
        pts = manhattan_route(start, end, prefer_order="xzy")
        return {
            "points": pts,
            "accuracy": "manhattan_fallback",
            "expansions": expansions,
            "status": "fallback",
        }

    # reconstruct
    path_g = [end_g]
    cur = end_g
    while cur != start_g:
        cur = came_from[cur]
        path_g.append(cur)
    path_g.reverse()
    pts = [dequant(g) for g in path_g]
    # collapse colinear grid jitter
    cleaned: list[Point3] = [pts[0]]
    for p in pts[1:]:
        if math.sqrt(sum((p[i] - cleaned[-1][i]) ** 2 for i in range(3))) > 1e-9:
            cleaned.append(p)
    # simplify colinear
    simp: list[Point3] = [cleaned[0]]
    for i in range(1, len(cleaned) - 1):
        a, b, c = simp[-1], cleaned[i], cleaned[i + 1]
        ab = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
        bc = (c[0] - b[0], c[1] - b[1], c[2] - b[2])
        cross = (
            ab[1] * bc[2] - ab[2] * bc[1],
            ab[2] * bc[0] - ab[0] * bc[2],
            ab[0] * bc[1] - ab[1] * bc[0],
        )
        if abs(cross[0]) + abs(cross[1]) + abs(cross[2]) > 1e-8:
            simp.append(b)
    simp.append(end)  # up to IN_LINE_M from the line it is reached on
    return {
        "points": simp,
        "accuracy": "astar",
        "expansions": expansions,
        "bends": len(simp) - 2,
        "status": "ok",
    }


def measure_route(
    points: list[Point3],
    nominal_bore: str | None,
    boxes: list[tuple[float, float, float, float, float, float]],
    required_clearance: float,
    is_drain: bool,
) -> dict[str, Any]:
    """What the finished route achieves, measured on its own geometry.

    ``equipment_clearance_mm`` is the gap between the pipe's outside and the
    nearest box the line does not connect to, negative when it is inside one and
    None when there is no such box. ``drains_monotonic`` is None unless the line
    is a drain.
    """
    clearance_m: float | None = None
    if boxes:
        radius = outside_diameter_mm(nominal_bore) / 2000.0
        clearance_m = min(segment_aabb_distance(a, b, box)[0] for a, b in pairwise(points) for box in boxes) - radius
    zs = [p[2] for p in points]
    falls = all(b <= a + 1e-9 for a, b in pairwise(zs))
    rises = all(b >= a - 1e-9 for a, b in pairwise(zs))
    return {
        "clearance_ok": clearance_m is None or clearance_m >= required_clearance - 1e-9,
        "equipment_clearance_mm": None if clearance_m is None else round(clearance_m * 1000.0, 1),
        "collides_equipment": clearance_m is not None and clearance_m < -1e-9,
        "drains_monotonic": (falls or rises) if is_drain else None,
    }


def route_pipeline_astar(
    graph: TopologyGraph,
    pipe: Pipeline,
    prior_routes: list[dict[str, Any]] | None = None,
    support_spacing: float = 3.0,
    grid: float = 0.5,
    clearance: float = 0.05,
) -> dict[str, Any]:
    """A*-aware route for one pipeline.

    ``route_pipeline`` is invoked only when A* fails (tagged
    ``accuracy="manhattan_fallback"``) or endpoints lack nozzle XYZ
    (fabricated_fallback). Downstream artefact generators must not call it.
    """
    start_stub = fitting_stub_xyz(graph, pipe.from_tag)
    end_stub = fitting_stub_xyz(graph, pipe.to_tag)
    start_explicit = start_stub or nozzle_xyz_explicit(graph, pipe.from_tag)
    end_explicit = end_stub or nozzle_xyz_explicit(graph, pipe.to_tag)
    fabricated = start_explicit is None or end_explicit is None
    from threadforge.rack import assign_route_tier

    tier_meta = assign_route_tier(graph, pipe.service)
    if fabricated:
        # Fabricated geometry — single call to manhattan stub, flagged.
        base = route_pipeline(graph, pipe, support_spacing=support_spacing)
        if start_stub or end_stub:
            base["accuracy"] = "tee_stub"
            base["geometry_source"] = "tee_stub"
        else:
            base["accuracy"] = "fabricated_fallback"
        base.update(tier_meta)
        return base

    start = start_explicit
    end = end_explicit
    assert start is not None and end is not None
    excl_eq: set[str] = set()
    for tid in (pipe.from_tag, pipe.to_tag):
        if not tid:
            continue
        nz = graph.nozzles.get(tid)
        if nz:
            excl_eq.add(nz.equipment_id)
        if tid in graph.equipment:
            excl_eq.add(tid)
    obstacles = collect_obstacles(
        graph,
        exclude_line=pipe.id,
        prior_routes=prior_routes,
        clearance=clearance,
        exclude_equipment=excl_eq,
    )
    if (graph.metadata or {}).get("rack", {}).get("enforce"):
        obstacles["preferred_z"] = tier_meta["rack_tier_z"]
    service = (pipe.service or "").upper()
    drain = service in {"DRAIN", "SEWER", "VENT"}
    rack_enforce = bool((graph.metadata or {}).get("rack", {}).get("enforce"))
    # Gravity-drain monotonic Z is skipped when a rack tier is enforced — the
    # line must be allowed to drop to the low tier and rise back to nozzles.
    if drain and start[2] < end[2] and not rack_enforce:
        start, end = end, start
        flipped = True
    else:
        flipped = False
    result = route_astar(
        start,
        end,
        obstacles=obstacles,
        grid=grid,
        clearance=clearance + outside_diameter_mm(pipe.nominal_bore) / 2000.0,
        drain_monotonic=drain and not rack_enforce,
    )
    if result.get("accuracy") == "manhattan_fallback":
        # Only production call site for route_pipeline as A* fallback.
        base = route_pipeline(graph, pipe, support_spacing=support_spacing)
        base["accuracy"] = "manhattan_fallback"
        base["astar_expansions"] = result.get("expansions")
        base["status"] = base.get("status", "ok")
        base.update(tier_meta)
        base_pts = [(p["x"], p["y"], p["z"]) for p in base["points"]]
        base.update(measure_route(base_pts, pipe.nominal_bore, obstacles["aabbs"], clearance, drain))
        return base

    pts = result["points"]
    if flipped:
        pts = list(reversed(pts))
    length = polyline_length(pts)
    supports = supports_by_span(pts, nominal_bore=pipe.nominal_bore)
    if support_spacing != 3.0:
        supports = interval_supports(pts, spacing=support_spacing) + [
            s for s in supports if s.get("type") in {"near_bend", "near_nozzle"}
        ]
    bend_count = int(result.get("bends") or max(0, len(pts) - 2))
    geom_src = "tee_stub" if (start_stub or end_stub) else "nozzle_xyz"
    out_ast: dict[str, Any] = {
        "line_id": pipe.id,
        "line_number": pipe.line_number,
        "from": pipe.from_tag,
        "to": pipe.to_tag,
        "nominal_bore": pipe.nominal_bore,
        "points": [{"x": p[0], "y": p[1], "z": p[2]} for p in pts],
        "length_m": round(length, 3),
        "supports": supports,
        "accuracy": "astar",
        "astar_expansions": result.get("expansions"),
        "bends": result.get("bends"),
        "bend_count": bend_count,
        "status": "ok",
        "geometry_source": geom_src,
        **measure_route(pts, pipe.nominal_bore, obstacles["aabbs"], clearance, drain),
        "limits": (
            "A* obstacle-aware orthogonal route. "
            "Coordinates from nozzle XYZ; equipment AABBs + prior capsules as obstacles."
        ),
    }
    if start_stub:
        out_ast["start_source"] = "tee_stub"
    if end_stub:
        out_ast["end_source"] = "tee_stub"
    out_ast.update(tier_meta)
    return out_ast


def generate_routes_astar(graph: TopologyGraph, support_spacing: float = 3.0, grid: float = 0.5) -> ArtefactDescriptor:
    """Route all pipelines once into graph.routes: largest bore first; drains monotonic.

    ``route_pipeline`` is used only as the A* failure fallback (accuracy=
    ``manhattan_fallback``) or for fabricated endpoints — never by downstream
    artefact generators.
    """
    pipes = list(graph.pipelines.values())

    def sort_key(p: Pipeline) -> tuple[int, float]:
        svc = (p.service or "").upper()
        # drains after pressure lines of same bore? TARGET: largest bore first, then drains
        drain = 1 if svc in {"DRAIN", "SEWER", "VENT"} else 0
        return (drain, -_bore_rank(p.nominal_bore))

    pipes_sorted = sorted(pipes, key=sort_key)
    routes: list[dict[str, Any]] = []
    graph.routes.clear()
    for p in pipes_sorted:
        # Clearance: 50 mm insulated, 25 mm bare — use bare default; insulated if service INSULATED
        clearance = 0.05 if (p.metadata or {}).get("insulated") else 0.025
        r = route_pipeline_astar(
            graph, p, prior_routes=routes, support_spacing=support_spacing, grid=grid, clearance=clearance
        )
        # Normalize length_source for quantities / audits
        if has_invented_ends(r):
            r["length_source"] = "fabricated"
        elif r.get("accuracy") == "astar":
            r["length_source"] = "astar"
        elif r.get("accuracy") == "manhattan_fallback":
            r["length_source"] = "manhattan_fallback"
        else:
            r["length_source"] = r.get("accuracy") or "unknown"
        from threadforge.supports_mss import support_types_kinematic

        pts_xyz = [(pt["x"], pt["y"], pt["z"]) for pt in r.get("points") or []]
        insulated = bool((p.metadata or {}).get("insulated") or (p.metadata or {}).get("insulation"))
        r["supports_mss"] = support_types_kinematic(pts_xyz, nominal_bore=p.nominal_bore, insulated=insulated)
        from threadforge.flexibility import design_temp_of, screen_line

        r["flex_screen"] = screen_line(pts_xyz, p.nominal_bore, design_temp_of(p))
        routes.append(r)
        graph.routes[p.id] = r
    total_len = sum(r["length_m"] for r in routes)
    return ArtefactDescriptor(
        id=_aid("RTE"),
        kind=ArtefactKind.ROUTES,
        status="ready",
        related_lines=[r["line_id"] for r in routes],
        payload={
            "routes": routes,
            "total_length_m": round(total_len, 3),
            "note": "A* obstacle-aware routes (Manhattan fallback if search fails)",
            "router": "astar",
        },
        message=f"A* routed {len(routes)} lines ({total_len:.1f} m)",
    )


def ensure_routes(
    graph: TopologyGraph,
    support_spacing: float = 3.0,
    grid: float = 0.5,
    force: bool = False,
) -> dict[str, dict[str, Any]]:
    """Populate graph.routes once (idempotent unless force or incomplete)."""
    if (
        force
        or not graph.routes
        or any(lid not in graph.routes for lid in graph.pipelines)
    ):
        generate_routes_astar(graph, support_spacing=support_spacing, grid=grid)
    return graph.routes


def get_route(graph: TopologyGraph, line_id: str) -> dict[str, Any]:
    """Return the shared RouteResult for line_id (generates all routes if needed)."""
    ensure_routes(graph)
    if line_id not in graph.routes:
        raise KeyError(f"No route for line_id={line_id!r}")
    return graph.routes[line_id]


def supports_by_span(
    points: list[Point3],
    nominal_bore: str | None = None,
    extra_near_bends_m: float = 0.5,
) -> list[dict[str, Any]]:
    """Place supports by MSS SP-58 span, plus within 0.5 m of bends and ends (nozzles)."""
    span = table_support_span(nominal_bore)
    supports = interval_supports(points, spacing=span)
    # Extra near bends and nozzles (route ends)
    extras: list[dict[str, Any]] = []
    # ends
    for idx, p in enumerate((points[0], points[-1]) if points else []):
        extras.append({
            "id": f"SUP-END-{idx+1}",
            "type": "near_nozzle",
            "xyz": list(p),
            "station_m": 0.0 if idx == 0 else round(polyline_length(points), 3),
            "note": "Support within 0.5 m of nozzle — MSS SP-58 practice",
        })
    # bends
    for i in range(1, len(points) - 1):
        extras.append({
            "id": f"SUP-BEND-{i}",
            "type": "near_bend",
            "xyz": list(points[i]),
            "station_m": None,
            "note": f"Support within {extra_near_bends_m} m of bend",
        })
    # merge unique by proximity
    all_s = supports + extras
    return all_s
