"""Everything the product writes for one model, as comparable text."""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any

import ezdxf
import ifcopenshell
import openpyxl
from pypdf import PdfReader

from threadforge import agent_tools
from threadforge.clash import clash_check
from threadforge.exporters.dxf import export_ga_dxf, export_iso_dxf
from threadforge.exporters.ifc import export_ifc4
from threadforge.exporters.pdf import export_ga_pdf, export_iso_pdf
from threadforge.exporters.schedule_io import export_mspdi, export_xer
from threadforge.exporters.xlsx import export_lists_xlsx
from threadforge.flexibility import screen_graph
from threadforge.generators import build_systems_from_graph, build_work_packages, export_all_piping_artefacts
from threadforge.graph import TopologyGraph
from threadforge.hydrotest import build_hydrotest_packs
from threadforge.ingest_dexpi import default_fixture_path
from threadforge.iwp_release import apply_iwp_release
from threadforge.maturity import assess_maturity
from threadforge.models import JobStage
from threadforge.mto import build_mto, export_mto
from threadforge.pcf_reader import parse_pcf
from threadforge.pcf_strict import parse_pcf_strict
from threadforge.routing import ensure_routes
from threadforge.weld_ndt import export_weld_ndt

PACKAGE = Path(__file__).resolve().parents[1]
RANDOM_ID = re.compile(r"\b([A-Z][A-Z0-9_]*)-[0-9a-f]{8}\b")
CLOCK = re.compile(r"\b20\d\d-\d\d-\d\d[T ]\d\d:\d\d:\d\d\.\d+(?:Z|\+00:00)")
LONG_FLOAT = re.compile(r"-?\d+\.\d{7,}(?:e-?\d+)?")


def _plain(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 6) + 0.0
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_plain(v) for v in value)
    return value


def _dump(value: Any) -> str:
    return json.dumps(_plain(value), indent=1, sort_keys=True, default=str)


def _dxf(path: Path) -> str:
    rows = []
    for e in ezdxf.readfile(path).modelspace():
        kind, layer = e.dxftype(), e.dxf.layer
        if kind == "LINE":
            rows.append([kind, layer, *e.dxf.start, *e.dxf.end])
        elif kind == "LWPOLYLINE":
            rows.append([kind, layer, e.closed, *(xy for pt in e.get_points("xy") for xy in pt)])
        elif kind == "CIRCLE":
            rows.append([kind, layer, *e.dxf.center, e.dxf.radius])
        else:
            rows.append([kind, layer, e.dxf.text, *e.dxf.insert, e.dxf.height])
    layers = sorted(layer.dxf.name for layer in ezdxf.readfile(path).layers)
    return "\n".join([json.dumps(layers), *(json.dumps(_plain(r)) for r in rows)])


def _pdf(path: Path) -> str:
    """The drawing commands of every page: text, fonts, lines and where they go."""
    pages = PdfReader(str(path)).pages
    return "\n--- page ---\n".join(p.get_contents().get_data().decode("latin-1") for p in pages)


def _xlsx(path: Path) -> str:
    rows = []
    for sheet in openpyxl.load_workbook(path):
        rows.append(f"[{sheet.title}]")
        rows += [json.dumps(_plain([cell.value for cell in row]), default=str) for row in sheet.iter_rows()]
    return "\n".join(rows)


def _ifc(path: Path) -> str:
    rows = [re.sub(r"'[0-9A-Za-z_$]{22}'", "'<guid>'", str(e)) for e in ifcopenshell.open(str(path))]
    # Sets of references come out in any order; the points of a line do not.
    return "\n".join(
        re.sub(r"\((#[\d,#]+)\)", lambda m: "(" + ",".join(sorted(m[1].split(","))) + ")", r) if "Polyline" not in r else r
        for r in rows
    )


def _stable(text: str, folder: Path) -> str:
    text = CLOCK.sub("<time>", RANDOM_ID.sub(r"\1-<id>", text.replace(str(folder), "<out>").replace(str(PACKAGE), "<package>")))
    return LONG_FLOAT.sub(lambda m: f"{round(float(m[0]), 6) + 0.0:.6f}", text)


def graph_contents(graph: TopologyGraph) -> dict[str, Any]:
    def plain(v: Any) -> Any:
        if hasattr(v, "model_dump"):
            return v.model_dump(mode="json")
        if isinstance(v, dict):
            return {k: plain(x) for k, x in v.items()}
        return [plain(x) for x in v] if isinstance(v, (list, tuple)) else v

    return {k: plain(v) for k, v in vars(graph).items()}


