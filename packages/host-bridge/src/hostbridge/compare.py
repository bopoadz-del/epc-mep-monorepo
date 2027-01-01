"""Whether two IFC files are the same building, apart from what was meant to change.

A host program writes an approved move into its open model. It may also change
things nobody asked for: a storey's height, a placement that many elements
share, a property. So the file from before the write and the file from after it
are compared whole, entry by entry, and not only where the change was expected.

:func:`index_model` reads one file. :func:`compare` sets two of them side by
side, and :meth:`Comparison.beyond` answers the one question a write is held
to: apart from exactly these elements, moved by exactly these vectors, is it the
same building?

How two files are matched
-------------------------
Entries with a GlobalId (elements, storeys, relationships, property sets, types,
the project) are matched by it, attribute by attribute. An attribute that holds
other entries is compared by what those say, however they are numbered: a host
that writes a placement again gives it new entry numbers, and that is no change.
Entries without a GlobalId that nothing else refers to (styles, layers) are
counted by kind and content.

A product's ``ObjectPlacement`` is not compared as written. Where the product
stands in the world is worked out through the whole chain of placements and
compared as a position, because a host may rewrite a placement relative to
another parent and leave the product exactly where it was.

What is not compared
--------------------
The header, apart from the schema: it holds the file name, the time and the
program that wrote it. And ``OwnerHistory``: it records who changed an entry
last and with what, and hosts write a new one for whatever they touch. The
entries whose history changed are listed (:attr:`Comparison.history`) and are
not counted as a difference in the building.

Tolerances
----------
A host keeps positions as it sees fit. Blender keeps them as 32-bit numbers,
which are 0.008 mm apart at 100 m from the origin and 0.06 mm apart at 1 km, so
a placement that it has written again need not be the one it read to the last
digit. :data:`POSITION_TOLERANCE_MM` and :data:`DIRECTION_TOLERANCE` are what was
measured on real writes; see docs/host-bridge.md.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from eng_common.ifc import open_model

Vector = tuple[float, float, float]
Matrix = tuple[tuple[float, float, float, float], ...]

#: A product that stands this much or less from where it stood has not moved, and a
#: move that ends this much or less from where it was meant to has been made.
POSITION_TOLERANCE_MM = 0.05
#: The same for the three axes of a placement, which are lengths of one: the most any
#: of their nine figures may differ by. Over ten metres of element that is 0.02 mm.
DIRECTION_TOLERANCE = 2e-6

#: Attributes that are told apart from the rest of what an entry says.
PLACEMENT, SHAPE, HISTORY = "ObjectPlacement", "Representation", "OwnerHistory"

_ENTRY = re.compile(r"^#(\d+)=([A-Z0-9_]+)\((.*)\);\s*$", re.MULTILINE)
#: A text, a reference, or one of the three marks that give a list its form.
_TOKEN = re.compile(r"'(?:[^']|'')*'|#(\d+)|[(),]")


class CannotCompare(ValueError):
    """A model cannot be indexed, with the reason."""


@dataclass(frozen=True)
class Entry:
    """One entry with a GlobalId."""

    global_id: str
    ifc_type: str
    name: str
    #: What each attribute says, by its name; references are replaced by what they refer to.
    parts: Mapping[str, str]
    #: The entries with a GlobalId that this one refers to directly.
    refers_to: tuple[str, ...]
    is_product: bool = False
    #: Where a product stands: its placement in the world, lengths in the model's own unit.
    world: Matrix | None = None
    #: The product whose placement this one's is given relative to, if any.
    placed_on: str | None = None


@dataclass(frozen=True)
class ModelIndex:
    """What one IFC file says, in a form that can be set beside another's."""

    path: str
    schema: str
    #: Millimetres in one length unit of the model.
    unit_mm: float
    entries: Mapping[str, Entry]
    #: Entries without a GlobalId that nothing refers to, counted by kind and content.
    loose: Mapping[tuple[str, str], int]
    #: GlobalIds that more than one entry carries. Such entries are kept as ``id``, ``id~2``, ...
    duplicated: tuple[str, ...]
    entry_count: int

    def products(self) -> list[Entry]:
        return [e for e in self.entries.values() if e.is_product]


