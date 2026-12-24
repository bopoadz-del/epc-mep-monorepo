"""Small graphs built by hand, each putting one rule of the product to work.

Shared by the tests, ``scripts/acceptance.py`` and ``scripts/mutation_probes.py``.
"""

from __future__ import annotations

from datetime import date
from itertools import pairwise
from typing import Any

from threadforge.graph import TopologyGraph
from threadforge.models import (
    DesignVolume,
    Discipline,
    Equipment,
    FromTo,
    Nozzle,
    Pipeline,
    Tag,
    WorkPackage,
    WPType,
)
from threadforge.rack import DEFAULT_TIER_Z
from threadforge.routing import polyline_length, segment_aabb_distance


def four_line_ifc_graph() -> TopologyGraph:
    """Four nozzle-anchored lines that must clear the vendored rack IFC."""
    g = TopologyGraph()
    g.volumes["VOL-IFC-RACK"] = DesignVolume(
        id="VOL-IFC-RACK",
        name="IFC rack plot",
        xmin=30.0,
        ymin=35.0,
        zmin=0.0,
        xmax=70.0,
        ymax=55.0,
        zmax=15.0,
    )
    specs = [
        ("L-IFC-P1", "IFC-P1", "PROCESS", (35.0, 42.0, 6.0), (60.0, 42.0, 6.0), '4"'),
        ("L-IFC-P2", "IFC-P2", "PROCESS", (35.0, 43.2, 8.0), (60.0, 43.2, 8.0), '4"'),
        ("L-IFC-U1", "IFC-U1", "UTILITY", (35.0, 42.0, 7.0), (60.0, 42.0, 7.0), '3"'),
        ("L-IFC-D1", "IFC-D1", "DRAIN", (35.0, 43.2, 4.0), (60.0, 43.2, 4.0), '3"'),
    ]
    for i, (lid, lnum, svc, start, end, bore) in enumerate(specs, start=1):
        ea, eb = f"EQ-IFC-{i}A", f"EQ-IFC-{i}B"
        na, nb = f"{ea}-N1", f"{eb}-N1"
        g.equipment[ea] = Equipment(id=ea, tag=ea, nozzles=[na], volume_id="VOL-IFC-RACK")
        g.equipment[eb] = Equipment(id=eb, tag=eb, nozzles=[nb], volume_id="VOL-IFC-RACK")
        g.nozzles[na] = Nozzle(id=na, tag="N1", equipment_id=ea, x=start[0], y=start[1], z=start[2])
        g.nozzles[nb] = Nozzle(id=nb, tag="N1", equipment_id=eb, x=end[0], y=end[1], z=end[2])
        g.pipelines[lid] = Pipeline(
            id=lid,
            line_number=lnum,
            from_tag=na,
            to_tag=nb,
            nominal_bore=bore,
            service=svc,
        )
    return g


def crafted_hot_line_graph(temp_c: float = 200.0, length_m: float = 10.0) -> TopologyGraph:
    """Nearly-straight 6\" CS line at ``temp_c`` — fails 319.4.1 (L≈U)."""
    g = TopologyGraph()
    g.equipment["EQ-HOT-A"] = Equipment(id="EQ-HOT-A", tag="EQ-HOT-A", nozzles=["HOT-N1"])
    g.equipment["EQ-HOT-B"] = Equipment(id="EQ-HOT-B", tag="EQ-HOT-B", nozzles=["HOT-N2"])
    g.nozzles["HOT-N1"] = Nozzle(id="HOT-N1", tag="N1", equipment_id="EQ-HOT-A", x=0.0, y=0.0, z=5.0)
    g.nozzles["HOT-N2"] = Nozzle(id="HOT-N2", tag="N2", equipment_id="EQ-HOT-B", x=length_m, y=0.0, z=5.0)
    g.pipelines["LINE-HOT-200C"] = Pipeline(
        id="LINE-HOT-200C",
        line_number="HOT-200C",
        from_tag="HOT-N1",
        to_tag="HOT-N2",
        nominal_bore='6"',
        service="PROCESS",
        material="CS",
        metadata={"design_temp_c": temp_c},
    )
    g.routes["LINE-HOT-200C"] = {
        "line_id": "LINE-HOT-200C",
        "line_number": "HOT-200C",
        "nominal_bore": '6"',
        "points": [{"x": 0.0, "y": 0.0, "z": 5.0}, {"x": length_m, "y": 0.0, "z": 5.0}],
        "length_m": length_m,
        "geometry_source": "nozzle_xyz",
    }
    return g


