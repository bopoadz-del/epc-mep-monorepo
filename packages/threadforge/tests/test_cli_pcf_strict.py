"""Cover CLI subcommands and independent pcf_strict parser (B36)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.pcf_strict import PCF_KEYWORDS, assert_pcf_strict, parse_pcf_strict
from threadforge import agent_tools
from threadforge._paths import FIXTURES_DIR
from threadforge.cli import main
from threadforge.generators import write_pcf_text
from threadforge.ingest_dexpi import load_fixture
from threadforge.models import JobStage
from threadforge.pcf_reader import parse_pcf
from threadforge.routing import ensure_routes


@pytest.fixture
def cli(capsys, tmp_path):
    """Runs one command in a session of its own and returns what it printed."""

    def run(*argv: str):
        assert main(list(argv)) == 0
        return json.loads(capsys.readouterr().out)

    with agent_tools.use_session(agent_tools.Session(output_dir=tmp_path)):
        yield run


def test_cli_answers_what_the_tools_answer(cli):
    assert cli("tools") == agent_tools.list_tools()
    # A command that needs a plant loads the bundled sample when none was given.
    assert cli("query", "--summary")["summary"]["pipeline_count"] == 3
    assert cli("query", "--tag-id", "120-VEPR-2010")["tag"]["name"] == "120-VEPR-2010"
    assert cli("ingest", "--path", "sample_pid_rich.xml")["summary"]["pipeline_count"] == 4
    packs = cli("test-packs")
    assert packs["count"] == len(packs["test_packs"]) > 0
    packages = cli("work-packages")
    assert {w["wp_type"] for w in packages["work_packages"]} >= {"CWA", "CWP"}
    assert cli("schedule", str(FIXTURES_DIR / "sample_schedule.json"))["activities_loaded"] == 8
    window = cli("look-ahead", "--weeks", "2")
    assert (window["from"], window["to"]) == ("2027-03-03", "2027-03-17")
    assert "flagged" in cli("co-activity")
    assert cli("maturity", "--required", "FEED")["allowed"] is True
    assert cli("maturity")["allowed"] is False
    assert [r["stage"] for r in cli("pipeline", "--stage", "outputs")["results"]] == ["outputs"]
    assert [r["stage"] for r in cli("pipeline", "--all")["results"]] == [s.value for s in JobStage]


def bores(pcf: Path) -> set[float]:
    return {e.bore for c in parse_pcf(pcf.read_text()).components for e in c.end_points if e.bore}


def test_cli_revises_a_line_and_writes_its_files_again(cli, tmp_path):
    cli("ingest", "--path", "sample_pid_rich.xml")
    assert cli("cascade")["regenerated"] == []
    agent_tools.export_artefacts()
    pcf = tmp_path / "pcf" / "200-P-1001.pcf"
    assert bores(pcf) >= {150.0} and 200.0 not in bores(pcf)
    revised = cli("revise", "line", "LINE-200-P-1001", "--set", "service", "REV", "--set", "nominal_bore", '8"')
    assert (revised["entity"]["service"], revised["entity"]["nominal_bore"]) == ("REV", '8"')
    assert cli("cascade")["regenerated"]
    assert bores(pcf) >= {200.0}


def test_pcf_strict_contiguous(tmp_path):
    g = load_fixture("sample_pid_rich.xml")
    ensure_routes(g)
    text = write_pcf_text(g, "LINE-200-P-1001")
    path = tmp_path / "a.pcf"
    path.write_text(text, encoding="utf-8")
    doc = parse_pcf_strict(path)
    assert "PIPE" in PCF_KEYWORDS
    assert doc["components"]
    assert "PIPE" in doc["keywords_seen"]
    assert_pcf_strict(path)


def test_pcf_strict_gap_not_contiguous(tmp_path):
    path = tmp_path / "gap.pcf"
    path.write_text(
        "PIPELINE-REFERENCE GAP\n"
        "PIPE\nEND-POINT 0 0 0 100\nEND-POINT 1000 0 0 100\n"
        "PIPE\nEND-POINT 2000 0 0 100\nEND-POINT 3000 0 0 100\n",
        encoding="utf-8",
    )
    doc = parse_pcf_strict(path)
    assert doc["contiguous"] is False
    try:
        assert_pcf_strict(path)
        raise AssertionError("expected gap")
    except ValueError as exc:
        assert "non-contiguous" in str(exc)