@dataclass(frozen=True)
class ProductChange:
    """One product that is not what it was."""

    global_id: str
    ifc_type: str
    name: str
    #: How far it stands from where it stood, in millimetres; ``None`` if it has not moved.
    moved_mm: Vector | None = None
    #: Its axes point another way, or it has no placement that a position can be worked out from any more.
    turned: bool = False
    shape: bool = False
    #: The attributes of its own that changed, placement, shape and history apart.
    attributes: tuple[str, ...] = ()
    #: The kinds of relationship it is in that were added, removed or changed.
    relationships: tuple[str, ...] = ()
    #: The product its placement is given relative to in the first file.
    placed_on: str | None = None

    def describe(self) -> str:
        said = []
        if self.moved_mm is not None:
            said.append("moved by ({:.3f}, {:.3f}, {:.3f}) mm".format(*self.moved_mm))
        if self.turned:
            said.append("turned")
        if self.shape:
            said.append("shape changed")
        if self.attributes:
            said.append("changed " + ", ".join(self.attributes))
        if self.relationships:
            said.append("relationships changed: " + ", ".join(self.relationships))
        return f"{self.ifc_type} {self.name!r} ({self.global_id}): " + "; ".join(said)


@dataclass(frozen=True)
class OtherChange:
    """A difference that is not in a product: a relationship, a property set, a type, the project, a style."""

    kind: str  # "changed", "added" or "removed"
    ifc_type: str
    global_id: str | None = None
    name: str = ""
    attributes: tuple[str, ...] = ()
    count: int = 1

    def describe(self) -> str:
        if self.global_id is None:
            return f"{self.count} {self.ifc_type} without a GlobalId {self.kind}"
        what = f": {', '.join(self.attributes)}" if self.attributes else ""
        return f"{self.ifc_type} {self.name!r} ({self.global_id}) {self.kind}{what}"


@dataclass(frozen=True)
class Comparison:
    """Every difference between two models."""

    before: ModelIndex
    after: ModelIndex
    #: The two schemas, when they are not the same one.
    schema: tuple[str, str] | None
    products: tuple[ProductChange, ...]
    added: tuple[Entry, ...]
    removed: tuple[Entry, ...]
    other: tuple[OtherChange, ...]
    #: The entries whose ``OwnerHistory`` changed. Not a difference in the building.
    history: tuple[str, ...] = field(default=())

    @property
    def same(self) -> bool:
        """Nothing differs at all, history apart."""
        return not (self.schema or self.products or self.added or self.removed or self.other)

    def moved(self) -> dict[str, Vector]:
        return {p.global_id: p.moved_mm for p in self.products if p.moved_mm is not None}

    def beyond(self, moves: Mapping[str, Sequence[float]], tolerance_mm: float = POSITION_TOLERANCE_MM) -> list[str]:
        """What differs apart from these elements having moved by these vectors, in millimetres.

        Empty when the second model is the first with exactly these moves made,
        and nothing else. A move that was not made, or not made by that much, is
        in the list as well.
        """
        found: list[str] = []
        if self.schema:
            found.append(f"the schema changed from {self.schema[0]} to {self.schema[1]}")
        for gid in sorted(set(moves) & set(self.before.duplicated)):
            found.append(f"the GlobalId {gid} names more than one entry, so a move of it has no one meaning")
        changed = {p.global_id: p for p in self.products}
        for gid, wanted in sorted(moves.items()):
            if gid in self.before.duplicated:
                continue
            entry = self.before.entries.get(gid)
            if entry is None or not entry.is_product:
                found.append(f"{gid} was to be moved and is no product of the model")
                continue
            vector = (float(wanted[0]), float(wanted[1]), float(wanted[2]))
            change = changed.pop(gid, None)
            made = change.moved_mm if change is not None and change.moved_mm is not None else (0.0, 0.0, 0.0)
            off = math.dist(made, vector)
            if off > tolerance_mm:
                found.append(
                    f"{entry.ifc_type} {entry.name!r} ({gid}) was to move by ({vector[0]:.3f}, {vector[1]:.3f}, "
                    f"{vector[2]:.3f}) mm and moved by ({made[0]:.3f}, {made[1]:.3f}, {made[2]:.3f}) mm"
                )
            if change is not None and (change.turned or change.shape or change.attributes or change.relationships):
                rest = ProductChange(
                    change.global_id, change.ifc_type, change.name, None, change.turned, change.shape,
                    change.attributes, change.relationships,
                )
                found.append(rest.describe())
        for change in changed.values():
            carried = f", whose placement is given from {change.placed_on}" if change.placed_on in moves else ""
            found.append(change.describe() + carried)
        found += [f"added: {e.ifc_type} {e.name!r} ({e.global_id})" for e in self.added]
        found += [f"removed: {e.ifc_type} {e.name!r} ({e.global_id})" for e in self.removed]
        found += [o.describe() for o in self.other]
        return found


