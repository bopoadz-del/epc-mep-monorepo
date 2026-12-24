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


class IncompleteModel(ValueError):
    """The file is not a whole IFC (STEP) file: not one at all, or cut short."""


#: How much of each end of the file is read to find the marks below. The start
#: mark is the first token of a STEP file and the end mark its last; the margin
#: allows for a leading comment or byte-order mark and trailing blank lines.
_END_WINDOW = 4096
_STEP_START = re.compile(rb"(?<!END-)ISO-10303-21")
_STEP_END = b"END-ISO-10303-21"


def require_whole_model(path: str | os.PathLike[str]) -> None:
    """Raise :class:`IncompleteModel` unless the file starts and ends as a STEP file.

    ISO 10303-21 opens every exchange file with ``ISO-10303-21;`` and closes it
    with ``END-ISO-10303-21;``. A copy or an upload that stopped early lacks the
    second. ifcopenshell gives no usable error for such a file: some releases end
    the process with a segmentation fault, the others return the elements that
    are left and say nothing about the rest. So it is refused before it is opened.
    """
    with open(path, "rb") as fh:
        if _STEP_START.search(fh.read(_END_WINDOW)) is None:
            raise IncompleteModel("not an IFC model: the file does not begin with ISO-10303-21")
        fh.seek(max(0, os.path.getsize(path) - _END_WINDOW))
        if _STEP_END not in fh.read():
            raise IncompleteModel(
                "the IFC model is cut short: its closing END-ISO-10303-21 is missing, "
                "so elements are missing too. Export or copy the file again."
            )


def open_model(path: str | os.PathLike[str]) -> Any:
    """Open a whole IFC file as an ``ifcopenshell.file``.

    A missing path raises ``FileNotFoundError``; a file that is not a whole IFC
    model raises :class:`IncompleteModel` (see :func:`require_whole_model`).
    """
    require_whole_model(path)
    return _ifcopenshell().open(os.fspath(path))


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
    "mesh_world_aabb",
    "open_model",
    "product_world_aabb",
    "require_whole_model",
    "transform_point",
    "world_geometry_settings",
    "world_placement_matrix",
]
