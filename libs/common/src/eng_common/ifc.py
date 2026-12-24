"""Opening IFC models and measuring products in world coordinates.

``ifcopenshell`` is an optional dependency (extra ``eng-common[ifc]``) and is
imported only when a function here needs it.

Coordinates are world coordinates in the model's own length unit (the unit of
its ``IfcCartesianPoint`` values -- millimetres in a model declared in mm): a
product's local placement chain (``IfcLocalPlacement.PlacementRelTo``) is
resolved all the way up, and tessellation runs with ifcopenshell's
``use-world-coords`` and ``convert-back-units`` settings, so a stored
``IfcBoundingBox`` and a tessellated shape come back in the same unit. Nothing
here rescales to SI; a caller that needs metres applies the model's unit scale.
An axis-aligned box is ``(xmin, ymin, zmin, xmax, ymax, zmax)``.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from typing import Any

Point3 = tuple[float, float, float]
AABB = tuple[float, float, float, float, float, float]
Matrix4 = list[list[float]]

_INSTALL_HINT = "ifcopenshell is required to read IFC models; install the 'ifc' extra"


class IfcopenshellMissing(ImportError):
    """``ifcopenshell`` is not installed."""


def _ifcopenshell() -> Any:
    try:
        import ifcopenshell
        import ifcopenshell.geom
    except ImportError as exc:
        raise IfcopenshellMissing(_INSTALL_HINT) from exc
    return ifcopenshell


class UnreadableModel(ValueError):
    """The file cannot be read as an IFC model."""


class IncompleteModel(UnreadableModel):
    """The file is not a whole IFC (STEP) file: not one at all, cut short, or damaged."""


#: How much of the start of the file is read to find its mark, the first token of
#: a STEP file; the margin allows for a leading comment or byte-order mark.
_START_WINDOW = 4096
_STEP_START = re.compile(rb"(?<!END-)ISO-10303-21")
_STEP_END = b"END-ISO-10303-21"

#: Strings and comments, in one pattern because either may contain the marks of
#: the other. One that never closes matches up to the end of the file, and the
#: possessive quantifier never steps back, so no file makes this slow.
_STRING_OR_COMMENT = re.compile(
    rb"""'(?:[^'\\]
          |''                       # an apostrophe
          |\\P[A-I]\\|\\X[024]\\    # a code page, or the start or end of a run of hexadecimal characters
          |\\\\                     # a backslash
          |\\S\\.                   # the next character from the upper half of the page, apostrophe or not
          |\\)*+(?:'|\Z)
        |/\*.*?(?:\*/|\Z)""",
    re.DOTALL | re.VERBOSE,
)
#: ``#12=`` and, after an opening bracket or a comma, ``#12``.
_DEFINED = re.compile(rb"#\s*(\d+)\s*=")
_REFERRED = re.compile(rb"[(,]\s*#\s*(\d+)")
_DATA_SECTION = re.compile(rb";\s*DATA\b[^;]*;")
#: What follows a semicolon in the data section and is neither the next entry nor
#: the end or start of a section: the entry that stood there has lost its number.
_STRAY = re.compile(rb";\s*(?!;|#\s*\d+\s*=|ENDSEC\b|DATA\b)\S")
#: The end of one value and the start of the next without a comma between them.
#: Three are left out: ``$$``, which a published file has and which is read as two
#: values, two texts, which read as one with an apostrophe in it, and two figures.
_NO_COMMA = re.compile(rb"""(?:''|\*|#\d++|\)|\.[A-Za-z_]\w*+\.)\s*+(?=['#$*(.\d"-])|\$\s*+(?=['#*(.\d"-])""")
#: A ``FILE_SCHEMA`` that does not hold a list of texts. ifcopenshell 0.9.0 ends the process on it.
_NO_SCHEMA_NAME = re.compile(rb"\bFILE_SCHEMA\s*\((?!\s*\(\s*'')")


def _cut_short() -> IncompleteModel:
    return IncompleteModel(
        "the IFC model is cut short: its closing END-ISO-10303-21 is missing, "
        "so elements are missing too. Export or copy the file again."
    )


def _damaged(what: str) -> IncompleteModel:
    return IncompleteModel(
        f"the IFC model is damaged: {what}, so elements may be missing too. Export or copy the file again."
    )


def _some(ids: set[int]) -> str:
    """``#3, #7, #9 and 12 more``."""
    named = ", ".join(f"#{i}" for i in sorted(ids)[:3])
    return f"{named} and {len(ids) - 3} more" if len(ids) > 3 else named


def _model_text(raw: bytes) -> bytearray:
    """The file up to its end mark, without its comments and with every string emptied.

    What follows the mark, such as a digital signature, is no part of the model.
    """
    text = bytearray()
    unclosed = ""
    done = 0
    # Piece by piece, not in one substitution. An API checks uploads in a thread,
    # and its other requests are answered between the pieces.
    for match in _STRING_OR_COMMENT.finditer(raw):
        start, end = match.span()
        text += raw[done:start]
        if raw.startswith(b"'", start):
            text += b"''"
            if end - start < 2 or not raw.endswith(b"'", start, end):
                unclosed = "a text"
        else:
            text += b" "
            if end - start < 4 or not raw.endswith(b"*/", start, end):
                unclosed = "a comment"
        done = end
    text += raw[done:]

    end_mark = text.find(_STEP_END)
    if end_mark < 0:
        raise _damaged(f"{unclosed} in it never closes") if unclosed else _cut_short()
    del text[end_mark:]
    return text


def _whole_entries(path: str | os.PathLike[str]) -> set[int]:
    """The numbers of the entries (``#12=...``) of a whole file; see :func:`require_whole_model`."""
    with open(path, "rb") as fh:
        if _STEP_START.search(fh.read(_START_WINDOW)) is None:
            raise IncompleteModel("not an IFC model: the file does not begin with ISO-10303-21")
        fh.seek(0)
        raw = fh.read()
    end_mark = raw.rfind(_STEP_END)
    if end_mark < 0:
        raise _cut_short()
    if raw.find(b"\0", 0, end_mark) >= 0:
        raise _damaged("it holds zero bytes, as a copy that failed leaves them")
    text = _model_text(raw)
    del raw

    try:
        numbers = [int(m[1]) for m in _DEFINED.finditer(text)]
        referred = {int(m[1]) for m in _REFERRED.finditer(text)}
    except ValueError as exc:  # more digits than Python turns into a number
        raise _damaged("the number of an entry in it is thousands of digits long") from exc
    entries = set(numbers)
    if len(entries) < len(numbers):
        twice = {n for n, times in Counter(numbers).items() if times > 1}
        raise _damaged(f"it holds the entry {_some(twice)} more than once")
    missing = referred - entries
    if missing:
        raise _damaged(f"it refers to {_some(missing)}, which it does not contain")
    data = _DATA_SECTION.search(text)
    if _NO_SCHEMA_NAME.search(text, 0, data.start() if data else len(text)):
        raise _damaged("its header does not name the schema it is written in")
    if data is not None:
        if _found(_STRAY, text, data.end() - 1):
            raise _damaged("an entry in it has lost its number")
        if _found(_NO_COMMA, text, data.end() - 1):
            raise _damaged("a comma is missing between two values of an entry")
    return entries


def _found(pattern: re.Pattern[bytes], text: bytearray, start: int) -> bool:
    """Whether ``pattern``, which ends before the next semicolon, is in ``text`` from the semicolon at ``start``.

    A megabyte at a time, from one semicolon to another, for the reason in :func:`_model_text`.
    """
    while start >= 0:
        end = text.find(b";", start + 1_000_000)
        if pattern.search(text, start, end + 1 or len(text)):
            return True
        start = end
    return False


def require_whole_model(path: str | os.PathLike[str]) -> None:
    """Raise :class:`IncompleteModel` unless the file is a whole STEP file, as far as its text tells.

    ISO 10303-21 opens every exchange file with ``ISO-10303-21;`` and closes it
    with ``END-ISO-10303-21;``. A copy or an upload that stopped early lacks the
    second. One that was damaged on the way has both, and refers to entries that
    are gone, holds one twice, has a text or a comment that never closes, zero
    bytes, a header without the name of its schema, text where an entry should
    begin, or two values that visibly lack a comma between them. ifcopenshell
    often gives no usable error for either: some releases end the process with a
    segmentation fault, the others return the elements that are left and say
    nothing about the rest. So the file is refused before it is opened.

    Only the text is read, never the geometry libraries. What the text cannot
    show is not claimed. An entry that nothing refers to can be gone without a
    trace, a changed figure is a figure, and an entry can lose a bracket, the
    ``#`` of a reference or some of its commas and still read as an entry.
    """
    _whole_entries(path)


def open_model(path: str | os.PathLike[str]) -> Any:
    """Open a whole IFC file as an ``ifcopenshell.file``.

    A missing path raises ``FileNotFoundError``; a file that is not a whole IFC
    model raises :class:`IncompleteModel` (see :func:`require_whole_model`). So
    does one with an entry that ifcopenshell passes over, such as one whose type
    is no type of the file's schema: it does so without an error. A file that
    ifcopenshell itself refuses raises :class:`UnreadableModel`. It need not be
    damaged: its schema may be one that ifcopenshell does not know.
    """
    entries = _whole_entries(path)
    library = _ifcopenshell()
    try:
        model = library.open(os.fspath(path))
    except library.Error as exc:
        raise UnreadableModel(
            f"the IFC library cannot read this model: {exc}. Export it again, as IFC2X3, IFC4 or IFC4X3 ADD2."
        ) from exc
    lost = entries.difference(model.entity_names())
    if lost:
        raise _damaged(f"the entry {_some(lost)} cannot be read")
    return model


def world_geometry_settings() -> Any:
    """``ifcopenshell.geom.settings`` that tessellate in world coordinates, model length unit."""
    settings = _ifcopenshell().geom.settings()
    settings.set("use-world-coords", True)
    settings.set("convert-back-units", True)
    return settings


def _identity() -> Matrix4:
    return [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]


def _matmul(a: Matrix4, b: Matrix4) -> Matrix4:
    out = [[0.0] * 4 for _ in range(4)]
    for i in range(4):
        for j in range(4):
            out[i][j] = a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j] + a[i][3] * b[3][j]
    return out


def transform_point(matrix: Matrix4, point: Point3) -> Point3:
    """Apply a 4x4 homogeneous transform to a point."""
    m, p = matrix, point
    return (
        m[0][0] * p[0] + m[0][1] * p[1] + m[0][2] * p[2] + m[0][3],
        m[1][0] * p[0] + m[1][1] * p[1] + m[1][2] * p[2] + m[1][3],
        m[2][0] * p[0] + m[2][1] * p[1] + m[2][2] * p[2] + m[2][3],
    )


def _cross(a: Point3, b: Point3) -> Point3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(v: Point3) -> Point3:
    length = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]) ** 0.5
    if length < 1e-18:
        return (0.0, 0.0, 0.0)
    return (v[0] / length, v[1] / length, v[2] / length)


