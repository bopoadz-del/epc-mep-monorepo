"""Agent-callable tool functions for ThreadForge.

Each public function is a stable tool surface an agent can call. The loaded plant
and everything derived from it live in a :class:`Session`. A process that serves
one user (CLI, demo, MCP stdio server, agent REPL) uses the module's ``SESSION``.
The HTTP server serves many: it runs every call and every job inside
:func:`use_session`, so nobody works on, or writes over, somebody else's plant.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from threadforge._paths import default_output_dir
from threadforge.cascade import CascadeEngine
from threadforge.clash import generate_clash_report
from threadforge.exporters.documents import FORMATS, write_documents
from threadforge.exporters.ifc_in import attach_ifc_obstacles
from threadforge.generators import (
    build_test_packs as _gen_build_test_packs,
)
from threadforge.generators import (
    build_work_packages as _gen_build_work_packages,
)
from threadforge.generators import (
    export_all_piping_artefacts,
    generate_csv_export,
    generate_dlb,
    generate_ga,
    generate_isometric,
    generate_pcf,
    generate_quantities,
    generate_supports_stub,
    regenerate_dirty,
    write_routes_artefact,
)
from threadforge.graph import TopologyGraph
from threadforge.ingest_dexpi import (
    coverage_report,
    default_fixture_path,
    load_fixture,
    parse_dexpi_xml,
)
from threadforge.iwp_release import apply_iwp_release, record_readiness
from threadforge.maturity import assess_maturity, mark_stage_done
from threadforge.maturity import maturity_check as _maturity_check
from threadforge.models import (
    JobPipeline,
    JobStage,
    MaturityLevel,
    StageStatus,
    WPType,
)
from threadforge.routing import generate_routes_astar
from threadforge.schedule_4d import Schedule4D


class Session:
    """One user's loaded plant, its derived state, and the folder its files go to."""

    def __init__(self, output_dir: Path | None = None) -> None:
        self.graph: TopologyGraph | None = None
        self.job: JobPipeline | None = None
        self.cascade: CascadeEngine | None = None
        self.schedule: Schedule4D | None = None
        self.test_packs: list[Any] = []
        self.output_dir: Path = output_dir if output_dir is not None else default_output_dir()


#: The session of a process that serves a single user.
SESSION = Session()
_ACTIVE: ContextVar[Session | None] = ContextVar("threadforge_session", default=None)


def current_session() -> Session:
    """The session given to :func:`use_session`, else the process's own ``SESSION``."""
    active = _ACTIVE.get()
    return SESSION if active is None else active


@contextmanager
def use_session(session: Session) -> Iterator[Session]:
    """Run the tools called in this block, in this thread or task, on ``session``."""
    token = _ACTIVE.set(session)
    try:
        yield session
    finally:
        _ACTIVE.reset(token)


def _require_graph() -> TopologyGraph:
    session = current_session()
    if session.graph is None:
        raise RuntimeError("No graph loaded — call ingest_dexpi first")
    return session.graph


def _ensure_job() -> JobPipeline:
    session = current_session()
    if session.job is None:
        session.job = JobPipeline(job_id="JOB-001", name="demo-job")
    if session.cascade is None and session.graph is not None:
        session.cascade = CascadeEngine(session.graph, session.job)
    return session.job


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

def ingest_dexpi(path: str | Path | None = None) -> dict[str, Any]:
    """Parse Proteus/DEXPI-shaped XML (or default fixture) into the topology graph."""
    session = current_session()
    if path is None:
        graph = load_fixture()
        source = str(default_fixture_path())
    else:
        p = Path(path)
        if p.name.endswith(".xml") and not p.is_absolute() and not p.exists():
            # allow fixture name
            try:
                graph = load_fixture(p.name)
                source = str(p)
            except FileNotFoundError:
                graph = parse_dexpi_xml(path)
                source = str(path)
        else:
            graph = parse_dexpi_xml(path)
            source = str(path)
    session.graph = graph
    job = JobPipeline(
        job_id="JOB-001",
        name=graph.metadata.get("plant", "job"),
        sheet_count=len(graph.sheets),
        target_maturity=MaturityLevel.L4_90,
    )
    mark_stage_done(job, JobStage.UPLOAD, "XML ingested")
    mark_stage_done(job, JobStage.TOPOLOGY, "Tags/lines/from-to built")
    if graph.volumes:
        mark_stage_done(job, JobStage.LAYOUT, "Design volumes loaded")
    session.job = job
    session.cascade = CascadeEngine(graph, job)
    session.schedule = Schedule4D(graph)
    assess_maturity(graph, job)
    return {
        "ok": True,
        "source": source,
        "summary": graph.connectivity_summary(),
        "maturity": job.current_maturity.value,
        "stages": {s.stage.value: s.status.value for s in job.stages},
        "multi_sheet": graph.metadata.get("multi_sheet"),
        "unreadable_values": graph.metadata.get("unreadable_values") or [],
        "dexpi_gaps": coverage_report()["gaps"][:5],
    }


