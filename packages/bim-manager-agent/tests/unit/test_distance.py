"""How far apart two elements are, measured surface to surface."""
from __future__ import annotations

import math

import numpy as np
import pytest
import trimesh

from app.blocks import geometry_engine
from app.kit.distance import surface_distance


def _box(size, at, turn_z=0.0, tilt_x=0.0):
    mesh = trimesh.creation.box(extents=size)
    mesh.apply_transform(trimesh.transformations.rotation_matrix(tilt_x, [1, 0, 0]))
    mesh.apply_transform(trimesh.transformations.rotation_matrix(turn_z, [0, 0, 1]))
    mesh.apply_translation(at)
    return mesh


@pytest.mark.parametrize("gap", [0.05, 0.65])
@pytest.mark.parametrize("slide", [0.0, 2.3])
def test_long_runs_side_by_side_are_as_far_apart_as_their_faces(gap, slide):
    tray = _box((10.0, 0.3, 0.1), (0, 0, 0))
    pipe = _box((3.0, 0.1, 0.1), (slide, 0.2 + gap, 0))
    assert surface_distance(tray, pipe) == pytest.approx(gap, abs=1e-9)
    assert surface_distance(pipe, tray) == pytest.approx(gap, abs=1e-9)


@pytest.mark.parametrize("angle", [math.pi / 2, 0.4])
def test_crossing_runs_are_measured_where_they_cross(angle):
    """Two bars on edge, one over the other: the shortest line runs between two edges, touching no vertex."""
    half_diagonal = 0.1 * math.sqrt(2)
    lower = _box((8.0, 0.2, 0.2), (0, 0, 0), tilt_x=math.pi / 4)
    upper = _box((8.0, 0.2, 0.2), (0, 0, 2 * half_diagonal + 0.12), tilt_x=math.pi / 4, turn_z=angle)
    assert surface_distance(lower, upper) == pytest.approx(0.12, abs=1e-9)


def test_an_open_mesh_is_measured_too():
    plate = trimesh.Trimesh(vertices=[[0, 0, 0], [9, 0, 0], [0, 9, 0]], faces=[[0, 1, 2]], process=False)
    assert not plate.is_watertight
    assert surface_distance(plate, _box((0.2, 0.2, 0.2), (2, 2, 0.5))) == pytest.approx(0.4, abs=1e-9)


@pytest.mark.parametrize("seed", range(4))
def test_no_sampled_pair_of_surface_points_is_closer(seed):
    rng = np.random.default_rng(seed)
    a = trimesh.convex.convex_hull(rng.normal(size=(12, 3)))
    b = trimesh.convex.convex_hull(rng.normal(size=(12, 3)))
    b.apply_translation(rng.normal(size=3) + np.array([5.0, 3.0, 0.0]))
    found = surface_distance(a, b)
    points = a.sample(4000, seed=seed)
    sampled = float(trimesh.proximity.closest_point(b, points)[1].min())
    assert found <= sampled + 1e-9
    assert found == pytest.approx(sampled, abs=0.1)


def test_the_kit_judges_clearance_with_it():
    """A 3 m run 650 mm from a tray breaks a 700 mm rule and keeps a 600 mm one."""
    tray = _box((3.0, 0.3, 0.1), (0, 0, 0))
    drain = _box((3.0, 0.1, 0.1), (1.5, 0.85, 0))
    broken = geometry_engine.judge_pair("a", "b", tray, drain, required_clearance_m=0.7, rule_id="R")
    kept = geometry_engine.judge_pair("a", "b", tray, drain, required_clearance_m=0.6, rule_id="R")
    assert (broken.kind, kept.kind) == (geometry_engine.KIND_CLEARANCE, geometry_engine.KIND_CLEAR)
    assert broken.distance_m == pytest.approx(0.65, abs=1e-9)
