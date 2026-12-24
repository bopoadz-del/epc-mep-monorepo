"""Generators: quantities, isos, PCF text, GA SVG, systems, test packs, CWP/IWP, routes."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from itertools import pairwise
from pathlib import Path
from typing import Any

from eng_common.pipe_sizes import nominal_bore_mm, outside_diameter_mm, size_basis
from threadforge._paths import default_output_dir
from threadforge.clash import generate_clash_report, line_insulation_mm
from threadforge.graph import TopologyGraph
from threadforge.hydrotest import line_flange_class
from threadforge.models import (
    ArtefactDescriptor,
    ArtefactKind,
    Discipline,
    Pipeline,
    TestPack,
    WorkPackage,
    WPType,
)
from threadforge.pcf_reader import parse_pcf, structure_problems
from threadforge.routing import (
    ensure_routes,
    generate_routes,
    generate_supports_from_routes,
    get_route,
    has_invented_ends,
)
from threadforge.spooling import apply_spooling
from threadforge.tables import (
    elbow_radius_m,
    elbow_tangent_m,
    flange_bolts,
    flange_thickness_m,
    gasket_thickness_m,
    long_radius_elbow_m,
    mass_per_m,
    next_smaller_bore,
    reducer_face_to_face_m,
    valve_face_to_face_m,
    wall_basis,
)


def _aid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---------------------------------------------------------------------------
# Quantities
# ---------------------------------------------------------------------------

def flanged_joints(graph: TopologyGraph, pipe: Pipeline) -> int:
    """Flange–gasket–flange joints on a line, as its PCF writes them.

    A gasket tag takes one flange tag as its mate; every other flange tag is a
    joint of its own.
    """
    kinds = [_skey_for_tag(graph, cid)[0] for cid in pipe.component_tags]
    return max(kinds.count("FLANGE"), kinds.count("GASKET"))


def generate_quantities(
    graph: TopologyGraph,
    line_ids: list[str] | None = None,
    output_dir: Path | None = None,
) -> ArtefactDescriptor:
    """Build a quantities take-off (counts real; lengths from shared A* routes)."""
    ensure_routes(graph)
    pipes = list(graph.pipelines.values())
    if line_ids:
        pipes = [p for p in pipes if p.id in line_ids]
    rows = []
    for p in pipes:
        route = get_route(graph, p.id)
        length_source = route.get("length_source") or (
            "fabricated"
            if has_invented_ends(route)
            else route.get("accuracy") or "astar"
        )
        schedule = (p.metadata or {}).get("schedule") or "40"
        kg_m = mass_per_m(p.nominal_bore, schedule)
        weight_kg = round(kg_m * float(route["length_m"]), 3)
        joints = flanged_joints(graph, p)
        flange_class, class_basis = line_flange_class(graph, p)
        bolting = flange_bolts(p.nominal_bore, flange_class)
        od = outside_diameter_mm(p.nominal_bore) / 1000.0
        surface_m2 = round(math.pi * od * float(route["length_m"]), 3)
        insulation_mm = line_insulation_mm(p)
        # Outer surface over the insulation, where there is any.
        insulation_m2 = (
            round(math.pi * (od + 2.0 * insulation_mm / 1000.0) * float(route["length_m"]), 3)
            if insulation_mm > 0
            else 0.0
        )
        # PCF component count reconciliation (best-effort from fittings on route)
        fittings = route.get("fittings") or []
        pcf_component_count = int(route.get("pcf_component_count") or (len(fittings) + max(len(route.get("points") or []) - 1, 0)))
        rows.append(
            {
                "line_id": p.id,
                "line_number": p.line_number,
                "nominal_bore": p.nominal_bore,
                "service": p.service,
                "component_count": len(p.component_tags),
                "pcf_component_count": pcf_component_count,
                "length_m": route["length_m"],
                "length_source": length_source,
                "geometry_source": route.get("geometry_source", "unknown"),
                "weight_kg": weight_kg,
                "mass_kg_per_m": round(kg_m, 3),
                "bore_basis": size_basis(p.nominal_bore),
                "wall_basis": wall_basis(p.nominal_bore, schedule),
                "flange_class": flange_class,
                "flange_class_basis": class_basis,
                "bolts": None if bolting is None else joints * bolting[0],
                "bolt_dia_in": None if bolting is None else bolting[1],
                "gaskets": joints,
                "surface_m2": surface_m2,
                "insulation_mm": insulation_mm or None,
                "insulation_m2": insulation_m2,
                "status": "degraded" if route.get("status") == "degraded" else "ready",
            }
        )
    out: Path | None = None
    if output_dir is not None:
        out = _ensure_dir(Path(output_dir) / "qty") / "quantities.json"
        out.write_text(json.dumps({"rows": rows}, indent=2), encoding="utf-8")
    return ArtefactDescriptor(
        id=_aid("QTY"),
        kind=ArtefactKind.QUANTITIES,
        status="ready" if rows else "stub",
        path=str(out) if out else None,
        related_lines=[p.id for p in pipes],
        related_tags=[t for p in pipes for t in p.component_tags],
        payload={"rows": rows, "note": "Lengths from shared A* graph.routes (not surveyed)"},
        message="Quantities with shared A* lengths",
    )


# ---------------------------------------------------------------------------
# Isometric package (JSON + SVG sketch)
# ---------------------------------------------------------------------------

# Printed on every drawing of a line that the source does not place in space.
FABRICATED_MARK = " [FABRICATED GEOMETRY]"


def generate_isometric(
    graph: TopologyGraph,
    line_id: str,
    output_dir: Path | None = None,
) -> ArtefactDescriptor:
    """Generate isometric package: JSON descriptor + one SVG sheet per spool."""
    from threadforge.iso_sheets import sheet_iso_svg, spool_bom

    pipe = graph.pipelines.get(line_id)
    if pipe is None:
        return ArtefactDescriptor(
            id=_aid("ISO"),
            kind=ArtefactKind.ISOMETRIC,
            status="failed",
            related_lines=[line_id],
            message=f"Line not found: {line_id}",
        )
    route = get_route(graph, line_id)
    fabricated = has_invented_ends(route)
    title = pipe.line_number + (FABRICATED_MARK if fabricated else "")
    report = get_spool_report(graph, line_id)
    spools = list(report.get("spools") or [])
    welds = list(report.get("welds") or [])
    n_of = max(len(spools), 1)
    sheets: list[dict[str, Any]] = []
    svgs: list[str] = []
    for i, sp in enumerate(spools or [{"spool_id": "S-NONE-01", "axis_points": [], "length_m": 0.0}], start=1):
        sid = str(sp.get("spool_id") or "")
        sheet_welds = [w for w in welds if w.get("spool_id") == sid]
        bom = spool_bom(sp)
        svg = sheet_iso_svg(
            sp,
            line_number=title,
            sheet_n=i,
            sheet_n_of=n_of,
            welds=sheet_welds,
            bom=bom,
        )
        svgs.append(svg)
        dim_m = int(round(float(sp.get("length_m") or 0.0) * 1000))
        sheets.append(
            {
                "sheet": i,
                "n_of": n_of,
                "spool_id": sid,
                "svg": svg,
                "bom": bom,
                "cut_lengths_m": list(sp.get("cut_lengths_m") or []),
                "length_m": float(sp.get("length_m") or 0.0),
                "dim_sum_mm": dim_m,
                "weld_ids": [w.get("weld_id") for w in sheet_welds],
            }
        )
    package = {
        "line_number": pipe.line_number,
        "title": title,
        "line_id": pipe.id,
        "from": pipe.from_tag,
        "to": pipe.to_tag,
        "nominal_bore": pipe.nominal_bore,
        "service": pipe.service,
        "material": pipe.material,
        "components": pipe.component_tags,
        "bom": [
            {
                "tag": cid,
                "type": (graph.tags[cid].engineering.component_class if cid in graph.tags else "UNK"),
            }
            for cid in pipe.component_tags
        ],
        "sheets": [{k: v for k, v in s.items() if k != "svg"} for s in sheets],
        "sheet_count": len(sheets),
        "route": route,
        "drawing_format": "iso-package-v1",
        "projection": "30deg",
        "iso_angle_deg": 30,
        "angle_deg": 30,
        "geometry_source": route.get("geometry_source", "unknown"),
        "status": "degraded" if fabricated else "ready",
        "note": "Structured iso package — not a certified ISOGEN drawing",
    }
    paths: dict[str, str] = {}
    if output_dir is not None:
        iso_dir = _ensure_dir(Path(output_dir) / "iso")
        safe = pipe.line_number.replace("/", "_").replace(" ", "_")
        json_path = iso_dir / f"{safe}.iso.json"
        svg_path = iso_dir / f"{safe}.iso.svg"
        json_path.write_text(json.dumps(package, indent=2), encoding="utf-8")
        svg_path.write_text(svgs[0], encoding="utf-8")
        paths = {"json": str(json_path), "svg": str(svg_path)}
        sheet_files: list[str] = []
        for i, s in enumerate(sheets, start=1):
            p = iso_dir / f"{safe}-S{i:02d}.iso.svg"
            p.write_text(s["svg"], encoding="utf-8")
            sheet_files.append(str(p))
        paths["sheets"] = ",".join(sheet_files)
        package["files"] = paths

    return ArtefactDescriptor(
        id=_aid("ISO"),
        kind=ArtefactKind.ISOMETRIC,
        status="ready",
        path=paths.get("json") or f"artefacts/iso/{pipe.line_number}.iso.json",
        related_lines=[line_id],
        related_tags=list(pipe.component_tags),
        payload=package,
        message="Isometric package (JSON + SVG sketch) written" if paths else "Isometric package ready",
    )


# ---------------------------------------------------------------------------
# PCF text writer — sequential contiguous components (validity target, not cert)
# ---------------------------------------------------------------------------

# Public structural SKEY map (ISOGEN-style mnemonics documented in open parsers;
# not a redistributed Autodesk catalogue).
_CLASS_TO_SKEY = {
    "FLANGE": "FLWN",
    "BLIND": "FLBL",
    "BLINDFLANGE": "FLBL",
    "GASKET": "GASK",
    "VALVE": "VBAL",
    "VALVE-BALL": "VBAL",
    "VALVE-GATE": "VGAT",
    "VALVE-ISOLATION": "VGAT",
    "REDUCER": "RCON",
    "TEE": "TEBW",
    "ELBOW": "ELBW",
    "PIPE": "PIPE",
    "SUPPORT": "SUPPORT",
}


def _pcf_coord(x: float, y: float, z: float) -> str:
    """Metres → integer millimetres."""
    return f"{int(round(x * 1000))} {int(round(y * 1000))} {int(round(z * 1000))}"


def _unit(vx: float, vy: float, vz: float) -> tuple[float, float, float]:
    import math

    n = math.sqrt(vx * vx + vy * vy + vz * vz)
    if n < 1e-12:
        return (0.0, 0.0, 0.0)
    return (vx / n, vy / n, vz / n)


def _turn_cdeg(into: tuple[float, float, float], out: tuple[float, float, float]) -> int:
    """The angle a pipe turns by between two directions, in hundredths of a degree as a PCF has it."""
    cross = math.hypot(
        into[1] * out[2] - into[2] * out[1], into[2] * out[0] - into[0] * out[2], into[0] * out[1] - into[1] * out[0]
    )
    return round(math.degrees(math.atan2(cross, sum(a * b for a, b in zip(into, out, strict=True)))) * 100.0)


def _skey_for_tag(graph: TopologyGraph, tag_id: str) -> tuple[str, str]:
    """Return (component_kind, skey) for a component tag."""
    tag = graph.tags.get(tag_id)
    ctype = (tag.engineering.component_class if tag else None) or "COMP"
    ctype_u = ctype.upper().replace(" ", "").replace("_", "-")
    # subtype hints
    name_u = (tag.name if tag else tag_id).upper()
    if "GATE" in name_u or ctype_u in ("VALVE-GATE", "VALVE-ISOLATION"):
        return "VALVE", "VGAT"
    if "BALL" in name_u or ctype_u == "VALVE-BALL":
        return "VALVE", "VBAL"
    if "BLIND" in name_u or "BLIND" in ctype_u:
        return "FLANGE", "FLBL"
    kind = ctype_u.split("-")[0]
    if kind in ("FLANGE", "GASKET", "VALVE", "REDUCER", "TEE", "ELBOW", "PIPE", "SUPPORT"):
        return kind, _CLASS_TO_SKEY.get(ctype_u, _CLASS_TO_SKEY.get(kind, "PIPE"))
    return "PIPE", _CLASS_TO_SKEY.get(ctype_u, "PIPE")


def _route_length(pts: list[tuple[float, float, float]]) -> float:
    import math

    total = 0.0
    for a, b in pairwise(pts):
        total += math.sqrt(sum((b[i] - a[i]) ** 2 for i in range(3)))
    return total


def _point_at_station(pts: list[tuple[float, float, float]], station_m: float) -> tuple[float, float, float]:
    import math

    if not pts:
        return (0.0, 0.0, 0.0)
    if len(pts) == 1 or station_m <= 0:
        return pts[0]
    acc = 0.0
    for a, b in pairwise(pts):
        seg = math.sqrt(sum((b[i] - a[i]) ** 2 for i in range(3)))
        if seg < 1e-12:
            continue
        if acc + seg >= station_m:
            t = (station_m - acc) / seg
            return tuple(a[i] + t * (b[i] - a[i]) for i in range(3))  # type: ignore[return-value]
        acc += seg
    return pts[-1]


def write_pcf_text(graph: TopologyGraph, line_id: str) -> str:
    """Emit a structurally valid sequential PCF for a pipeline.

    Walks the route; at each bend inserts a long-radius ELBOW whose END-POINTs
    are the tangent points (R = 1.5·NPS) and whose ANGLE is what the route turns
    by there. PIPE segments stop at those tangents so components are contiguous
    (no pipe/elbow overlap). Where a leg is too short for such elbows, tighter
    ones are written, and ATTRIBUTE8 says how many. Fittings from
    component_tags are inserted into the chain at station (explicit or inferred).

    Certification / full ISOGEN catalogue remain a WALL — this targets validity.
    """
    import math
    from typing import Any as _Any

    pipe = graph.pipelines[line_id]
    route = get_route(graph, line_id)
    pts = [(float(p["x"]), float(p["y"]), float(p["z"])) for p in route["points"]]
    fabricated = (
        has_invented_ends(route)
        or route.get("status") == "degraded"
        or len(pts) < 2
    )
    if len(pts) < 2:
        pts = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0)]
        fabricated = True

    bore_mm = nominal_bore_mm(pipe.nominal_bore)
    bore_str = f"{bore_mm:.1f}"
    spec = (pipe.metadata or {}).get("spec") or pipe.material or "UNSPEC"
    R = long_radius_elbow_m(pipe.nominal_bore)

    # --- build geometric spine as list of dict events ---
    spine: list[dict[str, _Any]] = []
    current = pts[0]
    tight_elbows = 0
    for i in range(len(pts) - 1):
        a = pts[i]
        b = pts[i + 1]
        nxt = pts[i + 2] if i + 1 < len(pts) - 1 else b
        u_in = _unit(b[0] - a[0], b[1] - a[1], b[2] - a[2])
        u_out = _unit(nxt[0] - b[0], nxt[1] - b[1], nxt[2] - b[2])
        turn = _turn_cdeg(u_in, u_out)
        if turn:
            leg_in = math.sqrt(sum((b[j] - a[j]) ** 2 for j in range(3)))
            leg_out = math.sqrt(sum((nxt[j] - b[j]) ** 2 for j in range(3)))
            # From the corner to where the elbow ends, on both legs.
            long_radius = elbow_tangent_m(R, turn / 100.0)
            # A leg between two corners is shared by their elbows. One that ends the line is not.
            room = min(leg_in / (2 if i else 1), leg_out / (2 if i + 2 < len(pts) - 1 else 1))
            tangent = min(long_radius, room)
            tight_elbows += tangent < long_radius - 1e-9
            if tangent < 1e-6:
                if math.sqrt(sum((b[j] - current[j]) ** 2 for j in range(3))) > 1e-9:
                    spine.append({"kind": "PIPE", "a": current, "b": b})
                current = b
                continue
            tan_in = (b[0] - u_in[0] * tangent, b[1] - u_in[1] * tangent, b[2] - u_in[2] * tangent)
            tan_out = (b[0] + u_out[0] * tangent, b[1] + u_out[1] * tangent, b[2] + u_out[2] * tangent)
            if _pcf_coord(*tan_in) != _pcf_coord(*current):  # nothing is left of a leg the elbows fill
                spine.append({"kind": "PIPE", "a": current, "b": tan_in})
            spine.append(
                {
                    "kind": "ELBOW",
                    "a": tan_in,
                    "b": tan_out,
                    "centre": b,
                    "skey": "ELBW",
                    "angle": turn,
                    "r": elbow_radius_m(tangent, turn / 100.0),
                }
            )
            current = tan_out
        else:
            if _pcf_coord(*b) != _pcf_coord(*current):
                spine.append({"kind": "PIPE", "a": current, "b": b})
            current = b

    # --- fittings to insert by station along original route (non-zero B16 lengths) ---
    placeable: list[tuple[str, str, str, float, str]] = []
    route_len = _route_length(pts) or 1.0
    candidates = []
    for cid in pipe.component_tags:
        kind, skey = _skey_for_tag(graph, cid)
        if kind in ("PIPE", "ELBOW"):
            continue
        candidates.append((cid, kind, skey))
    for idx, (cid, kind, skey) in enumerate(candidates):
        tag = graph.tags.get(cid)
        if tag and tag.engineering.station_m is not None:
            station = float(tag.engineering.station_m)
            placement = "explicit"
        else:
            station = route_len * (idx + 1) / (len(candidates) + 1)
            placement = "inferred"
        placeable.append((cid, kind, skey, station, placement))
    placeable.sort(key=lambda x: x[3])

    # Expand GASKET into FLANGE–GASKET–FLANGE; consume one FLANGE tag per gasket up front.
    # ``flanged_joints`` counts the same joints for the take-offs.
    expanded: list[dict[str, _Any]] = []
    gasket_count = sum(1 for _, kind, *_ in placeable if kind == "GASKET")
    flange_ids_ordered = [cid for cid, kind, *_ in placeable if kind == "FLANGE"]
    consumed_flanges: set[str] = set(flange_ids_ordered[:gasket_count])
    gasket_mates: list[str | None] = list(flange_ids_ordered[:gasket_count])
    # pad mates if fewer flanges than gaskets
    while len(gasket_mates) < gasket_count:
        gasket_mates.append(None)
    gasket_i = 0
    for cid, kind, skey, station, placement in placeable:
        if kind == "FLANGE" and cid in consumed_flanges:
            continue
        if kind == "GASKET":
            mate = gasket_mates[gasket_i] if gasket_i < len(gasket_mates) else None
            gasket_i += 1
            fl_skey = "FLWN"
            expanded.append(
                {
                    "cid": mate or f"{cid}-FLGA",
                    "kind": "FLANGE",
                    "skey": fl_skey,
                    "station": station,
                    "placement": placement,
                    "length_m": flange_thickness_m(pipe.nominal_bore),
                }
            )
            expanded.append(
                {
                    "cid": cid,
                    "kind": "GASKET",
                    "skey": "GASK",
                    "station": station,
                    "placement": placement,
                    "length_m": gasket_thickness_m(),
                }
            )
            expanded.append(
                {
                    "cid": f"{cid}-FLGB",
                    "kind": "FLANGE",
                    "skey": fl_skey,
                    "station": station,
                    "placement": placement,
                    "length_m": flange_thickness_m(pipe.nominal_bore),
                }
            )
            continue
        if kind == "FLANGE":
            # Lone flange tag → FLANGE–GASKET–FLANGE joint (B16.5 tf + practice gasket)
            fl_len = flange_thickness_m(pipe.nominal_bore)
            expanded.append(
                {
                    "cid": cid,
                    "kind": "FLANGE",
                    "skey": skey or "FLWN",
                    "station": station,
                    "placement": placement,
                    "length_m": fl_len,
                }
            )
            expanded.append(
                {
                    "cid": f"{cid}-GSK",
                    "kind": "GASKET",
                    "skey": "GASK",
                    "station": station,
                    "placement": placement,
                    "length_m": gasket_thickness_m(),
                }
            )
            expanded.append(
                {
                    "cid": f"{cid}-FLGB",
                    "kind": "FLANGE",
                    "skey": skey or "FLWN",
                    "station": station,
                    "placement": placement,
                    "length_m": fl_len,
                }
            )
            continue
        elif kind == "REDUCER":
            bore_out = next_smaller_bore(pipe.nominal_bore)
            length = reducer_face_to_face_m(pipe.nominal_bore, bore_out)
        elif kind == "VALVE":
            length = valve_face_to_face_m(pipe.nominal_bore)
            bore_out = None
        elif kind == "TEE":
            length = max(flange_thickness_m(pipe.nominal_bore) * 2.0, 0.05)
            bore_out = None
        else:
            length = max(0.02, flange_thickness_m(pipe.nominal_bore))
            bore_out = None
        item = {
            "cid": cid,
            "kind": kind,
            "skey": skey,
            "station": station,
            "placement": placement,
            "length_m": length,
        }
        if bore_out is not None:
            item["bore_out"] = bore_out
        expanded.append(item)

    def _seg_len(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
        return math.sqrt(sum((b[j] - a[j]) ** 2 for j in range(3)))

    def _insert_fitting_group(
        chain: list[dict[str, _Any]],
        pos: tuple[float, float, float],
        parts: list[dict[str, _Any]],
    ) -> list[dict[str, _Any]]:
        """Insert one or more contiguous fittings (e.g. FLANGE–GASKET–FLANGE) with length."""
        total_len = sum(float(p["length_m"]) for p in parts)
        span_needed = max(total_len, 1e-4)
        out: list[dict[str, _Any]] = []
        inserted = False
        for seg in chain:
            if inserted or seg["kind"] != "PIPE":
                out.append(seg)
                continue
            a, b = seg["a"], seg["b"]
            ab = _seg_len(a, b)
            if ab < 1e-9:
                out.append(seg)
                continue
            ax, ay, az = a
            bx, by, bz = b
            px, py, pz = pos
            vx, vy, vz = bx - ax, by - ay, bz - az
            t = ((px - ax) * vx + (py - ay) * vy + (pz - az) * vz) / (ab * ab)
            closest = (ax + t * vx, ay + t * vy, az + t * vz)
            dist = _seg_len(pos, closest)
            if 0.0 <= t <= 1.0 and dist < 0.15:
                span = min(span_needed, max(ab * 0.8, 1e-4))
                start_t = max(0.0, min(1.0, t - (span / 2) / ab))
                # scale part lengths into available span
                scale = span / span_needed
                cursor_t = start_t
                fa0 = (ax + start_t * vx, ay + start_t * vy, az + start_t * vz)
                if _seg_len(a, fa0) > 1e-6:
                    out.append({"kind": "PIPE", "a": a, "b": fa0})
                for part in parts:
                    plen = float(part["length_m"]) * scale
                    end_t = min(1.0, cursor_t + plen / ab)
                    fa = (ax + cursor_t * vx, ay + cursor_t * vy, az + cursor_t * vz)
                    fb = (ax + end_t * vx, ay + end_t * vy, az + end_t * vz)
                    meta = {
                        "kind": part["kind"],
                        "skey": part["skey"],
                        "tag": part["cid"],
                        "item_code": part["cid"],
                        "placement": part["placement"],
                        "a": fa,
                        "b": fb,
                    }
                    if part.get("bore_out"):
                        meta["bore_out"] = part["bore_out"]
                    out.append(meta)
                    cursor_t = end_t
                fb_last = (ax + cursor_t * vx, ay + cursor_t * vy, az + cursor_t * vz)
                if _seg_len(fb_last, b) > 1e-6:
                    out.append({"kind": "PIPE", "a": fb_last, "b": b})
                inserted = True
            else:
                out.append(seg)
        if not inserted:
            if chain:
                last = chain[-1]
                la, lb = last["a"], last["b"]
                u = _unit(lb[0] - la[0], lb[1] - la[1], lb[2] - la[2])
                if u == (0.0, 0.0, 0.0):
                    u = (1.0, 0.0, 0.0)
                cursor = lb
                for part in parts:
                    plen = float(part["length_m"])
                    fb = (cursor[0] + u[0] * plen, cursor[1] + u[1] * plen, cursor[2] + u[2] * plen)
                    meta = {
                        "kind": part["kind"],
                        "skey": part["skey"],
                        "tag": part["cid"],
                        "item_code": part["cid"],
                        "placement": part["placement"],
                        "a": cursor,
                        "b": fb,
                    }
                    if part.get("bore_out"):
                        meta["bore_out"] = part["bore_out"]
                    out.append(meta)
                    cursor = fb
            else:
                cursor = pos
                for part in parts:
                    plen = float(part["length_m"])
                    fb = (cursor[0] + plen, cursor[1], cursor[2])
                    out.append(
                        {
                            "kind": part["kind"],
                            "skey": part["skey"],
                            "tag": part["cid"],
                            "item_code": part["cid"],
                            "placement": part["placement"],
                            "a": cursor,
                            "b": fb,
                            **({"bore_out": part["bore_out"]} if part.get("bore_out") else {}),
                        }
                    )
                    cursor = fb
        return out

    # Group consecutive FLANGE–GASKET–FLANGE from expansion into single inserts
    chain = list(spine)
    groups: list[list[dict[str, _Any]]] = []
    i = 0
    while i < len(expanded):
        item = expanded[i]
        if (
            item["kind"] == "FLANGE"
            and i + 2 < len(expanded)
            and expanded[i + 1]["kind"] == "GASKET"
            and expanded[i + 2]["kind"] == "FLANGE"
        ):
            groups.append(expanded[i : i + 3])
            i += 3
        else:
            groups.append([item])
            i += 1
    for group in groups:
        pos = _point_at_station(pts, float(group[0]["station"]))
        chain = _insert_fitting_group(chain, pos, group)

    # Propagate bore_out along chain after REDUCER for subsequent PIPE emit
    current_bore = bore_str
    for seg in chain:
        if seg["kind"] == "REDUCER" and seg.get("bore_out"):
            seg["_bore_a"] = current_bore
            seg["_bore_b"] = f"{nominal_bore_mm(seg['bore_out']):.1f}"
            current_bore = seg["_bore_b"]
        else:
            seg["_bore_a"] = current_bore
            seg["_bore_b"] = current_bore

    schedule = str((pipe.metadata or {}).get("schedule") or "40")
    chain, spool_payload = apply_spooling(
        chain,
        line_id=line_id,
        line_number=pipe.line_number,
        nominal_bore=pipe.nominal_bore,
        schedule=schedule,
    )
    route["spools"] = spool_payload

    # --- emit ---
    lines: list[str] = []
    lines.append("UNITS-BORE               MM")
    lines.append("UNITS-CO-ORDS            MM")
    lines.append("UNITS-BOLT-LENGTH        MM")
    lines.append("UNITS-WEIGHT             KGS")
    lines.append(f"PIPELINE-REFERENCE       {pipe.line_number}")
    lines.append(f"PIPING-SPEC              {spec}")
    if pipe.service:
        lines.append(f"ATTRIBUTE0               SERVICE {pipe.service}")
    if pipe.material:
        lines.append(f"ATTRIBUTE1               MATERIAL {pipe.material}")
    lines.append(f"ATTRIBUTE2               FROM {pipe.from_tag or 'UNK'}")
    lines.append(f"ATTRIBUTE3               TO {pipe.to_tag or 'UNK'}")
    if tight_elbows:
        lines.append(f"ATTRIBUTE8               ELBOWS TIGHTER THAN LONG RADIUS {tight_elbows}")
    if fabricated:
        lines.append("ATTRIBUTE9               GEOMETRY FABRICATED")
    for sp in spool_payload.get("spools") or []:
        lines.append(f"SPOOL-IDENTIFIER         {sp['spool_id']}")
    lines.append("")

    for seg in chain:
        kind = seg["kind"]
        lines.append(kind)
        bore_a = seg.get("_bore_a") or bore_str
        bore_b = seg.get("_bore_b") or bore_str
        if kind == "REDUCER" and seg.get("bore_out"):
            bore_b = f"{nominal_bore_mm(seg['bore_out']):.1f}"
            bore_a = seg.get("_bore_a") or bore_str
        lines.append(f"    END-POINT             {_pcf_coord(*seg['a'])} {bore_a}")
        lines.append(f"    END-POINT             {_pcf_coord(*seg['b'])} {bore_b}")
        if seg.get("spool_id"):
            lines.append(f"    SPOOL-IDENTIFIER      {seg['spool_id']}")
        if kind == "ELBOW":
            lines.append(f"    CENTRE-POINT          {_pcf_coord(*seg['centre'])}")
            lines.append(f"    SKEY                  {seg.get('skey', 'ELBW')}")
            lines.append(f"    ANGLE                 {seg['angle']}")
        elif kind == "WELD":
            lines.append(f"    SKEY                  {seg.get('skey', 'WW')}")
            if seg.get("weld_id"):
                lines.append(f"    COMPONENT-ATTRIBUTE1  {seg['weld_id']}")
            if seg.get("shop_field"):
                lines.append(f"    COMPONENT-ATTRIBUTE2  {seg['shop_field']}")
        elif kind != "PIPE":
            if seg.get("skey"):
                lines.append(f"    SKEY                  {seg['skey']}")
            if seg.get("tag"):
                lines.append(f"    COMPONENT-ATTRIBUTE1  {seg['tag']}")
            if seg.get("item_code"):
                lines.append(f"    ITEM-CODE             {seg['item_code']}")
            if seg.get("placement"):
                lines.append(f"    COMPONENT-ATTRIBUTE2  placement={seg['placement']}")
            if kind == "REDUCER" and seg.get("bore_out"):
                lines.append(f"    COMPONENT-ATTRIBUTE3  bore_out={seg['bore_out']}")
        lines.append(f"    BORE                  {bore_a}")
        lines.append("")

    for s in route.get("supports") or []:
        xyz = s.get("xyz") or [0, 0, 0]
        lines.append("SUPPORT")
        lines.append(f"    CO-ORDS               {_pcf_coord(xyz[0], xyz[1], xyz[2])}")
        lines.append(f"    COMPONENT-ATTRIBUTE1  {s.get('id', 'SUP')}")
        lines.append("")

    lines.append("MATERIALS")
    for cid in pipe.component_tags:
        tag = graph.tags.get(cid)
        ctype = tag.engineering.component_class if tag else "COMP"
        lines.append(f"ITEM-CODE                {cid}")
        lines.append(f"DESCRIPTION              {ctype}")
    lines.append("")
    lines.append("END-OF-FILE")
    lines.append("")
    header_note = (
        "=== ThreadForge PCF (structurally valid subset; not Autodesk-certified) ===\n"
    )
    return header_note + "\n".join(lines)



def get_spool_report(graph: TopologyGraph, line_id: str) -> dict[str, Any]:
    """Return the B16 spool/weld report, generating the PCF chain if needed."""
    route = get_route(graph, line_id)
    existing = route.get("spools")
    if isinstance(existing, dict) and existing.get("spools"):
        return existing
    write_pcf_text(graph, line_id)
    return get_route(graph, line_id).get("spools") or {}


def generate_pcf(
    graph: TopologyGraph,
    line_id: str,
    output_dir: Path | None = None,
) -> ArtefactDescriptor:
    """Write the PCF of a line, read it back, and say what is wrong with its structure.

    A file with a problem is still written, for a person to look at, and is not ``ready``.
    """
    pipe = graph.pipelines.get(line_id)
    if pipe is None:
        return ArtefactDescriptor(
            id=_aid("PCF"),
            kind=ArtefactKind.PCF,
            status="failed",
            related_lines=[line_id],
            message=f"Line not found: {line_id}",
        )
    text = write_pcf_text(graph, line_id)
    problems = structure_problems(parse_pcf(text))
    out_path: Path | None = None
    if output_dir is not None:
        pcf_dir = _ensure_dir(Path(output_dir) / "pcf")
        safe = pipe.line_number.replace("/", "_").replace(" ", "_")
        out_path = pcf_dir / f"{safe}.pcf"
        out_path.write_text(text, encoding="utf-8")

    return ArtefactDescriptor(
        id=_aid("PCF"),
        kind=ArtefactKind.PCF,
        status="degraded" if problems else "ready",
        path=str(out_path) if out_path else f"artefacts/pcf/{pipe.line_number}.pcf",
        related_lines=[line_id],
        related_tags=list(pipe.component_tags),
        payload={
            "format": "PCF-best-effort",
            "line_number": pipe.line_number,
            "materials": pipe.material,
            "geometry_source": get_route(graph, line_id).get("geometry_source", "unknown"),
            "route_length_m": float(get_route(graph, line_id).get("length_m") or 0.0),
            "text_preview": "\n".join(text.splitlines()[:20]),
            "bytes": len(text.encode("utf-8")),
            "structure_problems": problems,
            "spool_count": int((get_route(graph, line_id).get("spools") or {}).get("spool_count") or 0),
            "weld_count": int((get_route(graph, line_id).get("spools") or {}).get("weld_count") or 0),
            "wall": "Exact Autodesk ISOGEN PCF schema needs proprietary docs — see WALLS.md",
        },
        message=("PCF text written" if out_path else "PCF text generated")
        + (f"; {len(problems)} structure problem(s): {problems[0]}" if problems else ""),
    )


# ---------------------------------------------------------------------------
# GA / plot plan SVG
# ---------------------------------------------------------------------------

def write_ga_svg(graph: TopologyGraph) -> str:
    """2D plot-plan SVG from DesignVolume bounding boxes + equipment tags."""
    vols = list(graph.volumes.values())
    if not vols:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200">'
            '<text x="20" y="40" fill="#333">No design volumes</text></svg>'
        )
    minx = min(v.xmin for v in vols)
    miny = min(v.ymin for v in vols)
    maxx = max(v.xmax for v in vols)
    maxy = max(v.ymax for v in vols)
    pad = 50
    w, h = 900, 600
    span_x = max(maxx - minx, 1e-3)
    span_y = max(maxy - miny, 1e-3)

    def sx(x: float) -> float:
        return pad + (x - minx) / span_x * (w - 2 * pad)

    def sy(y: float) -> float:
        # Y up in plant → SVG Y down
        return h - pad - (y - miny) / span_y * (h - 2 * pad)

    def sh(dy: float) -> float:
        return abs(dy) / span_y * (h - 2 * pad)

    def sw(dx: float) -> float:
        return abs(dx) / span_x * (w - 2 * pad)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#f8fafc"/>',
        f'<text x="{pad}" y="28" fill="#0f172a" font-family="sans-serif" font-size="18" font-weight="bold">'
        f"GA / Plot Plan — {graph.metadata.get('plant', 'plant')}</text>",
        '<text x="50" y="48" fill="#64748b" font-family="sans-serif" font-size="11">'
        "DesignVolume AABB + equipment tags (2D top view) — HEURISTIC — NOT FOR CONSTRUCTION</text>",
    ]
    # Volumes
    for v in vols:
        color = v.color or "#94a3b8"
        if not color.startswith("#") and color.isalpha():
            named = {"blue": "#3b82f6", "purple": "#a855f7", "red": "#ef4444", "orange": "#f97316"}
            color = named.get(color.lower(), "#94a3b8")
        x = sx(v.xmin)
        y = sy(v.ymax)
        ww = sw(v.xmax - v.xmin)
        hh = sh(v.ymax - v.ymin)
        parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{ww:.1f}" height="{hh:.1f}" '
            f'fill="{color}" fill-opacity="0.25" stroke="{color}" stroke-width="2"/>'
        )
        parts.append(
            f'<text x="{x + 6:.1f}" y="{y + 16:.1f}" fill="#0f172a" '
            f'font-family="monospace" font-size="12">{v.id} {v.name}</text>'
        )

    # Equipment markers at volume centroid (or tag volume)
    for eq in graph.equipment.values():
        vol = graph.volumes.get(eq.volume_id) if eq.volume_id else None
        if vol:
            cx = (vol.xmin + vol.xmax) / 2
            cy = (vol.ymin + vol.ymax) / 2
            # offset by stable digest (builtin hash() is process-salted)
            digest = int.from_bytes(hashlib.sha256(eq.id.encode("utf-8")).digest()[:4], "big")
            off = (digest % 17) - 8
            cx += off * 0.3
            cy += ((digest // 17) % 11) - 5
        else:
            continue
        parts.append(
            f'<rect x="{sx(cx)-18:.1f}" y="{sy(cy)-10:.1f}" width="36" height="20" '
            f'rx="3" fill="#1e293b" stroke="#fbbf24" stroke-width="1.5"/>'
        )
        label = eq.tag if len(eq.tag) <= 14 else eq.tag[:12] + "…"
        parts.append(
            f'<text x="{sx(cx):.1f}" y="{sy(cy)+4:.1f}" text-anchor="middle" '
            f'fill="#f8fafc" font-family="monospace" font-size="8">{label}</text>'
        )

    # Pipelines from shared graph.routes polylines (top view)
    ensure_routes(graph)
    for pipe in graph.pipelines.values():
        route = graph.routes.get(pipe.id) or {}
        pts = route.get("points") or []
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            parts.append(
                f'<line x1="{sx(a["x"]):.1f}" y1="{sy(a["y"]):.1f}" '
                f'x2="{sx(b["x"]):.1f}" y2="{sy(b["y"]):.1f}" '
                f'stroke="#0ea5e9" stroke-width="1.5" stroke-dasharray="4 3"/>'
            )

    parts.append(
        f'<text x="{pad}" y="{h - 16}" fill="#64748b" font-family="sans-serif" font-size="10">'
        f"volumes={len(vols)} equipment={len(graph.equipment)} lines={len(graph.pipelines)}</text>"
    )
    parts.append("</svg>")
    return "\n".join(parts)


def generate_ga(
    graph: TopologyGraph,
    output_dir: Path | None = None,
) -> ArtefactDescriptor:
    """General Arrangement / plot plan SVG from design volumes."""
    svg = write_ga_svg(graph)
    payload = {
        "equipment_count": len(graph.equipment),
        "volume_count": len(graph.volumes),
        "volumes": [v.model_dump() for v in graph.volumes.values()],
    }
    out_path: Path | None = None
    if output_dir is not None:
        ga_dir = _ensure_dir(Path(output_dir) / "ga")
        out_path = ga_dir / "plot_plan.svg"
        out_path.write_text(svg, encoding="utf-8")
        meta = ga_dir / "plot_plan.json"
        meta.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        payload["files"] = {"svg": str(out_path), "json": str(meta)}

    return ArtefactDescriptor(
        id=_aid("GA"),
        kind=ArtefactKind.GA,
        status="ready",
        path=str(out_path) if out_path else "artefacts/ga/plot_plan.svg",
        related_tags=list(graph.equipment.keys()),
        payload=payload,
        message="GA / plot plan SVG written" if out_path else "GA SVG generated",
    )


def generate_dlb(graph: TopologyGraph, output_dir: Path | None = None) -> ArtefactDescriptor:
    """Deliverable list — sheets + artefact inventory (lightweight, real)."""
    ensure_routes(graph)
    fabricated_lines = []
    for p in graph.pipelines.values():
        r = get_route(graph, p.id)
        if has_invented_ends(r):
            fabricated_lines.append(p.line_number)
    payload = {
        "sheets": [s.model_dump() for s in graph.sheets.values()],
        "pipelines": [p.line_number for p in graph.pipelines.values()],
        "systems": [s.name for s in graph.systems.values()],
        "fabricated_lines": fabricated_lines,
        "note": "DLB inventory from topology (not a full EDMS package)",
    }
    out_path = None
    if output_dir is not None:
        d = _ensure_dir(Path(output_dir) / "dlb")
        out_path = d / "deliverables.json"
        out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return ArtefactDescriptor(
        id=_aid("DLB"),
        kind=ArtefactKind.DLB,
        status="ready",
        path=str(out_path) if out_path else "artefacts/dlb/deliverables.json",
        payload=payload,
        message="DLB inventory ready",
    )


def generate_csv_export(
    graph: TopologyGraph,
    output_dir: Path | None = None,
) -> ArtefactDescriptor:
    """CSV tag/line export."""
    tags = [
        {
            "id": t.id,
            "name": t.name,
            "discipline": t.discipline.value,
            "volume_id": t.volume_id,
        }
        for t in graph.tags.values()
    ]
    lines = [
        {
            "id": p.id,
            "line_number": p.line_number,
            "from": p.from_tag,
            "to": p.to_tag,
            "nb": p.nominal_bore,
        }
        for p in graph.pipelines.values()
    ]
    out_path = None
    if output_dir is not None:
        d = _ensure_dir(Path(output_dir) / "csv")
        # Real CSV text
        tag_csv = d / "tags.csv"
        with tag_csv.open("w", encoding="utf-8") as fh:
            fh.write("id,name,discipline,volume_id\n")
            for t in tags:
                fh.write(f"{t['id']},{t['name']},{t['discipline']},{t['volume_id'] or ''}\n")
        line_csv = d / "lines.csv"
        with line_csv.open("w", encoding="utf-8") as fh:
            fh.write("id,line_number,from,to,nb\n")
            for p in lines:
                fh.write(
                    f"{p['id']},{p['line_number']},{p['from'] or ''},{p['to'] or ''},{p['nb'] or ''}\n"
                )
        out_path = tag_csv
    return ArtefactDescriptor(
        id=_aid("CSV"),
        kind=ArtefactKind.CSV,
        status="ready",
        path=str(out_path) if out_path else "artefacts/csv/tags_lines.json",
        payload={"tags": tags, "lines": lines},
        message="CSV export ready",
    )


def write_routes_artefact(graph: TopologyGraph, output_dir: Path | None = None) -> ArtefactDescriptor:
    """Persist shared A* graph.routes to routes.json (single geometry source)."""
    art = generate_routes(graph)
    if output_dir is not None:
        d = _ensure_dir(Path(output_dir) / "routes")
        path = d / "routes.json"
        path.write_text(json.dumps(art.payload, indent=2), encoding="utf-8")
        art.path = str(path)
        art.message = f"Routes written to {path}"
    return art


def generate_supports_stub(graph: TopologyGraph, output_dir: Path | None = None) -> ArtefactDescriptor:
    """Supports at regular intervals along the routes."""
    art = generate_supports_from_routes(graph)
    if output_dir is not None:
        d = _ensure_dir(Path(output_dir) / "supports")
        path = d / "supports.json"
        path.write_text(json.dumps(art.payload, indent=2), encoding="utf-8")
        art.path = str(path)
    return art


def build_systems_from_graph(graph: TopologyGraph) -> list[ArtefactDescriptor]:
    arts: list[ArtefactDescriptor] = []
    for sys in graph.systems.values():
        arts.append(
            ArtefactDescriptor(
                id=_aid("SYS"),
                kind=ArtefactKind.SYSTEM,
                status="ready",
                related_tags=list(sys.boundary_tags),
                payload=sys.model_dump(),
                message=f"System {sys.name}",
            )
        )
    return arts


def build_test_packs(graph: TopologyGraph) -> list[TestPack]:
    """Build hydrotest packs (B31.3 345.4.2 + B16.5 P-T + vents/drains)."""
    from threadforge.hydrotest import build_hydrotest_packs

    return build_hydrotest_packs(graph)


def build_work_packages(
    graph: TopologyGraph,
    wp_type: WPType = WPType.CWP,
) -> list[WorkPackage]:
    """AWP-shaped CWA→CWP→IWP generation.

    - CWA: one per plant / major area
    - CWP: one per design volume × discipline
    - IWP: ≤25 tags and one 5 m elevation band, see ``build_iwps``
    """
    wps: list[WorkPackage] = []
    ensure_routes(graph)

    # CWA
    cwa = WorkPackage(
        id="CWA-PLANT",
        name="Construction Work Area — Plant",
        wp_type=WPType.CWA if hasattr(WPType, "CWA") else wp_type,
        discipline=Discipline.PIP,
        volume_id=None,
        tags=sorted(graph.tags.keys()),
        status="planned",
        quantity_measure="plantwide",
        metadata={"tier": "CWA"},
    )
    if hasattr(WPType, "CWA"):
        wps.append(cwa)
        graph.add_work_package(cwa)

    volumes = list(graph.volumes.values()) or []
    if not volumes:
        # fabricate a single plant volume band for IWP splitting
        from threadforge.models import DesignVolume

        volumes = [
            DesignVolume(id="VOL-PLANT", name="Plant", xmin=0, ymin=0, zmin=0, xmax=100, ymax=100, zmax=20)
        ]

    for vol in volumes:
        tags_in_vol = graph.tags_in_volume(vol.id) if vol.id in graph.volumes else list(graph.tags.values())
        by_disc: dict[Discipline, list[str]] = {}
        for t in tags_in_vol:
            by_disc.setdefault(t.discipline, []).append(t.id)
        for disc, tag_ids in by_disc.items():
            cwp = WorkPackage(
                id=f"WP-{vol.id}-{disc.value}",
                name=f"{vol.name} / {disc.value}",
                wp_type=WPType.CWP,
                discipline=disc,
                volume_id=vol.id,
                tags=sorted(tag_ids),
                status="planned",
                quantity_measure=f"{len(tag_ids)} tags",
                metadata={"tier": "CWP", "parent_cwa": "CWA-PLANT"},
            )
            wps.append(cwp)
            graph.add_work_package(cwp)
    return wps + build_iwps(graph)



def export_all_piping_artefacts(
    graph: TopologyGraph,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Write PCF + ISO + routes + GA under output_dir."""
    out = Path(output_dir) if output_dir else default_output_dir()
    _ensure_dir(out)
    results: dict[str, Any] = {"output_dir": str(out), "artefacts": []}
    results["artefacts"].append(write_routes_artefact(graph, out).model_dump(mode="json"))
    results["artefacts"].append(generate_supports_stub(graph, out).model_dump(mode="json"))
    results["artefacts"].append(generate_ga(graph, out).model_dump(mode="json"))
    results["artefacts"].append(generate_quantities(graph, output_dir=out).model_dump(mode="json"))
    results["artefacts"].append(generate_csv_export(graph, out).model_dump(mode="json"))
    results["artefacts"].append(generate_dlb(graph, out).model_dump(mode="json"))
    results["artefacts"].append(generate_clash_report(graph, out).model_dump(mode="json"))
    for lid in graph.pipelines:
        results["artefacts"].append(generate_pcf(graph, lid, out).model_dump(mode="json"))
        results["artefacts"].append(generate_isometric(graph, lid, out).model_dump(mode="json"))
    return results