# --- reading one model ---------------------------------------------------------


def _digest(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=16).hexdigest()


def _top_level(tokens: list[tuple[str, int, int]], args: str) -> list[str]:
    """The arguments of an entry, one text for each, split at the commas outside every bracket and text."""
    out, depth, start = [], 0, 0
    for token, begin, end in tokens:
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        elif token == "," and depth == 0:
            out.append(args[start:begin])
            start = end
    out.append(args[start:])
    return out


class _Reader:
    """Works out what every entry of one model says."""

    def __init__(self, model: Any):
        self.model = model
        text = model.to_string()
        data = text.find("\nDATA;")
        if data < 0:
            raise CannotCompare("the model has no data section")
        self.lines: dict[int, tuple[str, str]] = {int(m[1]): (m[2], m[3]) for m in _ENTRY.finditer(text, data)}
        del text
        if len(self.lines) != len(model.entity_names()):
            raise CannotCompare(
                f"the model holds {len(model.entity_names())} entries and {len(self.lines)} of them can be told apart "
                "in its text: an entry runs over more than one line"
            )
        self.rooted: dict[int, str] = {}
        for entity in model.by_type("IfcRoot"):
            self.rooted[entity.id()] = entity.GlobalId
        seen = Counter(self.rooted.values())
        self.duplicated = tuple(sorted(g for g, n in seen.items() if n > 1 or g is None))
        if None in seen:
            raise CannotCompare("an entry of the model has no GlobalId where the schema demands one")
        # A GlobalId that several entries carry cannot tell them apart. They are kept in the order of the file.
        nth: Counter[str] = Counter()
        self.key: dict[int, str] = {}
        for step_id in sorted(self.rooted):
            gid = self.rooted[step_id]
            nth[gid] += 1
            self.key[step_id] = gid if nth[gid] == 1 else f"{gid}~{nth[gid]}"
        self.referred: set[int] = set()
        self._says: dict[int, str] = {}
        self._names: dict[str, tuple[str, list[str]]] = {}

    def says(self, step_id: int) -> str:
        """What an entry says: its GlobalId if it has one, otherwise a digest of its type and its content."""
        if step_id in self.rooted:
            return "@" + self.key[step_id]
        known = self._says.get(step_id)
        if known is not None:
            return known
        # Depth first without recursion: a chain of placements or a long curve can be thousands deep.
        stack = [step_id]
        open_: set[int] = set()
        while stack:
            current = stack[-1]
            if current in self._says:
                stack.pop()
                continue
            if current not in self.lines:
                raise CannotCompare(f"the model refers to #{current}, which it does not contain")
            ifc_type, args = self.lines[current]
            wanted = [
                int(m[1]) for m in _TOKEN.finditer(args)
                if m[1] and int(m[1]) not in self.rooted and int(m[1]) not in self._says
            ]
            if wanted and current not in open_:
                open_.add(current)
                stack.extend(wanted)
                continue
            # Second visit: everything below is known, or refers back up here, which IFC does not allow.
            self._says[current] = _digest(ifc_type + "(" + self._resolved(args, loop=open_) + ")")
            open_.discard(current)
            stack.pop()
        return self._says[step_id]

    def _resolved(self, args: str, loop: set[int] | None = None) -> str:
        """``args`` with every reference replaced by what the entry it refers to says."""

        def swap(match: re.Match[str]) -> str:
            if not match[1]:
                return match[0]
            step_id = int(match[1])
            self.referred.add(step_id)
            if step_id in self.rooted:
                return "@" + self.key[step_id]
            if loop is not None and step_id not in self._says:
                return "<loop>"
            return self.says(step_id)

        return _TOKEN.sub(swap, args)

    def attribute_names(self, ifc_type: str) -> tuple[str, list[str]]:
        """The schema's spelling of a type, and the names of its attributes in the order they are written."""
        if ifc_type not in self._names:
            import ifcopenshell

            declaration = ifcopenshell.schema_by_name(self.model.schema_identifier).declaration_by_name(ifc_type)
            self._names[ifc_type] = (
                declaration.name(), [a.name() for a in declaration.as_entity().all_attributes()]
            )
        return self._names[ifc_type]

    def entry(self, step_id: int, products: Mapping[int, Any], owner_of: Mapping[int, str]) -> Entry:
        ifc_type, args = self.lines[step_id]
        name, attributes = self.attribute_names(ifc_type)
        tokens = [(m[0] if not m[1] else "#", m.start(), m.end()) for m in _TOKEN.finditer(args)]
        values = _top_level(tokens, args)
        if len(values) != len(attributes):
            raise CannotCompare(f"#{step_id} is an {name} with {len(values)} values where the schema has {len(attributes)}")
        refers = [self.key[int(m[1])] for m in _TOKEN.finditer(args) if m[1] and int(m[1]) in self.rooted]
        parts = {attribute: self._resolved(value) for attribute, value in zip(attributes, values, strict=True)}
        product = products.get(step_id)
        world, placed_on = None, None
        if product is not None:
            placement = product.ObjectPlacement
            if placement is not None and placement.is_a("IfcLocalPlacement"):
                world = _world(placement)
                parent = placement.PlacementRelTo
                placed_on = owner_of.get(parent.id()) if parent is not None else None
        label = parts.get("Name", "$")
        return Entry(
            global_id=self.key[step_id],
            ifc_type=name,
            name=_text(label) if label.startswith("'") else "",
            parts=parts,
            refers_to=tuple(dict.fromkeys(refers)),
            is_product=product is not None,
            world=world,
            placed_on=placed_on,
        )


