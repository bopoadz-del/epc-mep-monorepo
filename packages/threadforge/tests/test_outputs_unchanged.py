"""What the product writes today, held against what it wrote when it was last checked.

The other tests say what is right. These say that nothing else moved: every
file and tool result for four small models and two public P&IDs, one of them read
with two others as one plant, and the graph
and routes read from every public P&ID.

After an intended change, look at the difference and record it with
``python -m tests.test_outputs_unchanged``.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

import pytest

from tests.crafted import four_line_ifc_graph
from tests.outputs import product_outputs, routed_graph, tool_results
from threadforge.exporters.ifc_in import attach_ifc_obstacles, public_rack_path
from threadforge.ingest_dexpi import load_fixture, load_fixtures_multi, parse_dexpi_xml
from threadforge.routing import generate_routes_astar

PACKAGE = Path(__file__).resolve().parents[1]
# One small plant that uses every kind of element the reader knows.
RICH_XML = (PACKAGE / "tests" / "every_element.xml").read_bytes()
RECORDED = PACKAGE / "tests" / "golden" / "current"
PUBLIC = sorted(p.name for p in (PACKAGE / "fixtures" / "public" / "dexpi13" / "pids").glob("*.xml"))


def _three_sheets():
    pids = PACKAGE / "fixtures" / "public" / "dexpi13" / "pids"
    first, second = sorted(pids.glob("C0[23]*.xml"))
    return load_fixtures_multi([first, second, PACKAGE / "fixtures" / "sample_pid_rich.xml"])


def _beside_steelwork():
    graph = four_line_ifc_graph()
    attach_ifc_obstacles(graph, public_rack_path())
    generate_routes_astar(graph)
    return graph


MODELS = {
    "sample_pid": lambda: load_fixture("sample_pid.xml"),
    "sample_pid_rich": lambda: load_fixture("sample_pid_rich.xml"),
    "every_element": lambda: parse_dexpi_xml(RICH_XML),
    "C01V04": lambda: load_fixture("C01V04-VER.EX01.xml"),
    "three_sheets": _three_sheets,
    "beside_steelwork": _beside_steelwork,
}
READABLE = "sample_pid"  # kept as text, so a difference can be read; the rest as digests


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _recorded(name: str) -> dict[str, str]:
    return json.loads((RECORDED / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("model", MODELS)
def test_every_file_written_for_a_model(model, tmp_path):
    outputs = product_outputs(MODELS[model](), tmp_path)
    recorded = _recorded(model)
    assert set(outputs) == set(recorded)
    if model == READABLE:
        for name, text in outputs.items():
            assert text.splitlines() == recorded[name].splitlines(), name
    assert [n for n, t in outputs.items() if model != READABLE and _digest(t) != recorded[n]] == []


def test_every_tool_result_of_a_session(tmp_path):
    results, recorded = tool_results(tmp_path), _recorded("tools")
    assert set(results) == set(recorded)
    assert [n for n, t in results.items() if _digest(t) != recorded[n]] == []


def test_graph_and_routes_of_every_public_drawing():
    recorded = _recorded("public_drawings")
    assert set(recorded) == set(PUBLIC)
    assert [n for n in PUBLIC if _digest(routed_graph(load_fixture(n))) != recorded[n]] == []


def record() -> None:
    RECORDED.mkdir(parents=True, exist_ok=True)
    kept: dict[str, dict[str, str]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for model, load in MODELS.items():
            outputs = product_outputs(load(), Path(tmp) / model)
            kept[model] = outputs if model == READABLE else {n: _digest(t) for n, t in outputs.items()}
        kept["tools"] = {n: _digest(t) for n, t in tool_results(Path(tmp) / "tools").items()}
    kept["public_drawings"] = {n: _digest(routed_graph(load_fixture(n))) for n in PUBLIC}
    for name, content in kept.items():
        (RECORDED / f"{name}.json").write_text(json.dumps(content, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    record()
    print(f"recorded in {RECORDED}", file=sys.stderr)
