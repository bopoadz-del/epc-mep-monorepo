"""The documents a project hands over, by format: what ``export_documents`` and a job can write."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from threadforge.exporters.dxf import export_ga_dxf, export_iso_dxf
from threadforge.exporters.ifc import export_ifc4
from threadforge.exporters.pdf import export_ga_pdf, export_iso_pdf
from threadforge.exporters.schedule_io import export_mspdi, export_xer
from threadforge.exporters.xlsx import export_lists_xlsx
from threadforge.graph import TopologyGraph
from threadforge.models import ArtefactDescriptor, ArtefactKind
from threadforge.mto import export_mto
from threadforge.schedule_4d import Schedule4D
from threadforge.weld_ndt import export_weld_ndt


def _drawings(
    graph: TopologyGraph,
    folder: Path,
    plan: Callable[[TopologyGraph, Path | None], ArtefactDescriptor],
    iso: Callable[[TopologyGraph, str, Path | None], ArtefactDescriptor],
    suffix: str,
) -> list[ArtefactDescriptor]:
    """The plot plan, and one isometric per line."""
    return [
        plan(graph, folder / f"plot_plan{suffix}"),
        *(
            iso(graph, line_id, folder / f"{pipe.line_number.replace('/', '_')}.iso{suffix}")
            for line_id, pipe in graph.pipelines.items()
        ),
    ]


def _schedule(graph: TopologyGraph, schedule: Schedule4D | None, folder: Path) -> list[ArtefactDescriptor]:
    if schedule is None or not schedule.activities:
        raise RuntimeError("No schedule — call attach_schedule first")
    look_ahead = schedule.look_ahead(weeks=schedule.weeks_to_finish(), from_date=schedule.first_day())
    return [
        ArtefactDescriptor(id=f"SCH-{path.suffix[1:]}", kind=ArtefactKind.SCHEDULE, status="ready", path=str(path))
        for path in (export_xer(look_ahead, folder / "schedule.xer"), export_mspdi(look_ahead, folder / "schedule.xml"))
    ]


def _take_off(graph: TopologyGraph, output_dir: Path) -> list[ArtefactDescriptor]:
    path = export_mto(graph, output_dir)["path"]
    return [ArtefactDescriptor(id="MTO", kind=ArtefactKind.MTO, status="ready", path=path)]


#: Format → what it writes below ``output_dir``. Each has a folder of its own.
_WRITERS: dict[str, Callable[[TopologyGraph, Schedule4D | None, Path], list[ArtefactDescriptor]]] = {
    "ifc": lambda g, _, out: [export_ifc4(g, out / "ifc" / "model.ifc")],
    "dxf": lambda g, _, out: _drawings(g, out / "dxf", export_ga_dxf, export_iso_dxf, ".dxf"),
    "pdf": lambda g, _, out: _drawings(g, out / "pdf", export_ga_pdf, export_iso_pdf, ".pdf"),
    "xlsx": lambda g, _, out: [export_lists_xlsx(g, out / "xlsx" / "lists.xlsx")],
    "mto": lambda g, _, out: _take_off(g, out),
    "weld": lambda g, _, out: [export_weld_ndt(g, out)],
    "schedule": lambda g, schedule, out: _schedule(g, schedule, out / "schedule"),
}
FORMATS = tuple(_WRITERS)


def write_documents(
    graph: TopologyGraph, schedule: Schedule4D | None, formats: list[str], output_dir: Path
) -> list[ArtefactDescriptor]:
    unknown = sorted(set(formats) - set(FORMATS))
    if unknown or not formats:
        raise ValueError(f"formats must be some of {', '.join(FORMATS)}; got {', '.join(unknown) or 'none'}")
    return [art for name in FORMATS if name in formats for art in _WRITERS[name](graph, schedule, output_dir)]