def query_graph(**filters: Any) -> dict[str, Any]:
    """Query tags, lines, neighbors, volumes, or full summary."""
    graph = _require_graph()
    return graph.query(**filters)


def revise_pid(
    entity_type: str,
    entity_id: str,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Revise a tag or pipeline; records change and marks dirty artefacts."""
    session = current_session()
    graph = _require_graph()
    job = _ensure_job()
    assert session.cascade is not None

    if entity_type in ("tag", "equipment", "instrument"):
        revised = graph.revise_tag(entity_id, updates)
        payload = revised.model_dump(mode="json")
    elif entity_type in ("pipeline", "line"):
        revised_p = graph.revise_pipeline(entity_id, updates)
        payload = revised_p.model_dump(mode="json")
    else:
        raise ValueError(f"Unsupported entity_type: {entity_type}")

    event = session.cascade.record_change(entity_type, entity_id, "revise", updates)
    return {
        "ok": True,
        "change_id": event.id,
        "entity": payload,
        "dirty": session.cascade.dirty_summary(),
        "stages": {s.stage.value: s.status.value for s in job.stages},
    }


def cascade_rerun() -> dict[str, Any]:
    """Re-run generators for artefacts dirtied by the last change."""
    session = current_session()
    graph = _require_graph()
    if session.cascade is None or session.cascade.last_dirty is None:
        return {"ok": True, "message": "Nothing dirty", "regenerated": []}
    dirty = session.cascade.last_dirty
    result = regenerate_dirty(
        graph, dirty.artefact_kinds, dirty.affected_wp_ids, output_dir=session.output_dir
    )
    for art in session.cascade.artefacts.values():
        if art.id in dirty.artefact_ids or art.kind in dirty.artefact_kinds:
            art.status = "ready" if art.status == "dirty" else art.status
    job = _ensure_job()
    for stage in dirty.affected_stages:
        st = job.stage_state(stage)
        if st.status == StageStatus.DIRTY:
            st.status = StageStatus.DONE
            st.message = "Re-run complete"
            st.updated_at = datetime.now(UTC)
    for wid in dirty.affected_wp_ids:
        wp = graph.work_packages.get(wid)
        if wp and wp.status == "dirty":
            wp.status = "planned"
    return {"ok": True, "change_id": dirty.change_id, **result}


def build_test_packs_tool() -> dict[str, Any]:
    """Build test packs from system boundary tags."""
    session = current_session()
    graph = _require_graph()
    packs = _gen_build_test_packs(graph)
    session.test_packs = packs
    return {
        "ok": True,
        "count": len(packs),
        "test_packs": [p.model_dump(mode="json") for p in packs],
    }


def build_work_packages_tool(wp_type: str = "CWP") -> dict[str, Any]:
    """Build CWP/IWP work packages from design volumes + tags."""
    graph = _require_graph()
    graph.work_packages.clear()
    wps = _gen_build_work_packages(graph, wp_type=WPType(wp_type))
    job = _ensure_job()
    if job.stage_state(JobStage.LAYOUT).status != StageStatus.DONE:
        mark_stage_done(job, JobStage.LAYOUT, "Volumes → WPs")
    return {
        "ok": True,
        "count": len(wps),
        "work_packages": [w.model_dump(mode="json") for w in wps],
    }


def attach_schedule(path: str | Path) -> dict[str, Any]:
    """Import schedule JSON/CSV and attach dates to work packages."""
    session = current_session()
    graph = _require_graph()
    if session.schedule is None:
        session.schedule = Schedule4D(graph)
    path = Path(path)
    if path.suffix.lower() == ".csv":
        n = session.schedule.load_csv(path)
    else:
        n = session.schedule.load_json(path)
    updated = session.schedule.attach_to_work_packages()
    return {
        "ok": True,
        "activities_loaded": n,
        "wps_updated": updated,
        "schedule_date": session.schedule.schedule_date.isoformat(),
    }


def look_ahead(
    weeks: int = 3,
    from_date: str | None = None,
    disciplines: list[str] | None = None,
    export_csv: bool = False,
    released_only: bool = False,
) -> dict[str, Any]:
    """List WPs/activities in the look-ahead window (by discipline, or only the released IWPs; optional CSV)."""
    session = current_session()
    if session.schedule is None:
        raise RuntimeError("No schedule — call attach_schedule first")
    result = session.schedule.look_ahead(
        weeks=weeks, from_date=from_date, disciplines=disciplines, released_only=released_only
    )
    if export_csv:
        out = session.output_dir / "schedule" / "look_ahead.csv"
        session.schedule.export_look_ahead_csv(
            out, weeks=weeks, from_date=from_date, disciplines=disciplines
        )
        result["csv_path"] = str(out)
    return result


def co_activity_check(
    disciplines: list[str] | None = None,
    export_report: bool = False,
) -> dict[str, Any]:
    """Flag work packages that overlap in time and share a design volume."""
    session = current_session()
    if session.schedule is None:
        raise RuntimeError("No schedule — call attach_schedule first")
    result = session.schedule.co_activity_check(disciplines=disciplines)
    result["by_day"] = session.schedule.conflicts_by_day(disciplines=disciplines)["days"]
    if export_report:
        out = session.output_dir / "schedule" / "co_activity_report.json"
        session.schedule.export_co_activity_report(out, disciplines=disciplines)
        result["report_path"] = str(out)
    return result


def maturity_check(
    required: str = "IFC",
    action: str = "export",
) -> dict[str, Any]:
    """Refuse IFC-grade export when current maturity is below the gate."""
    graph = _require_graph()
    job = _ensure_job()
    assessment = assess_maturity(graph, job)
    check = _maturity_check(
        job.current_maturity,
        MaturityLevel(required),
        action=action,
    )
    return {**check, "assessment": assessment}


def export_artefacts(output_dir: str | Path | None = None) -> dict[str, Any]:
    """Write PCF, ISO, GA, routes, quantities under output/."""
    session = current_session()
    graph = _require_graph()
    out = Path(output_dir) if output_dir else session.output_dir
    session.output_dir = out
    return {"ok": True, **export_all_piping_artefacts(graph, out)}


def export_documents(formats: list[str] | None = None, output_dir: str | Path | None = None) -> dict[str, Any]:
    """Write IFC, DXF, PDF, XLSX, MTO, weld/NDT and schedule (XER + MS Project) files; all of them by default."""
    session = current_session()
    graph = _require_graph()
    out = Path(output_dir) if output_dir else session.output_dir
    session.output_dir = out
    if formats is None:
        scheduled = session.schedule is not None and bool(session.schedule.activities)
        formats = [name for name in FORMATS if name != "schedule" or scheduled]
    written = write_documents(graph, session.schedule, formats, out)
    return {
        "ok": True,
        "formats": formats,
        "output_dir": str(out),
        "artefacts": [art.model_dump(mode="json", exclude={"payload"}) for art in written],
    }


def release_iwps(readiness: dict[str, dict[str, bool]] | None = None) -> dict[str, Any]:
    """Record what is ready per IWP (materials_on_site, drawings_ifc, scaffold, permit) and list the released ones."""
    graph = _require_graph()
    if not any(wp.wp_type == WPType.IWP for wp in graph.work_packages.values()):
        raise RuntimeError("No IWPs — call build_work_packages first")
    for iwp_id, stated in (readiness or {}).items():
        wp = graph.work_packages.get(iwp_id)
        if wp is None or wp.wp_type != WPType.IWP:
            raise ValueError(f"no IWP {iwp_id!r}")
        record_readiness(wp, stated)
    return {"ok": True, **apply_iwp_release(graph)}


def attach_obstacles(path: str | Path) -> dict[str, Any]:
    """Load existing steel and equipment from an IFC file, and route every line again to clear them."""
    graph = _require_graph()
    found = attach_ifc_obstacles(graph, path)
    if found["wall"]:
        raise ValueError(f"{Path(path).name}: only IFC files can be read as obstacles")
    routes = generate_routes_astar(graph)
    return {
        "ok": True,
        "schema": found["schema"],
        "structure_count": found["structure_count"],
        "equipment_count": found["equipment_count"],
        "message": routes.message,
    }


def clash_check(clearance: float = 0.025) -> dict[str, Any]:
    """Run capsule clash detection; write output/clash/clash_report.json.

    ``clearance`` (metres) is the soft-clash band beyond touching outer radii.
    """
    session = current_session()
    if not math.isfinite(clearance) or clearance < 0:
        raise ValueError(f"clearance must be a finite, non-negative distance in metres, got {clearance!r}")
    graph = _require_graph()
    art = generate_clash_report(graph, output_dir=session.output_dir, clearance=clearance)
    return {"ok": True, **art.model_dump(mode="json"), "clearance": clearance}


def dexpi_coverage() -> dict[str, Any]:
    """Report supported DEXPI-shaped elements vs known gaps (WALL)."""
    return coverage_report()


def run_pipeline_stage(stage: str, run_all: bool = False) -> dict[str, Any]:
    """Run one (or all) Pid-to-3d pipeline stages."""
    session = current_session()
    graph = _require_graph()
    job = _ensure_job()
    assert session.cascade is not None
    out = session.output_dir

    order = list(JobStage)
    if run_all:
        stages = order
    else:
        stages = [JobStage(stage)]

    results: list[dict[str, Any]] = []
    for stg in stages:
        st = job.stage_state(stg)
        st.status = StageStatus.RUNNING
        st.updated_at = datetime.now(UTC)
        artefacts: list[dict[str, Any]] = []

        if stg == JobStage.UPLOAD:
            st.message = "Upload already satisfied by ingest"
        elif stg == JobStage.TOPOLOGY:
            st.message = f"Topology: {graph.connectivity_summary()}"
        elif stg == JobStage.LAYOUT:
            if not graph.volumes:
                st.message = "No design volumes — layout partial"
            else:
                st.message = f"{len(graph.volumes)} design volumes"
            if not graph.work_packages:
                _gen_build_work_packages(graph)
        elif stg == JobStage.PIPING:
            art = write_routes_artefact(graph, out)
            session.cascade.register_artefact(art)
            artefacts.append(art.model_dump(mode="json"))
            art2 = generate_supports_stub(graph, out)
            session.cascade.register_artefact(art2)
            artefacts.append(art2.model_dump(mode="json"))
            for lid in graph.pipelines:
                iso = generate_isometric(graph, lid, out)
                session.cascade.register_artefact(iso)
                artefacts.append(iso.model_dump(mode="json"))
            st.message = "Piping routes + iso packages generated"
        elif stg == JobStage.OUTPUTS:
            factories: list[Any] = [
                lambda: generate_quantities(graph, output_dir=out),
                lambda: generate_csv_export(graph, out),
                lambda: generate_ga(graph, out),
                lambda: generate_dlb(graph, out),
            ]
            for factory in factories:
                art = factory()
                session.cascade.register_artefact(art)
                artefacts.append(art.model_dump(mode="json"))
            for lid in graph.pipelines:
                pcf = generate_pcf(graph, lid, out)
                session.cascade.register_artefact(pcf)
                artefacts.append(pcf.model_dump(mode="json"))
            st.message = "Output artefacts written (PCF/GA/CSV/QTY)"

        mark_stage_done(job, stg, st.message or "Done")
        results.append(
            {
                "stage": stg.value,
                "status": st.status.value,
                "message": st.message,
                "artefacts": artefacts,
            }
        )

    assessment = assess_maturity(graph, job)
    return {
        "ok": True,
        "results": results,
        "maturity": assessment,
        "stages": {s.stage.value: s.status.value for s in job.stages},
        "output_dir": str(out),
    }


# Public names matching the deliverable tool list
build_test_packs = build_test_packs_tool
build_work_packages = build_work_packages_tool


TOOL_REGISTRY: dict[str, Any] = {
    "ingest_dexpi": ingest_dexpi,
    "query_graph": query_graph,
    "revise_pid": revise_pid,
    "cascade_rerun": cascade_rerun,
    "build_test_packs": build_test_packs_tool,
    "build_work_packages": build_work_packages_tool,
    "attach_schedule": attach_schedule,
    "look_ahead": look_ahead,
    "co_activity_check": co_activity_check,
    "maturity_check": maturity_check,
    "run_pipeline_stage": run_pipeline_stage,
    "export_artefacts": export_artefacts,
    "export_documents": export_documents,
    "release_iwps": release_iwps,
    "attach_obstacles": attach_obstacles,
    "dexpi_coverage": dexpi_coverage,
    "clash_check": clash_check,
}


def list_tools() -> list[str]:
    return sorted(TOOL_REGISTRY.keys())


def call_tool(name: str, arguments: dict[str, Any] | None = None) -> Any:
    """Dispatch a tool by name (used by agent REPL)."""
    if name not in TOOL_REGISTRY:
        raise KeyError(f"Unknown tool: {name}. Available: {list_tools()}")
    fn = TOOL_REGISTRY[name]
    return fn(**(arguments or {}))
