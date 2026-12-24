"""The 35 DEXPI 1.3 sample drawings, and what a correct read of each one counts.

``dexpi13_counts.json`` was written once from the drawings and is what the parser
is held to. It lives with the tests: the product never looks up an expected answer.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from threadforge._paths import PUBLIC_FIXTURES_DIR
from threadforge.graph import TopologyGraph

DEXPI13 = PUBLIC_FIXTURES_DIR / "dexpi13"


def vendor_xmls() -> list[Path]:
    return sorted((DEXPI13 / "pids").glob("*.xml"))


def entity_counts(graph: TopologyGraph) -> dict[str, int]:
    return {
        "pipelines": len(graph.pipelines),
        "equipment": len(graph.equipment),
        "nozzles": len(graph.nozzles),
        "instruments": len(graph.instruments),
    }


def expected_counts() -> dict[str, Any]:
    table = json.loads(Path(__file__).with_name("dexpi13_counts.json").read_text(encoding="utf-8"))
    return dict(table["counts"])
