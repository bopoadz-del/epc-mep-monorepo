"""One file per artefact kind and line, to see which a revision leaves alone."""

from __future__ import annotations

import json
from pathlib import Path

from threadforge.cascade import CascadeEngine
from threadforge.clash import generate_clash_report
from threadforge.generators import (
    build_systems_from_graph,
    build_test_packs,
    build_work_packages,
    generate_csv_export,
    generate_dlb,
    generate_ga,
    generate_isometric,
    generate_pcf,
    generate_quantities,
    generate_supports_stub,
    write_routes_artefact,
)
from threadforge.models import ArtefactDescriptor, ArtefactKind


def write_kind_file(
    engine: CascadeEngine,
    kind: ArtefactKind,
    line_id: str,
    output_dir: Path,
) -> ArtefactDescriptor:
    scoped = output_dir / line_id / kind.value
    scoped.mkdir(parents=True, exist_ok=True)
    if kind == ArtefactKind.PCF:
        art = generate_pcf(engine.graph, line_id, scoped)
    elif kind == ArtefactKind.ISOMETRIC:
        art = generate_isometric(engine.graph, line_id, scoped)
    elif kind == ArtefactKind.QUANTITIES:
        art = generate_quantities(engine.graph, output_dir=scoped)
    elif kind == ArtefactKind.GA:
        art = generate_ga(engine.graph, scoped)
    elif kind == ArtefactKind.DLB:
        art = generate_dlb(engine.graph, scoped)
    elif kind == ArtefactKind.CSV:
        art = generate_csv_export(engine.graph, scoped)
    elif kind == ArtefactKind.ROUTES:
        art = write_routes_artefact(engine.graph, scoped)
    elif kind == ArtefactKind.SUPPORTS:
        art = generate_supports_stub(engine.graph, scoped)
    elif kind == ArtefactKind.CLASH:
        art = generate_clash_report(engine.graph, scoped)
    elif kind == ArtefactKind.TEST_PACK:
        packs = build_test_packs(engine.graph)
        path = scoped / "test_packs.json"
        path.write_text(
            json.dumps([p.model_dump(mode="json") for p in packs], indent=2, sort_keys=True),
            encoding="utf-8",
        )
        art = ArtefactDescriptor(
            id=f"TPK-{line_id}",
            kind=kind,
            status="ready",
            path=str(path),
            related_lines=[line_id],
        )
    elif kind == ArtefactKind.WORK_PACKAGE:
        if not engine.graph.work_packages:
            build_work_packages(engine.graph)
        path = scoped / "work_packages.json"
        path.write_text(
            json.dumps(
                [w.model_dump(mode="json") for w in engine.graph.work_packages.values()],
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        art = ArtefactDescriptor(
            id=f"WP-{line_id}",
            kind=kind,
            status="ready",
            path=str(path),
            related_lines=[line_id],
        )
    elif kind == ArtefactKind.SYSTEM:
        arts = build_systems_from_graph(engine.graph)
        path = scoped / "systems.json"
        path.write_text(
            json.dumps([a.payload for a in arts], indent=2, sort_keys=True),
            encoding="utf-8",
        )
        art = ArtefactDescriptor(
            id=f"SYS-{line_id}",
            kind=kind,
            status="ready",
            path=str(path),
            related_lines=[line_id],
        )
    else:
        raise ValueError(f"unsupported kind {kind}")
    art.related_lines = [line_id]
    art.id = f"{kind.value}-{line_id}"
    engine.register_artefact(art)
    return art