def _point3(values: Any) -> Point3:
    coords = [float(c) for c in values]
    coords += [0.0] * (3 - len(coords))
    return (coords[0], coords[1], coords[2])


def _axis2_matrix(axis2: Any) -> Matrix4:
    loc = _point3(axis2.Location.Coordinates if axis2.Location else ())
    z: Point3 = (0.0, 0.0, 1.0)
    x: Point3 = (1.0, 0.0, 0.0)
    if getattr(axis2, "Axis", None) is not None and axis2.Axis.DirectionRatios:
        z = _norm(_point3(axis2.Axis.DirectionRatios))
    if getattr(axis2, "RefDirection", None) is not None and axis2.RefDirection.DirectionRatios:
        x = _norm(_point3(axis2.RefDirection.DirectionRatios))
    y = _norm(_cross(z, x))
    x = _norm(_cross(y, z))
    return [
        [x[0], y[0], z[0], loc[0]],
        [x[1], y[1], z[1], loc[1]],
        [x[2], y[2], z[2], loc[2]],
        [0.0, 0.0, 0.0, 1.0],
    ]


def world_placement_matrix(placement: Any) -> Matrix4:
    """4x4 world transform of an ``IfcLocalPlacement``, following ``PlacementRelTo``.

    ``None`` (no placement) is the identity.
    """
    if placement is None:
        return _identity()
    parent = _identity()
    rel_to = getattr(placement, "PlacementRelTo", None)
    if rel_to is not None:
        parent = world_placement_matrix(rel_to)
    rel = getattr(placement, "RelativePlacement", None)
    if rel is None:
        return parent
    return _matmul(parent, _axis2_matrix(rel))


