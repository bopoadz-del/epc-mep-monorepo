"""Adapter between the service and the vendored kit.

Nothing in here decides whether a pair clashes. That judgement belongs to
``app.blocks.geometry_engine`` and is not reimplemented, wrapped in a heuristic,
or second-guessed. What this module owns is everything around the judgement:
loading a model once, caching the meshes by model hash, choosing which pairs are
worth handing to the engine, and translating an element so a proposed move can
be re-judged by the same engine that condemned it.

The pre-filter deserves a note. Bounding boxes are padded by the largest
clearance any loaded rule can demand before they are tested for overlap. An
unpadded box test would discard exactly the near-miss pairs a clearance check
exists to find, and it would do so silently -- the pairs would simply never
appear, and their absence would read as a clean model.
"""
from __future__ import annotations

import itertools
import pickle
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from app.blocks import (  # type: ignore[attr-defined]
    connectivity,
    geometry_engine,
    ifc_loader,
)  # app.blocks.__path__ is set at runtime; see app/blocks/__init__.py
from app.blocks.clearance_rules import Rule
from app.kit.ports import read_joints
from eng_common.hashing import file_sha256
from eng_common.ifc import IncompleteModel, open_model

#: 4: the joints in a cached model are read by app.kit.ports, also from nested ports.
MESH_CACHE_VERSION = 4

Vector3 = tuple[float, float, float]

#: Shorter than this, in millimetres, a displacement is the rounding of a move taken back.
NO_MOVE_MM = 1e-6


class NothingToJudge(ValueError):
    """The model opened, and holds no element with a shape to check."""


@dataclass
class LoadedModel:
    """One IFC, meshed and indexed. Reused across every zone of a run."""

    path: Path
    sha256: str
    elements: list[Any] = field(default_factory=list)
    graph: Any = None
    #: Elements of the types the kit judges that have no shape to judge; see
    #: :func:`_without_a_shape`. ``None`` when only part of the model was loaded.
    unjudged: list[dict[str, str]] | None = field(default_factory=list)
    alias_report: dict = field(default_factory=dict)
    #: How far each element stands from where the file has it, in mm by GlobalId.
    moves: dict[str, Vector3] = field(default_factory=dict)
    _as_loaded: list[Any] | None = field(default=None, repr=False)

    def moved(self, offsets: dict[str, Vector3]) -> LoadedModel:
        """This model with ``offsets`` (mm by GlobalId) added to where its elements stand.

        A copy: the loaded one is shared. Every position is measured from the file,
        so an element whose moves add up to nothing is exactly where it was.
        """
        changed = {gid: v for gid, v in offsets.items() if is_move(v)}
        if not changed:
            return self
        moves = dict(self.moves)
        for gid, v in changed.items():
            total = plus(moves.pop(gid, (0.0, 0.0, 0.0)), v)
            if is_move(total):
                moves[gid] = total
        as_loaded = self._as_loaded if self._as_loaded is not None else self.elements
        elements = [
            now if now.global_id not in changed
            else translated(was, moves[now.global_id]) if now.global_id in moves
            else was
            for now, was in zip(self.elements, as_loaded, strict=True)
        ]
        return replace(self, elements=elements, moves=moves, _as_loaded=as_loaded)

    def as_loaded(self) -> LoadedModel:
        """This model with every element where the file has it."""
        return self if self._as_loaded is None else replace(self, elements=self._as_loaded, moves={}, _as_loaded=None)

    @property
    def by_id(self) -> dict[str, Any]:
        return {e.global_id: e for e in self.elements}

    def element(self, gid: str) -> Any | None:
        return self.by_id.get(gid)


def _cache_path(cache_dir: Path, sha: str) -> Path:
    return cache_dir / f"{sha}.v{MESH_CACHE_VERSION}.meshes"