_ESCAPE = re.compile(r"\\X2\\([0-9A-F]+)\\X0\\|\\X\\([0-9A-F]{2})|\\S\\(.)|''|\\\\")


def _text(written: str) -> str:
    """A text as it is written in a STEP file, read back. Used for names in messages only."""

    def read(match: re.Match[str]) -> str:
        if match[1]:
            return "".join(chr(int(match[1][i : i + 4], 16)) for i in range(0, len(match[1]) - 3, 4))
        if match[2]:
            return chr(int(match[2], 16))
        if match[3]:
            return chr(ord(match[3]) + 128)
        return "'" if match[0] == "''" else "\\"

    return _ESCAPE.sub(read, written[1:-1])


def _world(placement: Any) -> Matrix:
    import ifcopenshell.util.placement

    matrix = ifcopenshell.util.placement.get_local_placement(placement)
    return tuple(tuple(float(v) for v in row) for row in matrix)  # type: ignore[return-value]


def index_model(path: str | os.PathLike[str]) -> ModelIndex:
    """Read one IFC file. A damaged one raises, as :func:`eng_common.ifc.open_model` does."""
    import ifcopenshell.util.unit

    model = open_model(path)
    reader = _Reader(model)
    products = {p.id(): p for p in model.by_type("IfcProduct")}
    # Whose placement a placement is. One that several products share is theirs together.
    owner_of: dict[int, str] = {}
    for step_id, product in products.items():
        placement = product.ObjectPlacement
        if placement is not None:
            owner_of.setdefault(placement.id(), reader.key[step_id])
    entries = {reader.key[i]: reader.entry(i, products, owner_of) for i in sorted(reader.rooted)}
    for step_id in reader.lines:
        if step_id not in reader.rooted:
            reader.says(step_id)
            reader._resolved(reader.lines[step_id][1])
    loose: Counter[tuple[str, str]] = Counter()
    for step_id, (ifc_type, _) in reader.lines.items():
        if step_id not in reader.rooted and step_id not in reader.referred:
            loose[reader.attribute_names(ifc_type)[0], reader.says(step_id)] += 1
    return ModelIndex(
        path=os.fspath(path),
        schema=str(model.schema_identifier),
        unit_mm=float(ifcopenshell.util.unit.calculate_unit_scale(model)) * 1000.0,
        entries=entries,
        loose=dict(loose),
        duplicated=reader.duplicated,
        entry_count=len(reader.lines),
    )


# --- setting two models side by side -------------------------------------------


def _stands(entry: Entry, unit_mm: float) -> tuple[Vector, tuple[float, ...]] | None:
    if entry.world is None:
        return None
    m = entry.world
    position = (m[0][3] * unit_mm, m[1][3] * unit_mm, m[2][3] * unit_mm)
    return position, tuple(m[i][j] for i in range(3) for j in range(3))