def _bounding_boxes(representation: Any) -> list[Any]:
    """``IfcBoundingBox`` items of a product representation, through mapped items."""
    boxes: list[Any] = []
    if representation is None:
        return boxes
    for rep in getattr(representation, "Representations", None) or []:
        for item in getattr(rep, "Items", None) or []:
            if item.is_a("IfcBoundingBox"):
                boxes.append(item)
            elif item.is_a("IfcMappedItem"):
                source = getattr(item.MappingSource, "MappedRepresentation", None)
                boxes.extend(
                    sub for sub in (getattr(source, "Items", None) or []) if sub.is_a("IfcBoundingBox")
                )
    return boxes


def _box_world_aabb(box: Any, matrix: Matrix4) -> AABB:
    corner = _point3(box.Corner.Coordinates)
    dx, dy, dz = float(box.XDim), float(box.YDim), float(box.ZDim)
    world = [
        transform_point(matrix, (corner[0] + ox, corner[1] + oy, corner[2] + oz))
        for ox in (0.0, dx)
        for oy in (0.0, dy)
        for oz in (0.0, dz)
    ]
    xs = [p[0] for p in world]
    ys = [p[1] for p in world]
    zs = [p[2] for p in world]
    return (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))


def mesh_world_aabb(product: Any, settings: Any = None) -> AABB | None:
    """World AABB of the product's tessellated geometry.

    ``None`` when ifcopenshell cannot produce a shape for the product (no
    representation, or a representation it does not tessellate, such as a bare
    ``IfcBoundingBox``) or the shape has no vertices.
    """
    geom = _ifcopenshell().geom
    if settings is None:
        settings = world_geometry_settings()
    try:
        shape = geom.create_shape(settings, product)
    except RuntimeError:
        return None
    verts = getattr(getattr(shape, "geometry", None), "verts", None)
    if verts is None or len(verts) < 3:
        return None
    xs = [float(verts[i]) for i in range(0, len(verts), 3)]
    ys = [float(verts[i]) for i in range(1, len(verts), 3)]
    zs = [float(verts[i]) for i in range(2, len(verts), 3)]
    return (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))


def product_world_aabb(product: Any, settings: Any = None) -> AABB | None:
    """World AABB of an ``IfcProduct``.

    The product's own ``IfcBoundingBox`` (the first one in its representation),
    carried through its placement chain, when it has one -- a stored box is the
    author's statement of extent and costs no tessellation. Otherwise the
    tessellated geometry (``mesh_world_aabb``). ``None`` when neither exists.
    """
    boxes = _bounding_boxes(getattr(product, "Representation", None))
    if boxes:
        matrix = world_placement_matrix(getattr(product, "ObjectPlacement", None))
        return _box_world_aabb(boxes[0], matrix)
    return mesh_world_aabb(product, settings)


__all__ = [
    "AABB",
    "IncompleteModel",
    "IfcopenshellMissing",
    "Matrix4",
    "Point3",
    "UnreadableModel",
    "mesh_world_aabb",
    "open_model",
    "product_world_aabb",
    "require_whole_model",
    "transform_point",
    "world_geometry_settings",
    "world_placement_matrix",
]
