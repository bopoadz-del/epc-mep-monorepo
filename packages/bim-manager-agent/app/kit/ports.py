"""Which elements the file says are joined, read from every place a file can say it.

The kit's ``connectivity.build_graph`` finds the element a port belongs to through
``IfcRelConnectsPortToElement`` or the port's ``ContainedIn``. An IFC4 file nests
a port to its element instead (``IfcRelNests``); that is what IfcOpenShell's own
authoring API writes. The kit then finds no element for either port of a joint and
drops it, and joins the ports of one element to each other by their own ids. A model
that records every joint reads as one that records none on any element.

The kit is pinned and is not edited. Its graph is taken and completed here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.blocks import connectivity  # type: ignore[attr-defined]


@dataclass
class Joints(connectivity.ConnectivityGraph):  # type: ignore[misc]
    """The joints between elements that the file records."""

    #: Joints between two ports where the file names no element for one of them, or for either.
    unresolved: int = 0

    @property
    def available(self) -> bool:
        """Whether the file records a joint between two elements at all.

        Ports that are connected to nothing, or to nothing the file names, say
        nothing about any element.
        """
        return bool(self.edges)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = dict(super().as_dict())
        if self.unresolved:
            out["connections_unresolved"] = self.unresolved
        return out


def _of(model: Any, ifc_type: str) -> list[Any]:
    try:
        return list(model.by_type(ifc_type))
    except RuntimeError:  # the schema of this file has no such type
        return []


def read_joints(model: Any) -> Joints:
    """The kit's graph, with the ports an IFC4 file nests to their elements resolved as well."""
    kit = connectivity.build_graph(model)
    ports = {port.id(): port for port in _of(model, "IfcPort")}

    owner: dict[int, str] = {}
    for rel in _of(model, "IfcRelConnectsPortToElement"):
        if rel.RelatingPort is not None and rel.RelatedElement is not None:
            owner[rel.RelatingPort.id()] = rel.RelatedElement.GlobalId
    for port in ports.values():
        for rel in getattr(port, "ContainedIn", None) or []:
            if rel.RelatedElement is not None:
                owner.setdefault(port.id(), rel.RelatedElement.GlobalId)
    for rel in _of(model, "IfcRelNests"):
        whole = rel.RelatingObject
        if whole is None or whole.id() in ports:
            continue
        for part in rel.RelatedObjects or []:
            if part.id() in ports:
                owner.setdefault(part.id(), whole.GlobalId)

    # The kit joins everything nested under one element to each other. For ports that
    # is a joint between two ports of the same element, under the ports' own ids.
    port_gids = {port.GlobalId for port in ports.values()}
    edges = {edge for edge in kit.edges if not edge & port_gids}
    unresolved = 0
    for rel in _of(model, "IfcRelConnectsPorts"):
        if rel.RelatingPort is None or rel.RelatedPort is None:
            continue
        a, b = owner.get(rel.RelatingPort.id()), owner.get(rel.RelatedPort.id())
        if a is None or b is None:
            unresolved += 1
        elif a != b:
            edges.add(frozenset((a, b)))
    return Joints(
        edges=edges,
        ports_seen=kit.ports_seen,
        connections_seen=kit.connections_seen,
        nests_seen=kit.nests_seen,
        unresolved=unresolved,
    )