def compare(
    before: ModelIndex,
    after: ModelIndex,
    tolerance_mm: float = POSITION_TOLERANCE_MM,
    direction_tolerance: float = DIRECTION_TOLERANCE,
) -> Comparison:
    """Every difference between two models, the first being the one from before."""
    products: dict[str, dict[str, Any]] = {}
    other: list[OtherChange] = []
    history: list[str] = []

    def note(gid: str) -> dict[str, Any]:
        return products.setdefault(
            gid, {"moved_mm": None, "turned": False, "shape": False, "attributes": [], "relationships": []}
        )

    def touches(entry: Entry, kind: str) -> None:
        """A relationship that is not what it was is a change to every product it holds."""
        if not entry.ifc_type.startswith("IfcRel"):
            return
        for gid in entry.refers_to:
            held = before.entries.get(gid) or after.entries.get(gid)
            if held is not None and held.is_product and gid in before.entries and gid in after.entries:
                relationships = note(gid)["relationships"]
                if entry.ifc_type not in relationships:
                    relationships.append(entry.ifc_type)

    for gid, was in before.entries.items():
        now = after.entries.get(gid)
        if now is None:
            touches(was, "removed")
            continue
        differing = [a for a in was.parts.keys() | now.parts.keys() if was.parts.get(a) != now.parts.get(a)]
        if was.ifc_type != now.ifc_type:
            differing.append("its type")
        if HISTORY in differing:
            differing.remove(HISTORY)
            history.append(gid)
        if was.is_product and now.is_product:
            if PLACEMENT in differing:
                differing.remove(PLACEMENT)
            a, b = _stands(was, before.unit_mm), _stands(now, after.unit_mm)
            if a is None or b is None:
                if was.parts.get(PLACEMENT) != now.parts.get(PLACEMENT):
                    note(gid)["turned"] = True
            else:
                delta = (b[0][0] - a[0][0], b[0][1] - a[0][1], b[0][2] - a[0][2])
                if math.dist(delta, (0.0, 0.0, 0.0)) > tolerance_mm:
                    note(gid)["moved_mm"] = delta
                if max(abs(p - q) for p, q in zip(a[1], b[1], strict=True)) > direction_tolerance:
                    note(gid)["turned"] = True
            if SHAPE in differing:
                differing.remove(SHAPE)
                note(gid)["shape"] = True
            if differing:
                note(gid)["attributes"] += sorted(differing)
        elif differing:
            other.append(OtherChange("changed", now.ifc_type, gid, now.name, tuple(sorted(differing))))
            touches(was, "changed")
            touches(now, "changed")

    added = [e for gid, e in after.entries.items() if gid not in before.entries]
    removed = [e for gid, e in before.entries.items() if gid not in after.entries]
    for entry in added:
        touches(entry, "added")
    for kind, entries in (("added", added), ("removed", removed)):
        other += [OtherChange(kind, e.ifc_type, e.global_id, e.name) for e in entries if not e.is_product]

    gone = Counter(before.loose)
    gone.subtract(after.loose)
    by_type: dict[tuple[str, str], int] = {}
    for (ifc_type, _), count in gone.items():
        if count:
            kind = "removed" if count > 0 else "added"
            by_type[kind, ifc_type] = by_type.get((kind, ifc_type), 0) + abs(count)
    other += [OtherChange(kind, ifc_type, count=count) for (kind, ifc_type), count in sorted(by_type.items())]

    changes = []
    for gid, found in products.items():
        if found["moved_mm"] is None and not (
            found["turned"] or found["shape"] or found["attributes"] or found["relationships"]
        ):
            continue
        entry = before.entries[gid]
        changes.append(
            ProductChange(
                gid, entry.ifc_type, entry.name, found["moved_mm"], found["turned"], found["shape"],
                tuple(found["attributes"]), tuple(sorted(found["relationships"])), entry.placed_on,
            )
        )
    return Comparison(
        before=before,
        after=after,
        schema=None if before.schema == after.schema else (before.schema, after.schema),
        products=tuple(sorted(changes, key=lambda c: c.global_id)),
        added=tuple(e for e in added if e.is_product),
        removed=tuple(e for e in removed if e.is_product),
        other=tuple(other),
        history=tuple(sorted(history)),
    )


def compare_files(
    before: str | os.PathLike[str], after: str | os.PathLike[str], tolerance_mm: float = POSITION_TOLERANCE_MM
) -> Comparison:
    """:func:`compare` of two files."""
    return compare(index_model(before), index_model(after), tolerance_mm)
