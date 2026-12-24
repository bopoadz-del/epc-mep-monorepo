"""Constraint-based IWP release (AWP).

Constraints are data (not sticky flags):
- materials_on_site — MTO quantities received ≥ required
- drawings_ifc — drawing maturity is IFC
- scaffold — scaffold ticket present
- permit — work permit present

``release_ready`` is the conjunction. Look-ahead (released_only) lists
only IWPs that compute True.
"""

from __future__ import annotations

from typing import Any

from threadforge.graph import TopologyGraph
from threadforge.models import MaturityLevel, WorkPackage, WPType
from threadforge.mto import build_mto

CONSTRAINT_KEYS = ("materials_on_site", "drawings_ifc", "scaffold", "permit")


def materials_on_site(graph: TopologyGraph, iwp: WorkPackage) -> bool:
    """True when MTO for this IWP is present and a received flag covers it."""
    meta = iwp.metadata or {}
    if "materials_on_site" in meta:
        return bool(meta["materials_on_site"])
    received = meta.get("mto_received_kg")
    required = meta.get("weight_kg")
    if received is not None and required is not None:
        try:
            return float(received) + 1e-9 >= float(required)
        except (TypeError, ValueError):
            return False
    mto = graph.metadata.get("mto") or {}
    per_iwp = {row.get("iwp_id"): row for row in (mto.get("per_iwp") or [])}
    row = per_iwp.get(iwp.id)
    if row and meta.get("mto_received") is True:
        return True
    return False


def drawings_at_ifc(iwp: WorkPackage, drawing_maturity: str | None = None) -> bool:
    meta = iwp.metadata or {}
    if "drawings_ifc" in meta:
        return bool(meta["drawings_ifc"])
    level = drawing_maturity or meta.get("drawing_maturity") or meta.get("maturity")
    return str(level) == MaturityLevel.IFC.value


def constraint_record(
    graph: TopologyGraph,
    iwp: WorkPackage,
    drawing_maturity: str | None = None,
) -> dict[str, bool]:
    meta = iwp.metadata or {}
    rec = {
        "materials_on_site": materials_on_site(graph, iwp),
        "drawings_ifc": drawings_at_ifc(iwp, drawing_maturity),
        "scaffold": bool(meta.get("scaffold", meta.get("scaffold_ready", False))),
        "permit": bool(meta.get("permit", meta.get("permit_ready", False))),
    }
    return rec


def record_readiness(iwp: WorkPackage, stated: dict[str, bool]) -> None:
    """Keep what the site reports for one IWP: any of ``CONSTRAINT_KEYS``, each true or false."""
    unknown = sorted(set(stated) - set(CONSTRAINT_KEYS))
    if unknown:
        raise ValueError(f"unknown constraint {', '.join(unknown)}; use {', '.join(CONSTRAINT_KEYS)}")
    iwp.metadata = {**(iwp.metadata or {}), **{key: bool(value) for key, value in stated.items()}}


def release_ready(
    graph: TopologyGraph,
    iwp: WorkPackage,
    drawing_maturity: str | None = None,
) -> bool:
    rec = constraint_record(graph, iwp, drawing_maturity)
    return all(rec[k] for k in CONSTRAINT_KEYS)


def apply_iwp_release(
    graph: TopologyGraph,
    drawing_maturity: str | None = None,
) -> dict[str, Any]:
    """Stamp constraints + release_ready on every IWP. Returns pin-shaped summary."""
    if "mto" not in graph.metadata:
        graph.metadata["mto"] = build_mto(graph)
    released: list[str] = []
    blocked: list[str] = []
    rows: list[dict[str, Any]] = []
    for wp in graph.work_packages.values():
        if wp.wp_type != WPType.IWP:
            continue
        rec = constraint_record(graph, wp, drawing_maturity)
        ready = all(rec[k] for k in CONSTRAINT_KEYS)
        wp.metadata = dict(wp.metadata or {})
        wp.metadata["constraints"] = rec
        wp.metadata["release_ready"] = ready
        wp.status = "released" if ready else "planned"
        row = {"iwp_id": wp.id, "release_ready": ready, **rec}
        rows.append(row)
        if ready:
            released.append(wp.id)
        else:
            blocked.append(wp.id)
    summary = {
        "iwp_count": len(rows),
        "released": sorted(released),
        "blocked": sorted(blocked),
        "released_count": len(released),
        "rows": rows,
    }
    graph.metadata["iwp_release"] = summary
    return summary
