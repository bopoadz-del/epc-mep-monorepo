"""eng_common.cad_formats: refused proprietary formats and the export instruction."""

from __future__ import annotations

from pathlib import Path

import pytest

from eng_common.cad_formats import (
    IFC_EXPORT_INSTRUCTION,
    PROPRIETARY_CAD_FORMATS,
    ProprietaryCadFormat,
    proprietary_cad_format,
    refused_format_labels,
)

EXPECTED = {
    ".rvt": "Autodesk Revit",
    ".nwd": "Autodesk Navisworks",
    ".nwc": "Autodesk Navisworks",
    ".dwg": "AutoCAD",
    ".dgn": "Bentley MicroStation",
}


def test_the_refused_set_is_the_union_of_both_packages() -> None:
    assert set(PROPRIETARY_CAD_FORMATS) == set(EXPECTED)


@pytest.mark.parametrize("suffix", sorted(EXPECTED))
@pytest.mark.parametrize("spelling", ["lower", "upper"])
def test_each_format_is_refused_by_suffix(suffix: str, spelling: str) -> None:
    name = f"Plant Model.v2{suffix.upper() if spelling == 'upper' else suffix}"
    fmt = proprietary_cad_format(name)
    assert fmt is not None
    assert fmt.suffix == suffix
    assert fmt.application == EXPECTED[suffix]
    assert fmt.label == suffix[1:].upper()


@pytest.mark.parametrize("suffix", sorted(EXPECTED))
def test_paths_are_judged_by_their_final_suffix(suffix: str, tmp_path: Path) -> None:
    assert proprietary_cad_format(tmp_path / "dir.ifc" / f"model{suffix}") == PROPRIETARY_CAD_FORMATS[suffix]


@pytest.mark.parametrize(
    "name", ["model.ifc", "MODEL.IFC", "model.ifczip", "model.rvt.ifc", "rvt", "model", ".rvtx", ""]
)
def test_open_formats_and_lookalikes_are_not_refused(name: str) -> None:
    assert proprietary_cad_format(name) is None


def test_the_instruction_tells_the_user_to_export_ifc() -> None:
    assert IFC_EXPORT_INSTRUCTION == (
        "this service reads IFC. Export from the authoring tool first "
        "(Navisworks: File > Export > IFC; Revit: File > Export > IFC)."
    )


def test_labels_list_every_refused_format_once_sorted() -> None:
    assert refused_format_labels() == "DGN/DWG/NWC/NWD/RVT"


def test_the_table_is_read_only() -> None:
    with pytest.raises(TypeError):
        PROPRIETARY_CAD_FORMATS[".step"] = ProprietaryCadFormat(".step", "any")  # type: ignore[index]
