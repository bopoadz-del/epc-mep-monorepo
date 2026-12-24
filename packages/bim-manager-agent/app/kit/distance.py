"""The shortest distance between two element surfaces.

The vendored kit answers this with nearest-*vertex* queries. A straight pipe or
tray is meshed with vertices only at its ends, so the kit measures from one end
to the other element's ends: a drain running 650 mm beside a 3 m tray reads as
1.5 m away, and the clearance violation it is disappears. Vertices are where a
mesh is described, not where it is closest.

The shortest segment between two disjoint triangle meshes always has one of two
forms: a vertex of one mesh to a point on a face of the other, or a point on an
edge of one to a point on an edge of the other. Both are measured here, so the
result is exact for the meshes given, watertight or not.

``app/blocks/__init__.py`` installs it as the kit's distance function. The kit
is pinned and is not edited; when upstream measures surfaces itself this module
goes.
"""
from __future__ import annotations

from typing import Any

import numpy as np
from trimesh.proximity import closest_point

#: Edge pairs measured in one numpy call; bounds the memory of two large meshes.
_PAIRS_PER_BLOCK = 500_000


def surface_distance(mesh_a: Any, mesh_b: Any) -> float:
    """Shortest distance between the surfaces of two disjoint meshes, in their unit."""
    nearest = min(
        float(np.min(closest_point(mesh_a, mesh_b.vertices)[1])),
        float(np.min(closest_point(mesh_b, mesh_a.vertices)[1])),
    )
    edges_a = _edges_within(mesh_a, mesh_b.bounds, nearest)
    edges_b = _edges_within(mesh_b, mesh_a.bounds, nearest)
    if len(edges_a) == 0 or len(edges_b) == 0:
        return nearest
    step = max(1, _PAIRS_PER_BLOCK // len(edges_b))
    for start in range(0, len(edges_a), step):
        nearest = min(nearest, _min_edge_distance(edges_a[start : start + step], edges_b))
    return nearest


def _edges_within(mesh: Any, bounds: Any, reach: float) -> Any:
    """The mesh's edges, as (n, 2, 3) end points, that come within ``reach`` of a box.

    An edge further away than the distance already found cannot shorten it.
    """
    ends = mesh.vertices[mesh.edges_unique]
    low, high = ends.min(axis=1), ends.max(axis=1)
    near = np.all((low <= bounds[1] + reach) & (high >= bounds[0] - reach), axis=1)
    return ends[near]


def _min_edge_distance(edges_a: Any, edges_b: Any) -> float:
    """Shortest distance between any segment of ``edges_a`` and any of ``edges_b``.

    Closest points of two segments p + s*u and q + t*v with s, t in [0, 1]: solve
    for s, clamp it, take the best t for that s, clamp it, then the best s for
    that t. Parallel segments leave s free, and 0 is as good a start as any.
    """
    p, u = edges_a[:, None, 0], edges_a[:, None, 1] - edges_a[:, None, 0]
    q, v = edges_b[None, :, 0], edges_b[None, :, 1] - edges_b[None, :, 0]
    w = p - q
    uu, vv = np.sum(u * u, axis=-1), np.sum(v * v, axis=-1)
    uv, uw, vw = np.sum(u * v, axis=-1), np.sum(u * w, axis=-1), np.sum(v * w, axis=-1)
    denominator = uu * vv - uv * uv
    parallel = denominator <= 1e-12 * uu * vv
    s = np.where(parallel, 0.0, (uv * vw - vv * uw) / np.where(parallel, 1.0, denominator))
    s = np.clip(s, 0.0, 1.0)
    t = np.clip(_ratio(uv * s + vw, vv), 0.0, 1.0)
    s = np.clip(_ratio(uv * t - uw, uu), 0.0, 1.0)
    gap = w + s[..., None] * u - t[..., None] * v
    return float(np.sqrt(np.min(np.sum(gap * gap, axis=-1))))


def _ratio(numerator: Any, squared_length: Any) -> Any:
    """``numerator / squared_length``, and 0 for an edge of no length."""
    return np.where(squared_length > 0, numerator / np.where(squared_length > 0, squared_length, 1.0), 0.0)