def regenerate_dirty(
    graph: TopologyGraph,
    dirty_kinds: list[ArtefactKind],
    dirty_wp_ids: list[str] | None = None,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Re-run generators for dirty artefact kinds."""
    results: dict[str, Any] = {"regenerated": []}
    out = output_dir
    if ArtefactKind.QUANTITIES in dirty_kinds:
        art = generate_quantities(graph, output_dir=out)
        results["regenerated"].append(art.model_dump())
    if ArtefactKind.ISOMETRIC in dirty_kinds:
        for lid in graph.pipelines:
            art = generate_isometric(graph, lid, output_dir=out)
            results["regenerated"].append(art.model_dump())
    if ArtefactKind.PCF in dirty_kinds:
        for lid in graph.pipelines:
            art = generate_pcf(graph, lid, output_dir=out)
            results["regenerated"].append(art.model_dump())
    if ArtefactKind.TEST_PACK in dirty_kinds:
        packs = build_test_packs(graph)
        results["test_packs"] = [p.model_dump() for p in packs]
        results["regenerated"].append({"kind": "test_pack", "count": len(packs)})
    if ArtefactKind.WORK_PACKAGE in dirty_kinds:
        if dirty_wp_ids:
            for wid in dirty_wp_ids:
                graph.work_packages.pop(wid, None)
        else:
            graph.work_packages.clear()
        wps = build_work_packages(graph)
        results["work_packages"] = [w.model_dump(mode="json") for w in wps]
        results["regenerated"].append({"kind": "work_package", "count": len(wps)})
    if ArtefactKind.ROUTES in dirty_kinds:
        results["regenerated"].append(write_routes_artefact(graph, out).model_dump())
    if ArtefactKind.SUPPORTS in dirty_kinds:
        results["regenerated"].append(generate_supports_stub(graph, out).model_dump())
    if ArtefactKind.GA in dirty_kinds:
        results["regenerated"].append(generate_ga(graph, out).model_dump())
    if ArtefactKind.DLB in dirty_kinds:
        results["regenerated"].append(generate_dlb(graph, out).model_dump())
    if ArtefactKind.CSV in dirty_kinds:
        results["regenerated"].append(generate_csv_export(graph, out).model_dump())
    return results


# 0.15 h per metre of pipe: plant practice, not a licensed AWP table.
CREW_HOURS_PER_M = 0.15


def _tag_elevation(graph: TopologyGraph, tag_id: str) -> float:
    """Where a tag sits: its nozzle, its equipment's nozzles, or the middle of its volume."""
    nz = graph.nozzles.get(tag_id)
    if nz and nz.z is not None:
        return float(nz.z)
    if tag_id in graph.equipment:
        ends = [graph.nozzles[n] for n in graph.equipment[tag_id].nozzles if n in graph.nozzles]
        zs = [float(n.z) for n in ends if n.z is not None]
        if zs:
            return sum(zs) / len(zs)
    tag = graph.tags.get(tag_id)
    if tag and tag.volume_id in graph.volumes:
        volume = graph.volumes[str(tag.volume_id)]
        return (volume.zmin + volume.zmax) / 2.0
    return 0.0


def build_iwps(
    graph: TopologyGraph,
    max_tags: int = 25,
    elevation_band_m: float = 5.0,
) -> list[WorkPackage]:
    """Split each CWP into IWPs of one elevation band and at most ``max_tags`` tags.

    A tag is in one IWP of its CWP, and a line's length and weight are counted in
    one IWP only: the first piping one that holds a tag of the line, else the
    first of any discipline. Adding the packages up gives the job, not a multiple.
    """
    ensure_routes(graph)
    iwps: list[WorkPackage] = []
    for cwp in [w for w in graph.work_packages.values() if w.wp_type == WPType.CWP]:
        bands: dict[int, list[str]] = {}
        for tid in cwp.tags:
            bands.setdefault(int(_tag_elevation(graph, tid) // elevation_band_m), []).append(tid)
        vol = graph.volumes.get(cwp.volume_id) if cwp.volume_id else None
        chunks = [
            (band, tags[i : i + max_tags])
            for band, tags in sorted(bands.items())
            for i in range(0, len(tags), max_tags)
        ]
        for n, (band, chunk) in enumerate(chunks, start=1):
            iwps.append(
                WorkPackage(
                    id=f"IWP-{cwp.id}-{n}",
                    name=f"IWP {cwp.name} #{n}",
                    wp_type=WPType.IWP,
                    discipline=cwp.discipline,
                    volume_id=cwp.volume_id,
                    tags=sorted(chunk),
                    status="planned",
                    metadata={
                        "tier": "IWP",
                        "parent_cwp": cwp.id,
                        "cwa": (vol.site or vol.plot_plan_ref or vol.id) if vol else "SITE",
                        "elevation_band_m": [band * elevation_band_m, (band + 1) * elevation_band_m],
                    },
                )
            )

    length = dict.fromkeys((w.id for w in iwps), 0.0)
    weight = dict.fromkeys((w.id for w in iwps), 0.0)
    for pipe in graph.pipelines.values():
        line_tags = {*pipe.component_tags, pipe.from_tag, pipe.to_tag}
        holding = [w for w in iwps if line_tags.intersection(w.tags)]
        if not holding:
            continue
        owner = next((w for w in holding if w.discipline == Discipline.PIP), holding[0])
        metres = float(get_route(graph, pipe.id)["length_m"])
        length[owner.id] += metres
        weight[owner.id] += mass_per_m(pipe.nominal_bore) * metres
    for iwp in iwps:
        iwp.quantity_measure = f"{weight[iwp.id]:.1f} kg + {length[iwp.id]:.2f} m"
        iwp.metadata.update(
            length_m=round(length[iwp.id], 3),
            weight_kg=round(weight[iwp.id], 2),
            crew_hours=round(length[iwp.id] * CREW_HOURS_PER_M, 2),
            crew_hours_norm="0.15 h/m plant practice (not licensed AWP table)",
        )
        graph.add_work_package(iwp)
    return iwps
