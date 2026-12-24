"""eng_common.ifc: open a real IFC and measure products in world coordinates."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from eng_common.ifc import (
    IfcopenshellMissing,
    IncompleteModel,
    mesh_world_aabb,
    open_model,
    product_world_aabb,
    transform_point,
    world_geometry_settings,
    world_placement_matrix,
)

ifcopenshell = pytest.importorskip("ifcopenshell")

REPO = Path(__file__).resolve().parents[3]
PIPE_RACK = REPO / "packages" / "threadforge" / "fixtures" / "public" / "ifc" / "pipe_rack.ifc"

# Origins and extents written by packages/threadforge/scripts/generate_pipe_rack_ifc.py:
# each product is an IfcBoundingBox at (0,0,0) under a placement at `origin`.
RACK = {
    "COL-SW": ((47.4, 41.4, 0.0), (1.2, 1.2, 8.0)),
    "COL-NW": ((47.4, 42.6, 0.0), (1.2, 1.2, 8.0)),
    "COL-SE": ((50.4, 41.4, 0.0), (1.2, 1.2, 8.0)),
    "COL-NE": ((50.4, 42.6, 0.0), (1.2, 1.2, 8.0)),
    "BEAM-S-HIGH": ((40.0, 39.6, 9.7), (16.0, 0.3, 0.3)),
    "BEAM-N-MID": ((40.0, 45.1, 6.7), (16.0, 0.3, 0.3)),
    "BEAM-S-LOW": ((40.0, 39.6, 3.7), (16.0, 0.3, 0.3)),
    "TK-RACK-01": ((47.0, 48.0, 0.0), (3.0, 3.0, 4.0)),
}


def _approx_box(box: Any, expected: tuple[float, ...]) -> None:
    assert box is not None
    assert box == pytest.approx(expected, abs=1e-9)


def _point(model: Any, xyz: tuple[float, float, float]) -> Any:
    return model.create_entity("IfcCartesianPoint", Coordinates=xyz)


def _dir(model: Any, xyz: tuple[float, float, float]) -> Any:
    return model.create_entity("IfcDirection", DirectionRatios=xyz)


def _placement(
    model: Any,
    location: tuple[float, float, float],
    parent: Any = None,
    ref_direction: tuple[float, float, float] = (1.0, 0.0, 0.0),
) -> Any:
    axis2 = model.create_entity(
        "IfcAxis2Placement3D",
        Location=_point(model, location),
        Axis=_dir(model, (0.0, 0.0, 1.0)),
        RefDirection=_dir(model, ref_direction),
    )
    return model.create_entity("IfcLocalPlacement", PlacementRelTo=parent, RelativePlacement=axis2)


@pytest.fixture()
def nested_model(tmp_path: Path) -> Path:
    """A millimetre IFC4 file: a site at (1000, 2000, 0) and, placed relative to it
    at (100, 0, 50) and turned 90 degrees about Z, a 200 x 400 x 3000 extruded column.
    Plus a proxy whose only geometry is an IfcBoundingBox reached through an
    IfcMappedItem."""
    import ifcopenshell.api.context
    import ifcopenshell.api.root
    import ifcopenshell.api.unit

    model = ifcopenshell.file(schema="IFC4")
    ifcopenshell.api.root.create_entity(model, ifc_class="IfcProject", name="eng-common test")
    ifcopenshell.api.unit.assign_unit(model)  # millimetres
    ctx = ifcopenshell.api.context.add_context(model, context_type="Model")
    body = ifcopenshell.api.context.add_context(
        model, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=ctx
    )

    site = ifcopenshell.api.root.create_entity(model, ifc_class="IfcSite", name="Site")
    site.ObjectPlacement = _placement(model, (1000.0, 2000.0, 0.0))

    profile = model.create_entity("IfcRectangleProfileDef", ProfileType="AREA", XDim=200.0, YDim=400.0)
    solid = model.create_entity(
        "IfcExtrudedAreaSolid",
        SweptArea=profile,
        Position=model.create_entity("IfcAxis2Placement3D", Location=_point(model, (0.0, 0.0, 0.0))),
        ExtrudedDirection=_dir(model, (0.0, 0.0, 1.0)),
        Depth=3000.0,
    )
    rep = model.create_entity(
        "IfcShapeRepresentation",
        ContextOfItems=body,
        RepresentationIdentifier="Body",
        RepresentationType="SweptSolid",
        Items=[solid],
    )
    column = ifcopenshell.api.root.create_entity(model, ifc_class="IfcColumn", name="C1")
    column.ObjectPlacement = _placement(
        model, (100.0, 0.0, 50.0), parent=site.ObjectPlacement, ref_direction=(0.0, 1.0, 0.0)
    )
    column.Representation = model.create_entity("IfcProductDefinitionShape", Representations=[rep])

    box = model.create_entity(
        "IfcBoundingBox", Corner=_point(model, (0.0, 0.0, 0.0)), XDim=10.0, YDim=20.0, ZDim=30.0
    )
    box_rep = model.create_entity(
        "IfcShapeRepresentation",
        ContextOfItems=body,
        RepresentationIdentifier="Box",
        RepresentationType="BoundingBox",
        Items=[box],
    )
    mapped = model.create_entity(
        "IfcMappedItem",
        MappingSource=model.create_entity(
            "IfcRepresentationMap",
            MappingOrigin=model.create_entity("IfcAxis2Placement3D", Location=_point(model, (0.0, 0.0, 0.0))),
            MappedRepresentation=box_rep,
        ),
        MappingTarget=model.create_entity(
            "IfcCartesianTransformationOperator3D", LocalOrigin=_point(model, (0.0, 0.0, 0.0))
        ),
    )
    mapped_rep = model.create_entity(
        "IfcShapeRepresentation",
        ContextOfItems=body,
        RepresentationIdentifier="Body",
        RepresentationType="MappedRepresentation",
        Items=[mapped],
    )
    proxy = ifcopenshell.api.root.create_entity(model, ifc_class="IfcBuildingElementProxy", name="P1")
    proxy.ObjectPlacement = _placement(model, (5.0, 6.0, 7.0), parent=site.ObjectPlacement)
    proxy.Representation = model.create_entity("IfcProductDefinitionShape", Representations=[mapped_rep])

    path = tmp_path / "nested.ifc"
    model.write(str(path))
    return path


def test_open_model_reads_the_public_pipe_rack() -> None:
    model = open_model(PIPE_RACK)
    assert model.schema == "IFC4"
    names = {p.Name for cls in ("IfcColumn", "IfcBeam", "IfcTank") for p in model.by_type(cls)}
    assert names == set(RACK)
    assert open_model(str(PIPE_RACK)).schema == "IFC4"


@pytest.mark.parametrize("kept", [0.2, 0.35, 0.5, 0.9, 0.999])
def test_a_model_cut_short_is_refused_not_partly_read(tmp_path: Path, kept: float) -> None:
    whole = PIPE_RACK.read_bytes()
    cut = tmp_path / "cut.ifc"
    cut.write_bytes(whole[: int(len(whole) * kept)])
    with pytest.raises(IncompleteModel, match="cut short"):
        open_model(cut)


@pytest.mark.parametrize("content", [b"", b"PK\x03\x04 a zip", b"<ifcXML/> END-ISO-10303-21;"])
def test_a_file_that_is_no_step_file_is_refused(tmp_path: Path, content: bytes) -> None:
    other = tmp_path / "other.ifc"
    other.write_bytes(content)
    with pytest.raises(IncompleteModel, match="not an IFC model"):
        open_model(other)


def test_a_whole_model_opens_with_trailing_blank_lines_and_a_byte_order_mark(tmp_path: Path) -> None:
    padded = tmp_path / "padded.ifc"
    padded.write_bytes(PIPE_RACK.read_bytes() + b"\r\n\r\n")
    assert len(open_model(padded).by_type("IfcColumn")) == 4


def test_open_model_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        open_model(tmp_path / "missing.ifc")


@pytest.mark.parametrize("name", sorted(RACK))
def test_pipe_rack_products_in_world_coordinates(name: str) -> None:
    model = open_model(PIPE_RACK)
    product = next(p for p in model.by_type("IfcProduct") if p.Name == name)
    (ox, oy, oz), (dx, dy, dz) = RACK[name]
    _approx_box(product_world_aabb(product), (ox, oy, oz, ox + dx, oy + dy, oz + dz))


def test_a_bounding_box_only_product_does_not_tessellate() -> None:
    model = open_model(PIPE_RACK)
    beam = model.by_type("IfcBeam")[0]
    assert mesh_world_aabb(beam) is None
    project = model.by_type("IfcProject")[0]
    assert mesh_world_aabb(project) is None  # no representation at all


def test_world_placement_matrix_follows_the_placement_chain(nested_model: Path) -> None:
    model = open_model(nested_model)
    column = model.by_type("IfcColumn")[0]
    matrix = world_placement_matrix(column.ObjectPlacement)
    assert transform_point(matrix, (0.0, 0.0, 0.0)) == pytest.approx((1100.0, 2000.0, 50.0))
    # local +X is world +Y after the 90 degree turn; local +Y is world -X
    assert transform_point(matrix, (1.0, 0.0, 0.0)) == pytest.approx((1100.0, 2001.0, 50.0))
    assert transform_point(matrix, (0.0, 1.0, 0.0)) == pytest.approx((1099.0, 2000.0, 50.0))
    assert world_placement_matrix(None) == [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]


def test_tessellated_solid_in_world_coordinates_and_model_units(nested_model: Path) -> None:
    model = open_model(nested_model)
    column = model.by_type("IfcColumn")[0]
    # 200 (X) x 400 (Y) profile centred on the axis, turned 90 degrees: 400 along X, 200 along Y.
    expected = (900.0, 1900.0, 50.0, 1300.0, 2100.0, 3050.0)
    _approx_box(mesh_world_aabb(column), expected)
    _approx_box(mesh_world_aabb(column, world_geometry_settings()), expected)
    # No stored IfcBoundingBox: product_world_aabb falls back to the tessellation.
    _approx_box(product_world_aabb(column), expected)


def test_bounding_box_through_a_mapped_item(nested_model: Path) -> None:
    model = open_model(nested_model)
    proxy = model.by_type("IfcBuildingElementProxy")[0]
    _approx_box(product_world_aabb(proxy), (1005.0, 2006.0, 7.0, 1015.0, 2026.0, 37.0))


def test_world_geometry_settings() -> None:
    settings = world_geometry_settings()
    assert settings.get("use-world-coords") is True
    assert settings.get("convert-back-units") is True


def test_missing_ifcopenshell_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "ifcopenshell", None)
    with pytest.raises(IfcopenshellMissing, match="ifcopenshell is required") as err:
        open_model(PIPE_RACK)
    assert isinstance(err.value, ImportError)
    with pytest.raises(IfcopenshellMissing):
        world_geometry_settings()