def load_model(
    ifc_path: str | Path,
    cache_dir: str | Path | None = None,
    include_structural: bool = True,
    limit: int | None = None,
    aliases_path: str | Path | None = None,
) -> LoadedModel:
    """Mesh a model, or restore the meshes from cache keyed on its content hash.

    The cache key is the file's sha256, not its name or mtime: two uploads of
    the same bytes are the same model whatever they were called, and a file
    edited in place is a different model even if the name did not change.

    System aliases are applied here, on every path including a cache hit, and
    the cache stores the pre-alias systems. That ordering is deliberate: it
    guarantees two loads of the same model with the same alias table produce
    identical systems, so the resolver can never judge against a vocabulary the
    ingest did not use.
    """
    path = Path(ifc_path)
    sha = file_sha256(path)

    cached = None
    if cache_dir is not None:
        cached = _cache_path(Path(cache_dir), sha)
        if cached.exists():
            try:
                with cached.open("rb") as fh:
                    payload = pickle.load(fh)
                restored = LoadedModel(
                    path=path,
                    sha256=sha,
                    elements=payload["elements"],
                    graph=payload["graph"],
                    unjudged=payload["unjudged"],
                )
                _alias(restored, aliases_path)
                return restored
            except Exception:
                # A cache that cannot be read is a cache miss, never a failure:
                # the model is right there and can simply be meshed again.
                cached.unlink(missing_ok=True)

    # First, because it refuses a damaged file. The kit's loader would read what
    # is left of one and say nothing of the rest.
    raw = open_model(path)
    elements = list(
        ifc_loader.load_elements(path, include_structural=include_structural, limit=limit)
    )
    graph = read_joints(raw)
    unjudged = _without_a_shape(raw, elements, include_structural) if limit is None else None

    loaded = LoadedModel(path=path, sha256=sha, elements=elements, graph=graph, unjudged=unjudged)

    if cached is not None:
        cached.parent.mkdir(parents=True, exist_ok=True)
        # Written aside and moved into place, so a second run on the same model
        # never reads half a cache file.
        partial = cached.with_name(f".{uuid.uuid4().hex}.partial")
        with partial.open("wb") as fh:
            pickle.dump(
                {"elements": elements, "graph": graph, "unjudged": unjudged},
                fh,
                protocol=pickle.HIGHEST_PROTOCOL,
            )
        partial.replace(cached)

    _alias(loaded, aliases_path)
    return loaded


def _without_a_shape(raw: Any, elements: list[Any], include_structural: bool) -> list[dict[str, str]]:
    """The elements the kit's loader looked for and passed over, by entry number.

    It passes over an element it can make no mesh of -- no shape in the file,
    only lines, or a body the geometry library cannot build -- and leaves saying
    so to the caller. An element that is only the sum of its parts is not one of
    them if every part was judged. Two elements that share a GlobalId and a name
    cannot be told apart, so the count is right and the wrong one may be named.
    """
    wanted = [*ifc_loader.MEP_TYPES_IFC4, *ifc_loader.MEP_TYPES_COMMON]
    if include_structural:
        wanted += ifc_loader.STRUCTURAL_TYPES
    products: dict[int, Any] = {}
    for ifc_type in wanted:
        try:
            products.update((p.id(), p) for p in raw.by_type(ifc_type))
        except RuntimeError:  # the file's schema does not have this type
            continue

    # Counted, and by name as well: two elements of a real export can share a GlobalId.
    loaded = Counter((e.global_id, e.name) for e in elements)
    listed: dict[int, dict[str, str]] = {}
    judged: set[int] = set()
    for number, product in sorted(products.items()):
        gid, name = product.GlobalId or f"id_{number}", product.Name or ""
        if not (isinstance(gid, str) and isinstance(name, str)):
            raise IncompleteModel(
                f"the IFC model is damaged: the entry #{number} has no text where its GlobalId and name belong. "
                "Export or copy the file again."
            )
        if loaded[gid, name]:
            loaded[gid, name] -= 1
            judged.add(number)
        else:
            listed[number] = {"global_id": gid, "ifc_type": product.is_a(), "name": name}
    judged |= _judged_through_parts(raw, judged)
    return [element for number, element in listed.items() if number not in judged]


def _judged_through_parts(raw: Any, judged: set[int]) -> set[int]:
    """The elements that have no body of their own and whose every part is in ``judged`` or is one of these."""
    parts: dict[int, set[int]] = defaultdict(set)
    wholes: dict[int, dict[int, Any]] = defaultdict(dict)
    for part in raw.by_type("IfcElement"):
        for relation in part.Decomposes:
            whole = relation.RelatingObject
            if hasattr(whole, "Decomposes"):  # a damaged relation can name anything, or nothing
                parts[whole.id()].add(part.id())
                wholes[part.id()][whole.id()] = whole

    found: set[int] = set()
    news = list(judged)
    while news:
        for number, whole in wholes[news.pop()].items():
            if number in judged or number in found or _has_a_body(whole):
                continue
            if parts[number] <= judged | found:
                found.add(number)
                news.append(number)
    return found


def _has_a_body(element: Any) -> bool:
    shape = getattr(element, "Representation", None)
    representations = getattr(shape, "Representations", None)
    return isinstance(representations, tuple) and any(
        getattr(r, "RepresentationIdentifier", None) == "Body" for r in representations
    )


def _alias(model: LoadedModel, aliases_path: str | Path | None) -> None:
    from app.kit.systems import apply_system_aliases, load_system_aliases

    model.alias_report = apply_system_aliases(
        model.elements, load_system_aliases(aliases_path)
    )