def routed_graph(graph: TopologyGraph) -> str:
    ensure_routes(graph)
    return _stable(_dump(graph_contents(graph)), Path("/nowhere"))


def product_outputs(graph: TopologyGraph, folder: Path) -> dict[str, str]:
    folder.mkdir(parents=True, exist_ok=True)
    out: dict[str, str] = {}
    results = export_all_piping_artefacts(graph, folder)
    out["artefacts.json"] = _dump(results["artefacts"])
    systems = [a.model_dump(mode="json") for a in build_systems_from_graph(graph)]
    packs = [p.model_dump(mode="json") for p in build_hydrotest_packs(graph)]
    out["test_packs.json"] = _dump([systems, packs])
    out["work_packages.json"] = _dump([w.model_dump(mode="json") for w in build_work_packages(graph)])
    out["mto.json"] = _dump(build_mto(graph))
    out["flexibility.json"] = _dump(screen_graph(graph))
    out["clash.json"] = _dump(clash_check(graph))
    export_mto(graph, folder)
    export_weld_ndt(graph, folder)
    export_lists_xlsx(graph, folder / "lists.xlsx")
    export_ga_dxf(graph, folder / "ga.dxf")
    export_ga_pdf(graph, folder / "ga.pdf")
    export_ifc4(graph, folder / "model.ifc")
    for line in graph.pipelines:
        export_iso_dxf(graph, line, folder / f"iso_{line}.dxf")
        export_iso_pdf(graph, line, folder / f"iso_{line}.pdf")
    for path in sorted((folder / "pcf").glob("*.pcf")):
        out[f"read back:{path.name}"] = _dump([asdict(parse_pcf(path)), parse_pcf_strict(path)])
    out["maturity.json"] = _dump(assess_maturity(graph))
    out["graph.json"] = _dump(graph_contents(graph))
    readers = {".dxf": _dxf, ".pdf": _pdf, ".xlsx": _xlsx, ".ifc": _ifc}
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        read = readers.get(path.suffix, lambda p: p.read_text(encoding="utf-8"))
        out[f"file:{path.relative_to(folder)}"] = read(path)
    return {name: _stable(text, folder) for name, text in sorted(out.items())}


def tool_results(folder: Path) -> dict[str, str]:
    """One working session through the tools, on the plant and schedule in ``fixtures/``."""
    call = agent_tools.call_tool
    folder.mkdir(parents=True, exist_ok=True)
    agent_tools.SESSION.output_dir = folder
    out: dict[str, Any] = {"ingest": call("ingest_dexpi", {"path": str(default_fixture_path())})}
    out["work packages"] = call("build_work_packages")
    out["schedule"] = call("attach_schedule", {"path": str(default_fixture_path().with_name("sample_schedule.json"))})
    for weeks, disciplines in ((3, None), (1, None), (6, ["PIP", "INS"])):
        args = {"weeks": weeks, "disciplines": disciplines}
        out[f"look ahead {weeks} {disciplines}"] = look = call("look_ahead", {**args, "export_csv": True})
        export_xer(look, folder / f"{weeks}.xer")
        export_mspdi(look, folder / f"{weeks}.mspdi.xml")
        out[f"files {weeks}"] = [(folder / f"{weeks}{ext}").read_text() for ext in (".xer", ".mspdi.xml")]
    out["co-activity"] = call("co_activity_check", {"export_report": True})
    out["co-activity PIP"] = call("co_activity_check", {"disciplines": ["PIP"]})
    out["conflicts by day"] = agent_tools.SESSION.schedule.conflicts_by_day()
    out["test packs"] = call("build_test_packs")
    out["query"] = call("query_graph", {"line_id": "LINE-120-P-1001"})
    out["exports"] = call("export_artefacts")
    for kind, entity, change in (
        ("line", "LINE-120-P-1001", {"nominal_bore": '8"'}),
        ("tag", "120-VEPR-2010", {"service": "PROCESS"}),
    ):
        out[f"revise {kind}"] = call("revise_pid", {"entity_type": kind, "entity_id": entity, "updates": change})
        out[f"rerun {kind}"] = call("cascade_rerun")
        out[f"stages {kind}"] = [s.model_dump(mode="json") for s in agent_tools.SESSION.job.stages]
    for stage in JobStage:
        out[f"stage {stage.value}"] = call("run_pipeline_stage", {"stage": stage.value})
    for level in ("FEED", "DD", "IFC"):
        out[f"maturity {level}"] = call("maturity_check", {"required": level})
    out["clash"] = call("clash_check")
    out["release"] = apply_iwp_release(agent_tools.SESSION.graph)
    return {name: _stable(_dump(value), folder) for name, value in out.items()}
