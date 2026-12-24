"""D9: true isometric SVG — dimension sum equals route length."""

from __future__ import annotations

import math
import re

import pytest

from threadforge.generators import generate_isometric
from threadforge.ingest_dexpi import load_fixture
from threadforge.routing import route_pipeline


def test_iso_dim_sum_equals_route_length(tmp_path):
    g = load_fixture()
    pipe = g.pipelines["LINE-120-P-1001"]
    route = route_pipeline(g, pipe)
    generate_isometric(g, pipe.id, output_dir=tmp_path)
    sheets = [p.read_text(encoding="utf-8") for p in (tmp_path / "iso").glob("*-S*.iso.svg")]
    svg = sheets[0]
    assert "HEURISTIC — NOT FOR CONSTRUCTION" in svg
    assert "north" in svg.lower() or ">N<" in svg or ">N</text>" in svg
    drawn = sum(int(re.search(r"dim_sum_mm=(\d+)", s).group(1)) for s in sheets)
    # The route turns at a point; the pipe turns on a long-radius elbow, 1.5 D.
    bends = len(route["points"]) - 2
    saved_by_elbow = (2 - math.pi / 2) * 1.5 * 6 * 25.4
    assert drawn == pytest.approx(route["length_m"] * 1000 - bends * saved_by_elbow, abs=2 * len(sheets))


def test_iso_package_writes_true_iso(tmp_path):
    g = load_fixture()
    art = generate_isometric(g, "LINE-120-P-1001", output_dir=tmp_path)
    svg = (tmp_path / "iso" / "120-P-1001.iso.svg").read_text(encoding="utf-8")
    assert "HEURISTIC" in svg
    assert art.status == "ready"
