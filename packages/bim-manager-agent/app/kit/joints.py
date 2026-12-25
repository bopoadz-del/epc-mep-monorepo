"""Which elements are joined, and which only look it.

A model that carries ports says what is joined to what, and that is a fact about
the file. Most exports carry none. What is left then is geometry: a fitting and
its pipe are modelled so that they meet. Two pieces of one system that meet are a
*possible* joint, and never more than that. They can be two services laid against
each other, and a joint modelled with a gap is not found at all. So the two kinds
are kept apart here, and nothing that rests on the second may be called proven.

Pieces of different systems that meet are not taken for a joint. That is the kit's
own rule (``connectivity.joint_reason``), and it holds for overlapping pieces as
well: a pipe pushed into its socket overlaps it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.blocks import geometry_engine  # type: ignore[attr-defined]
from app.kit.engine import LoadedModel, Vector3, minus

#: How far a joined element may move before the joint is considered broken. A
#: fitting and its pipe are modelled coincident; any real separation is a break.
#: For the same reason two surfaces further apart than this do not meet.
JOINT_TOLERANCE_MM = 1.0


@dataclass
class JoinedRun:
    """An element and everything that hangs on it, one piece after another."""

    gids: list[str]
    #: The pairs in it that only touch. Whether they are joints is for a person to say.
    by_contact: list[tuple[str, str]] = field(default_factory=list)


def recorded_joints(model: LoadedModel, gid: str) -> list[str]:
    """What the file says this element is joined to, by GlobalId, also where that has no shape."""
    edges = getattr(model.graph, "edges", None) or ()
    return sorted({other for edge in edges if gid in edge for other in edge if other != gid})


def touching(model: LoadedModel, gid: str) -> list[tuple[Any, bool]]:
    """The elements of the same system that meet this one in the file: possible joints.

    Each with whether the two overlap, which a joint can and a real clash always does.
    Measured where the file has them. What an accepted move put beside this element
    was never joined to it.
    """
    drawn = model.as_loaded().by_id
    element = drawn.get(gid)
    if element is None or not element.bbox or element.system is None:
        return []
    tolerance_m = JOINT_TOLERANCE_MM / 1000.0
    found = []
    for other in drawn.values():
        if other.global_id == gid or other.system != element.system or not other.bbox:
            continue
        if not geometry_engine.aabb_overlaps(element.bbox, other.bbox, pad=tolerance_m):
            continue
        finding = geometry_engine.judge_pair(gid, other.global_id, element.mesh, other.mesh)
        overlap = finding.kind == geometry_engine.KIND_CLASH
        if overlap or (finding.distance_m is not None and finding.distance_m <= tolerance_m):
            found.append((other, overlap))
    return sorted(found, key=lambda f: f[0].global_id)


def joined_run(model: LoadedModel, gid: str) -> JoinedRun:
    """Everything that has to go along if this element is moved and nothing may come apart."""
    run, by_contact, seen, waiting = [gid], [], {gid}, [gid]
    while waiting:
        here = waiting.pop(0)
        recorded = [g for g in recorded_joints(model, here) if model.element(g) is not None]
        met = [e.global_id for e, _ in touching(model, here) if e.global_id not in recorded]
        by_contact += [(here, g) for g in met if (g, here) not in by_contact]
        for other in [*recorded, *met]:
            if other not in seen:
                seen.add(other)
                run.append(other)
                waiting.append(other)
    return JoinedRun(run, by_contact)


def parted(model: LoadedModel, moving: list[str], vector_mm: Vector3, gid: str, other: str) -> bool:
    """Whether these two end further from each other than a joint can bear, as against the file.

    Against the file and not against where they stand: two pieces that were moved the
    same way one after the other are together again.
    """
    stays = (0.0, 0.0, 0.0)
    a = minus(model.moves.get(gid, stays), model.moves.get(other, stays))
    apart = [a[i] + (gid in moving) * vector_mm[i] - (other in moving) * vector_mm[i] for i in range(3)]
    return sum(v * v for v in apart) ** 0.5 > JOINT_TOLERANCE_MM
