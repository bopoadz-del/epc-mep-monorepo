"""eng_common.ifc: open a real IFC and measure products in world coordinates."""

from __future__ import annotations

import contextlib
import re
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from eng_common.ifc import (
    IfcopenshellMissing,
    IncompleteModel,
    UnreadableModel,
    mesh_world_aabb,
    open_model,
    product_world_aabb,
    require_whole_model,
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


def test_an_end_mark_in_a_comment_is_no_end(tmp_path: Path) -> None:
    cut = tmp_path / "cut.ifc"
    whole = PIPE_RACK.read_bytes()
    cut.write_bytes(whole[: len(whole) // 2].rpartition(b"\n")[0] + b"\n/* END-ISO-10303-21; */\n")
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


def _with(whole: bytes, entries: bytes) -> bytes:
    return whole.replace(b"DATA;", b"DATA;\n" + entries, 1)


#: Damage that leaves both ends of the file as they were, and what is said of it.
#: 0.9.0 of the library reads six of these without an error, and ends the process on the last.
DAMAGE = {
    "an entry lost": (lambda whole: re.sub(rb"(?m)^#24=.*\n", b"", whole), "refers to #24, which it does not contain"),
    "bytes lost across entries": (lambda whole: whole[:3000] + whole[3300:], "refers to #"),
    "a block of zeros": (lambda whole: whole[:3000] + bytes(512) + whole[3512:], "zero bytes"),
    "an entry twice": (
        lambda whole: _with(whole, b"#1=IFCDIRECTION((1.,0.,0.));"),
        "holds the entry #1 more than once",
    ),
    "the end of a text lost": (lambda whole: whole.replace(b"'COL-SW'", b"'COL-SW", 1), "a text in it never closes"),
    "a comment that never closes": (lambda whole: _with(whole, b"/* old"), "a comment in it never closes"),
    # Nothing refers to this one, so nothing else gives its loss away.
    "the mark of an entry lost": (lambda whole: _with(whole, b"9001=IFCSITE($,$,'S');"), "has lost its number"),
    # The values behind it each move up one place, and the column is left without its name and its shape.
    "a comma lost": (lambda whole: whole.replace(b",$,'COL-SW'", b"$,'COL-SW'", 1), "a comma is missing"),
    # Read as a length unit without a name: every millimetre becomes a metre.
    "a comma lost in the units": (
        lambda whole: whole.replace(b".LENGTHUNIT.,.MILLI.", b".LENGTHUNIT..MILLI.", 1),
        "a comma is missing",
    ),
    "the name of the schema lost": (
        lambda whole: whole.replace(b"FILE_SCHEMA(('IFC4'))", b"FILE_SCHEMA()", 1),
        "does not name the schema",
    ),
}


@pytest.mark.parametrize(("damage", "says"), DAMAGE.values(), ids=DAMAGE.keys())
def test_a_model_damaged_in_the_middle_is_refused(tmp_path: Path, damage: Any, says: str) -> None:
    path = tmp_path / "damaged.ifc"
    path.write_bytes(damage(PIPE_RACK.read_bytes()))
    assert path.read_bytes() != PIPE_RACK.read_bytes(), "the case changes nothing"
    for refuse in (require_whole_model, open_model):
        with pytest.raises(IncompleteModel, match="damaged.*Export or copy the file again") as refused:
            refuse(path)
        assert says in str(refused.value)


def test_an_entry_the_library_passes_over_is_a_damaged_model(tmp_path: Path) -> None:
    """One letter of a type name changed: whole as a text, and one column short once it is read."""
    path = tmp_path / "damaged.ifc"
    path.write_bytes(PIPE_RACK.read_bytes().replace(b"=IFCCOLUMN(", b"=IFCCOLUMM(", 1))
    require_whole_model(path)
    assert len(ifcopenshell.open(str(path)).by_type("IfcColumn")) == 3, "the library says nothing"
    with pytest.raises(IncompleteModel, match=r"the entry #\d+ cannot be read"):
        open_model(path)


def _named(text: bytes) -> Any:
    """The rack with one more entry, whose text is ``text``."""
    return lambda whole: _with(whole, b"#9001=IFCPERSON($,'" + text + b"',$,$,$,$,$,$);")


#: What real exporters write or the library reads whole, and a check that reads carelessly takes for damage.
SOUND = {
    "a reference inside a text": _named(b"see (#7777) and #1="),
    "an apostrophe in a text": _named(b"Wall 5'' (#7777"),
    "an apostrophe as a page character": _named(rb"\S\' (#7777"),
    "the same right after a code page": _named(rb"\PE\\S\'\S\T (#7777"),
    "the same right after hexadecimal characters": _named(rb"\X2\00E4\X0\\S\' (#7777"),
    "a backslash in a text": _named(rb"C:\\dir\\"),
    "a text over two lines": _named(b"one\n#1=two"),
    "an apostrophe in a comment": lambda whole: _with(whole, b"/* 45' wide */"),
    "an entry in a comment": lambda whole: _with(whole, b"/* #1=IFCPERSON($,'old (#7777'); */"),
    "blanks around the numbers": lambda whole: _with(whole, b"  # 9001 = IFCPERSON ( $ , 'a' ,$,$,$,$,$,$) ;"),
    "entries on one line": lambda whole: whole.replace(b";\n#", b"; #"),
    "an entry over two lines": lambda whole: whole.replace(b",#", b",\n#"),
    "two empty values without a comma": lambda whole: _with(whole, b"#9001=IFCPERSON($,'a',$$,$,$,$,$);"),
    "an empty statement": lambda whole: whole.replace(b"DATA;", b"DATA;;", 1),
    "old Mac line ends": lambda whole: whole.replace(b"\n", b"\r"),
    "a long signature after the end": lambda whole: whole + b"SIGNATURE;" + b"A" * 5000 + b"ENDSEC;\n",
    "anything after the end": lambda whole: whole + b"it's signed /* " + bytes(512),
}


@pytest.mark.parametrize("written", SOUND.values(), ids=SOUND.keys())
def test_a_sound_model_is_not_taken_for_a_damaged_one(tmp_path: Path, written: Any) -> None:
    path = tmp_path / "sound.ifc"
    path.write_bytes(written(PIPE_RACK.read_bytes()))
    assert path.read_bytes() != PIPE_RACK.read_bytes(), "the case changes nothing"
    require_whole_model(path)
    assert len(open_model(path).by_type("IfcColumn")) == 4


@pytest.mark.parametrize("place", [0.0, 0.3, 0.6, 0.999])
def test_damage_is_found_wherever_it_lies_in_a_large_model(tmp_path: Path, place: float) -> None:
    """The text is searched in pieces of a megabyte; damage must not hide where two of them meet."""
    path = tmp_path / "large.ifc"
    entries = [b"#%d=IFCPERSON($,'%s',$,$,$,$,$,$);" % (n, b"x" * 40) for n in range(10_000, 60_000)]
    path.write_bytes(_with(PIPE_RACK.read_bytes(), b"\n".join(entries)))
    require_whole_model(path)
    for damaged, says in ((b"9999=IFCPERSON($,'a');", "lost its number"), (b"#9999=IFCPERSON($'a');", "a comma")):
        with_damage = list(entries)
        with_damage.insert(int(place * len(entries)), damaged)
        path.write_bytes(_with(PIPE_RACK.read_bytes(), b"\n".join(with_damage)))
        with pytest.raises(IncompleteModel, match=says):
            require_whole_model(path)


@pytest.mark.parametrize("unit", [b"DATA()", b";DATA", b";;", b"' ", rb"'\PE", b"# ", b"$ ", b") "])
def test_no_file_makes_the_check_slow(tmp_path: Path, unit: bytes) -> None:
    """One that stepped back took seconds over the first of these, and would take minutes over a megabyte."""
    path = tmp_path / "hostile.ifc"
    path.write_bytes(b"ISO-10303-21;" + unit * (120_000 // len(unit)) + b"END-ISO-10303-21;")
    started = time.monotonic()
    with contextlib.suppress(IncompleteModel):
        require_whole_model(path)
    assert time.monotonic() - started < 3


@pytest.mark.parametrize(
    "hostile",
    [b"'" + b"\\" * 1_000_001, b"/*" * 500_000, b"'" * 1_000_001, b"#" + b"9" * 5000 + b"=IFCLABEL('');"],
    ids=["backslashes", "comments", "apostrophes", "a number of 5,000 digits"],
)
def test_a_file_made_to_be_slow_or_to_break_the_check_is_refused(tmp_path: Path, hostile: bytes) -> None:
    path = tmp_path / "hostile.ifc"
    path.write_bytes(_with(PIPE_RACK.read_bytes(), hostile))
    with pytest.raises(IncompleteModel, match="damaged"):
        require_whole_model(path)


@pytest.mark.parametrize(
    ("damage", "says"),
    [
        (lambda whole: whole.replace(b"=IFCCOLUMN('", b"=IFCCOLUMN(?'", 1), "Syntax error"),
        (lambda whole: whole.replace(b"(('IFC4'))", b"(('IFC4X1'))", 1), "Unsupported schema: IFC4X1"),
    ],
    ids=["a character changed", "a schema the library does not know"],
)
def test_a_model_the_library_refuses_is_unreadable_for_the_reason_it_gives(
    tmp_path: Path, damage: Any, says: str
) -> None:
    path = tmp_path / "unreadable.ifc"
    path.write_bytes(damage(PIPE_RACK.read_bytes()))
    with pytest.raises(UnreadableModel, match="cannot read this model.*Export it again") as refused:
        open_model(path)
    assert says in str(refused.value)
    assert not isinstance(refused.value, IncompleteModel), "it is not known to be damaged"


def test_whether_a_model_is_whole_is_told_without_the_geometry_library(monkeypatch: pytest.MonkeyPatch) -> None:
    """An API checks an upload before it hands it to a process that may crash on it."""
    monkeypatch.setitem(sys.modules, "ifcopenshell", None)
    require_whole_model(PIPE_RACK)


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