def crafted_release_graph() -> TopologyGraph:
    """Five IWPs with pinned constraint combinations."""
    g = TopologyGraph()

    def _iwp(iwp_id: str, **flags: bool) -> WorkPackage:
        wp = WorkPackage(
            id=iwp_id,
            name=iwp_id,
            wp_type=WPType.IWP,
            tags=[iwp_id],
            status="planned",
            metadata={
                "materials_on_site": flags.get("materials_on_site", False),
                "drawings_ifc": flags.get("drawings_ifc", False),
                "scaffold": flags.get("scaffold", False),
                "permit": flags.get("permit", False),
                "weight_kg": 100.0,
            },
        )
        wp.start = date(2027, 3, 5)
        wp.finish = date(2027, 3, 18)
        g.add_work_package(wp)
        return wp

    _iwp("IWP-REL-1", materials_on_site=True, drawings_ifc=True, scaffold=True, permit=True)
    _iwp("IWP-REL-2", materials_on_site=False, drawings_ifc=True, scaffold=True, permit=True)
    _iwp("IWP-REL-3", materials_on_site=True, drawings_ifc=False, scaffold=True, permit=True)
    _iwp("IWP-REL-4", materials_on_site=True, drawings_ifc=True, scaffold=False, permit=True)
    _iwp("IWP-REL-5", materials_on_site=True, drawings_ifc=True, scaffold=True, permit=False)
    return g


def crafted_ifc_ready_graph() -> TopologyGraph:
    """U-loop 6\" line at 38 °C with design pressure — all B28 gates green."""
    g = TopologyGraph()
    g.equipment["EQ-IFC-A"] = Equipment(id="EQ-IFC-A", tag="EQ-IFC-A", nozzles=["IFC-N1"])
    g.equipment["EQ-IFC-B"] = Equipment(id="EQ-IFC-B", tag="EQ-IFC-B", nozzles=["IFC-N2"])
    g.nozzles["IFC-N1"] = Nozzle(id="IFC-N1", tag="N1", equipment_id="EQ-IFC-A", x=0.0, y=0.0, z=5.0)
    g.nozzles["IFC-N2"] = Nozzle(id="IFC-N2", tag="N2", equipment_id="EQ-IFC-B", x=10.0, y=0.0, z=5.0)
    g.pipelines["LINE-IFC-OK"] = Pipeline(
        id="LINE-IFC-OK",
        line_number="IFC-OK",
        from_tag="IFC-N1",
        to_tag="IFC-N2",
        nominal_bore='6"',
        service="PROCESS",
        material="CS",
        metadata={"DesignPressure": 10.0, "design_temp_c": 38.0, "flange_class": 150},
    )
    # Developed L >> U so 319.4.1 passes (large slack).
    pts = [
        (0.0, 0.0, 5.0),
        (4.0, 0.0, 5.0),
        (4.0, 6.0, 5.0),
        (10.0, 6.0, 5.0),
        (10.0, 0.0, 5.0),
    ]
    length = 4.0 + 6.0 + 6.0 + 6.0
    g.routes["LINE-IFC-OK"] = {
        "line_id": "LINE-IFC-OK",
        "line_number": "IFC-OK",
        "nominal_bore": '6"',
        "points": [{"x": p[0], "y": p[1], "z": p[2]} for p in pts],
        "length_m": length,
        "geometry_source": "nozzle_xyz",
    }
    return g


def crafted_feed_graph() -> TopologyGraph:
    """Tags only — no design pressure → FEED, IFC refused."""
    g = TopologyGraph()
    g.tags["T-FEED"] = Tag(id="T-FEED", name="T-FEED")
    g.pipelines["LINE-FEED"] = Pipeline(
        id="LINE-FEED",
        line_number="FEED",
        from_tag="T-FEED",
        to_tag="T-FEED",
        nominal_bore='4"',
    )
    return g


