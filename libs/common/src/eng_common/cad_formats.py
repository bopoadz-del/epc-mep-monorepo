"""Proprietary CAD formats that the packages refuse to read.

Both services read open IFC only. A native authoring or federation file is
recognised by its suffix and refused with one instruction: export IFC from the
authoring tool. What a caller does with the refusal is its own contract (an
HTTP 422, an empty obstacle set with a logged WALL line); the list of formats
and the wording of the instruction live here so the two cannot drift.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePath
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class ProprietaryCadFormat:
    """A native CAD file format, by suffix and the application that writes it."""

    suffix: str
    application: str

    @property
    def label(self) -> str:
        """Upper-case suffix without the dot, e.g. ``"RVT"``."""
        return self.suffix.lstrip(".").upper()


PROPRIETARY_CAD_FORMATS: Mapping[str, ProprietaryCadFormat] = MappingProxyType(
    {
        fmt.suffix: fmt
        for fmt in (
            ProprietaryCadFormat(".rvt", "Autodesk Revit"),
            ProprietaryCadFormat(".nwd", "Autodesk Navisworks"),
            ProprietaryCadFormat(".nwc", "Autodesk Navisworks"),
            ProprietaryCadFormat(".dwg", "AutoCAD"),
            ProprietaryCadFormat(".dgn", "Bentley MicroStation"),
        )
    }
)

#: The user-facing instruction that accompanies every refusal.
IFC_EXPORT_INSTRUCTION: str = (
    "this service reads IFC. Export from the authoring tool first "
    "(Navisworks: File > Export > IFC; Revit: File > Export > IFC)."
)


def proprietary_cad_format(filename: str | os.PathLike[str]) -> ProprietaryCadFormat | None:
    """The refused format ``filename`` is in, judged by suffix (case-insensitive), or ``None``."""
    suffix = PurePath(os.fspath(filename)).suffix.lower()
    return PROPRIETARY_CAD_FORMATS.get(suffix)


def refused_format_labels() -> str:
    """All refused formats as ``"DGN/DWG/NWC/NWD/RVT"``, for log lines and docs."""
    return "/".join(sorted(fmt.label for fmt in PROPRIETARY_CAD_FORMATS.values()))


__all__ = [
    "IFC_EXPORT_INSTRUCTION",
    "PROPRIETARY_CAD_FORMATS",
    "ProprietaryCadFormat",
    "proprietary_cad_format",
    "refused_format_labels",
]
