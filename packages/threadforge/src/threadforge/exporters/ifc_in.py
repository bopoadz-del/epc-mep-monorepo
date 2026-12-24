"""IFC4 structure/equipment → AABB and capsule obstacles (ifcopenshell).

Reads IfcColumn / IfcBeam / IfcMember / IfcWall / IfcSlab / IfcFooting
and equipment (IfcTank / IfcVessel / IfcPump / IfcBuildingElementProxy / …)
via ObjectPlacement + IfcBoundingBox. Optional ifcopenshell.geom fallback
when a product has no BoundingBox.

Proprietary CAD (``eng_common.cad_formats``: RVT / NWD / NWC / DWG / DGN) is
walled — one log line, empty obstacle set.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from eng_common.cad_formats import IFC_EXPORT_INSTRUCTION, proprietary_cad_format, refused_format_labels
from eng_common.ifc import (
    AABB,
    IfcopenshellMissing,
    open_model,
    product_world_aabb,
    world_geometry_settings,
)
from threadforge._paths import PUBLIC_FIXTURES_DIR
from threadforge.graph import TopologyGraph

logger = logging.getLogger("threadforge.ifc_in")

STRUCTURAL_IFC = (
    "IfcBeam",
    "IfcColumn",
    "IfcMember",
    "IfcWall",
    "IfcWallStandardCase",
    "IfcSlab",
    "IfcFooting",
    "IfcPlate",
    "IfcRailing",
)
EQUIPMENT_IFC = (
    "IfcTank",
    "IfcVessel",
    "IfcPump",
    "IfcCompressor",
    "IfcUnitaryEquipment",
    "IfcBuildingElementProxy",
    "IfcElectricGenerator",
    "IfcEngine",
    "IfcBoiler",
    "IfcChimney",
)

PUBLIC_RACK_IFC = PUBLIC_FIXTURES_DIR / "ifc" / "pipe_rack.ifc"


def _product_kind(entity: Any) -> str:
    if entity.is_a() in EQUIPMENT_IFC or any(entity.is_a(k) for k in EQUIPMENT_IFC):
        return "equipment"
    return "structure"


def load_ifc_obstacles(path: str | Path) -> dict[str, Any]:
    """Parse IFC structure/equipment into AABBs and capsules.

    Measured via ifcopenshell entity iteration + BoundingBox transforms
    (not file-presence). Walled CAD suffixes emit one log line and return empty.
    """
    p = Path(path)
    if proprietary_cad_format(p) is not None:
        logger.warning(
            "WALL: %s ingest blocked — IFC4 only (%s). %s", refused_format_labels(), p.name, IFC_EXPORT_INSTRUCTION
        )
        return {
            "aabbs": [],
            "capsules": [],
            "products": [],
            "wall": "cad_reader",
            "path": str(p),
        }
    try:
        model = open_model(p)
    except IfcopenshellMissing as exc:
        raise ImportError("ifcopenshell is required for IFC-in — pip install 'threadforge[ifc]'") from exc
    settings = world_geometry_settings()
    wanted = STRUCTURAL_IFC + EQUIPMENT_IFC
    products: list[dict[str, Any]] = []
    aabbs: list[AABB] = []
    capsules: list[dict[str, Any]] = []
    for ifc_class in wanted:
        try:
            ents = model.by_type(ifc_class)
        except RuntimeError:  # a class this file's IFC schema does not have
            continue
        for ent in ents:
            aabb = product_world_aabb(ent, settings)
            if aabb is None:
                continue
            kind = _product_kind(ent)
            rec = {
                "global_id": getattr(ent, "GlobalId", None),
                "name": getattr(ent, "Name", None),
                "ifc_class": ent.is_a(),
                "kind": kind,
                "aabb": aabb,
            }
            products.append(rec)
            aabbs.append(aabb)
            # Capsule along the longest AABB edge (column ≈ vertical, beam ≈ horizontal).
            xmin, ymin, zmin, xmax, ymax, zmax = aabb
            dx, dy, dz = xmax - xmin, ymax - ymin, zmax - zmin
            cx, cy, cz = (xmin + xmax) / 2.0, (ymin + ymax) / 2.0, (zmin + zmax) / 2.0
            if dz >= dx and dz >= dy:
                a, b = (cx, cy, zmin), (cx, cy, zmax)
                radius = max(dx, dy) / 2.0
            elif dx >= dy:
                a, b = (xmin, cy, cz), (xmax, cy, cz)
                radius = max(dy, dz) / 2.0
            else:
                a, b = (cx, ymin, cz), (cx, ymax, cz)
                radius = max(dx, dz) / 2.0
            capsules.append({"a": a, "b": b, "radius": radius, "ifc_class": ent.is_a(), "kind": kind})

    structure = sum(1 for r in products if r["kind"] == "structure")
    equipment = sum(1 for r in products if r["kind"] == "equipment")
    return {
        "aabbs": aabbs,
        "capsules": capsules,
        "products": products,
        "structure_count": structure,
        "equipment_count": equipment,
        "path": str(p),
        "schema": model.schema,
        "wall": None,
    }


def attach_ifc_obstacles(graph: TopologyGraph, path: str | Path) -> dict[str, Any]:
    """Store IFC obstacles on ``graph.metadata['ifc_obstacles']`` for A* / clash."""
    obs = load_ifc_obstacles(path)
    graph.metadata["ifc_obstacles"] = obs
    return obs


def public_rack_path() -> Path:
    return PUBLIC_RACK_IFC