def three_service_rack_graph() -> TopologyGraph:
    """Crafted rack: process / utility / drain share XY, prefer distinct tiers."""
    g = TopologyGraph()
    g.volumes["VOL-RACK"] = DesignVolume(
        id="VOL-RACK",
        name="Crafted rack",
        xmin=2.0,
        ymin=0.0,
        zmin=3.0,
        xmax=18.0,
        ymax=8.0,
        zmax=12.0,
    )
    g.metadata["rack"] = {
        "volume_id": "VOL-RACK",
        "tiers": dict(DEFAULT_TIER_Z),
        "enforce": True,
        "tier_weight": 4.0,
    }
    lines = [
        ("L-RACK-P", "RACK-P", "PROCESS", (0.0, 2.0, 7.0), (20.0, 2.0, 7.0), '4"'),
        ("L-RACK-U", "RACK-U", "UTILITY", (0.0, 4.0, 7.0), (20.0, 4.0, 7.0), '3"'),
        ("L-RACK-D", "RACK-D", "DRAIN", (0.0, 6.0, 7.0), (20.0, 6.0, 7.0), '3"'),
    ]
    for i, (lid, lnum, svc, start, end, bore) in enumerate(lines, start=1):
        ea, eb = f"EQ-R{i}A", f"EQ-R{i}B"
        na, nb = f"{ea}-N", f"{eb}-N"
        g.equipment[ea] = Equipment(id=ea, tag=ea, nozzles=[na], volume_id="VOL-RACK")
        g.equipment[eb] = Equipment(id=eb, tag=eb, nozzles=[nb], volume_id="VOL-RACK")
        g.nozzles[na] = Nozzle(id=na, tag="N", equipment_id=ea, x=start[0], y=start[1], z=start[2])
        g.nozzles[nb] = Nozzle(id=nb, tag="N", equipment_id=eb, x=end[0], y=end[1], z=end[2])
        g.pipelines[lid] = Pipeline(
            id=lid, line_number=lnum, from_tag=na, to_tag=nb, nominal_bore=bore, service=svc
        )
    return g


def crafted_150_into_300() -> TopologyGraph:
    """Two segments, 150# into 300#, no SpecBreak — must violate."""
    g = TopologyGraph()
    g.equipment["EQ-A"] = Equipment(id="EQ-A", tag="EQ-A", nozzles=["N-A"])
    g.equipment["EQ-B"] = Equipment(id="EQ-B", tag="EQ-B", nozzles=["N-B"])
    g.nozzles["N-A"] = Nozzle(id="N-A", tag="N1", equipment_id="EQ-A", x=0.0, y=0.0, z=5.0, rating="150")
    g.nozzles["N-B"] = Nozzle(id="N-B", tag="N2", equipment_id="EQ-B", x=10.0, y=0.0, z=5.0, rating="300")
    g.tags["N-A"] = Tag(id="N-A", name="N-A", discipline=Discipline.PIP)
    g.tags["N-B"] = Tag(id="N-B", name="N-B", discipline=Discipline.PIP)
    g.pipelines["LINE-150"] = Pipeline(
        id="LINE-150",
        line_number="150-300",
        from_tag="N-A",
        to_tag="N-B",
        nominal_bore='6"',
        material="CS",
        metadata={"flange_class": 150, "rating": "150"},
    )
    g.pipelines["LINE-300"] = Pipeline(
        id="LINE-300",
        line_number="150-300",
        from_tag="N-B",
        to_tag="N-B",
        nominal_bore='6"',
        material="CS",
        metadata={"flange_class": 300, "rating": "300"},
    )
    g.add_from_to(
        FromTo(
            id="FT-150-300",
            from_id="LINE-150",
            to_id="LINE-300",
            via_line="150-300",
            connection_type="pipe",
        )
    )
    return g