def max_rule_gap_m(rules: list[Rule]) -> float:
    """The widest separation any rule can demand, in metres.

    This is the pre-filter pad. Using the widest rule rather than a per-pair
    lookup keeps the filter conservative: it can admit pairs that turn out not
    to need that much room, and admitting a pair costs one exact test, whereas
    excluding one loses a finding permanently.
    """
    if not rules:
        return 0.0
    return max((r.min_gap_mm for r in rules), default=0.0) / 1000.0


def candidate_pairs(
    elements: list[Any], pad_m: float, require_mep: bool = True
) -> list[tuple[Any, Any]]:
    """Pairs whose padded boxes overlap. Everything else cannot reach.

    At least one side must be MEP. Structure against structure is a structural
    coordination question, not an MEP one, and on a real model it is most of the
    pairs -- Schependomlaan is 1,364 structural elements to 73 MEP. Reporting a
    wall touching a slab to an MEP coordinator buries the nine clashes that are
    actually theirs.
    """
    pairs = []
    for a, b in itertools.combinations(elements, 2):
        if require_mep and a.discipline != "mep" and b.discipline != "mep":
            continue
        if not a.bbox or not b.bbox:
            # No box means no basis for exclusion. Hand it to the engine, which
            # will return UNJUDGED rather than a false clean.
            pairs.append((a, b))
            continue
        if geometry_engine.aabb_overlaps(a.bbox, b.bbox, pad=pad_m):
            pairs.append((a, b))
    return pairs


def _rule_for(rules: list[Rule], a: Any, b: Any):
    from app.blocks.clearance_rules import find_applicable_rule

    return find_applicable_rule(rules, getattr(a, "system", None), getattr(b, "system", None), "any")


def judge_pairs(pairs: list[tuple[Any, Any]], rules: list[Rule]) -> list[Any]:
    """Run the engine over every candidate pair, carrying the governing rule."""
    findings = []
    for a, b in pairs:
        rule = _rule_for(rules, a, b)
        findings.append(
            geometry_engine.judge_pair(
                a.global_id,
                b.global_id,
                a.mesh,
                b.mesh,
                required_clearance_m=(rule.min_gap_mm / 1000.0) if rule else None,
                rule_id=rule.rule_id if rule else None,
                category_a=getattr(a, "system", None),
                category_b=getattr(b, "system", None),
            )
        )
    return findings


def full_pass(model: LoadedModel, rules: list[Rule]) -> dict[str, Any]:
    """The whole-model clash and distance pass.

    Returns the real findings, the joints excluded by connectivity, and the
    counts that let a caller state what was tested rather than assert it.
    """
    # Size the pad from the rules that can actually fire on this model.
    from app.kit.systems import applicable_rules

    pad = max_rule_gap_m(applicable_rules(rules, model.elements))
    pairs = candidate_pairs(model.elements, pad)
    findings = judge_pairs(pairs, rules)

    real, joints = connectivity.classify_findings(
        findings,
        model.by_id,
        graph=model.graph,
        exact_backend=geometry_engine.exact_backend_available(),
    )
    return {
        "findings": real,
        "joints": joints,
        "pairs_admitted": len(pairs),
        "pairs_possible": len(model.elements) * (len(model.elements) - 1) // 2,
        "pad_m": pad,
        "exact_backend": geometry_engine.exact_backend_available(),
        "graph": model.graph.as_dict() if model.graph is not None else None,
    }


def is_move(vector_mm: Vector3) -> bool:
    return any(abs(v) > NO_MOVE_MM for v in vector_mm)


def plus(a: Vector3, b: Vector3) -> Vector3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def minus(a: Vector3, b: Vector3) -> Vector3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def translated(element: Any, vector_mm: tuple[float, float, float]) -> Any:
    """A copy of ``element`` moved by ``vector_mm``, for re-judging a proposal.

    A copy, not a mutation: the loaded model is shared by every zone in the run,
    and a monitor that moved the original would leave every later judgement
    measuring a building that does not exist.
    """
    import copy

    moved = copy.copy(element)
    dx, dy, dz = (v / 1000.0 for v in vector_mm)
    if element.mesh is not None:
        mesh = element.mesh.copy()
        mesh.apply_translation([dx, dy, dz])
        moved.mesh = mesh
        moved.bbox = tuple(mesh.bounds.flatten())
    elif element.bbox:
        b = list(element.bbox)
        moved.bbox = tuple(
            [b[0] + dx, b[1] + dy, b[2] + dz, b[3] + dx, b[4] + dy, b[5] + dz]
        )
    return moved