def _crafted(
    line_id: str,
    line_number: str,
    points: list[tuple[float, float, float]],
    bore: str,
    schedule: str = "40",
) -> TopologyGraph:
    g = TopologyGraph()
    a, b = points[0], points[-1]
    g.equipment[f"{line_id}-A"] = Equipment(id=f"{line_id}-A", tag=f"{line_id}-A", nozzles=[f"{line_id}-NA"])
    g.equipment[f"{line_id}-B"] = Equipment(id=f"{line_id}-B", tag=f"{line_id}-B", nozzles=[f"{line_id}-NB"])
    g.nozzles[f"{line_id}-NA"] = Nozzle(
        id=f"{line_id}-NA", tag="N", equipment_id=f"{line_id}-A", x=a[0], y=a[1], z=a[2]
    )
    g.nozzles[f"{line_id}-NB"] = Nozzle(
        id=f"{line_id}-NB", tag="N", equipment_id=f"{line_id}-B", x=b[0], y=b[1], z=b[2]
    )
    length = polyline_length(points)
    tag_id = f"{line_id}-T"
    g.tags[tag_id] = Tag(id=tag_id, name=tag_id, discipline=Discipline.PIP)
    g.pipelines[line_id] = Pipeline(
        id=line_id,
        line_number=line_number,
        from_tag=f"{line_id}-NA",
        to_tag=f"{line_id}-NB",
        nominal_bore=bore,
        service="PROCESS",
        material="CS",
        component_tags=[tag_id],
        metadata={"schedule": schedule},
    )
    g.routes[line_id] = {
        "line_id": line_id,
        "line_number": line_number,
        "nominal_bore": bore,
        "from": f"{line_id}-NA",
        "to": f"{line_id}-NB",
        "points": [{"x": p[0], "y": p[1], "z": p[2]} for p in points],
        "length_m": length,
        "geometry_source": "nozzle_xyz",
    }
    return g


def crafted_straight_30m() -> TopologyGraph:
    """6″ Sch40 × 30 m — length limit → three shop spools (12+12+6)."""
    return _crafted("LINE-CRAFT-30M", "CRAFT-30M", [(0.0, 0.0, 5.0), (30.0, 0.0, 5.0)], '6"')


def crafted_envelope_u() -> TopologyGraph:
    """3 m × 3 m U in plan — second leg exceeds 2.4 m envelope width."""
    return _crafted(
        "LINE-CRAFT-ENV",
        "CRAFT-ENV",
        [(0.0, 0.0, 5.0), (3.0, 0.0, 5.0), (3.0, 3.0, 5.0)],
        '4"',
    )


def crafted_mass_24in() -> TopologyGraph:
    """NPS 24 Sch40 × 10 m — B36.10 mass/m × 10 m > 2 t, split on mass."""
    return _crafted("LINE-CRAFT-24", "CRAFT-24", [(0.0, 0.0, 2.0), (10.0, 0.0, 2.0)], '24"')


def pipe_and_box_hits(routes: list[dict[str, Any]], boxes: list[tuple]) -> int:
    """How many route segments touch a box, measured exactly."""
    hits = 0
    for route in routes:
        points = [(p["x"], p["y"], p["z"]) for p in route.get("points") or []]
        hits += sum(segment_aabb_distance(a, b, box)[0] <= 0 for a, b in pairwise(points) for box in boxes)
    return hits


def unique_port_pairs(model: Any) -> set[frozenset[int]]:
    pairs: set[frozenset[int]] = set()
    for rel in model.by_type("IfcRelConnectsPorts"):
        a = rel.RelatingPort.id()
        b = rel.RelatedPort.id()
        pairs.add(frozenset((int(a), int(b))))
    return pairs


def route_length_m(routes: list[dict[str, Any]]) -> float:
    return sum(polyline_length([(p["x"], p["y"], p["z"]) for p in r.get("points") or []]) for r in routes)


def median_z_in_rack(
    points: list[dict[str, float]],
    xy: tuple[float, float, float, float],
    step: float = 0.5,
) -> float | None:
    """Median Z of samples along the polyline that sit inside the rack XY."""
    zs: list[float] = []
    pts = [(float(p["x"]), float(p["y"]), float(p["z"])) for p in points]
    for a, b in pairwise(pts):
        leng = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2 + (b[2] - a[2]) ** 2) ** 0.5
        n = max(1, int(leng / step))
        for i in range(n + 1):
            t = i / n
            x = a[0] + t * (b[0] - a[0])
            y = a[1] + t * (b[1] - a[1])
            z = a[2] + t * (b[2] - a[2])
            if xy[0] <= x <= xy[2] and xy[1] <= y <= xy[3]:
                zs.append(z)
    if not zs:
        return None
    zs.sort()
    return zs[len(zs) // 2]
