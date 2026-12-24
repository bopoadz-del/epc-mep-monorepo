"""Smoke tests for agent tool surface."""


import json

from threadforge import agent_tools


def test_tool_registry():
    expected = {
        "ingest_dexpi",
        "query_graph",
        "revise_pid",
        "cascade_rerun",
        "build_test_packs",
        "build_work_packages",
        "attach_schedule",
        "look_ahead",
        "co_activity_check",
        "maturity_check",
        "run_pipeline_stage",
        "export_artefacts",
        "dexpi_coverage",
    }
    assert expected.issubset(set(agent_tools.list_tools()))


def test_pipeline_run_all(fixtures_dir):
    agent_tools.ingest_dexpi()
    out = agent_tools.run_pipeline_stage("outputs", run_all=True)
    assert out["ok"] is True
    assert out["stages"]["outputs"] == "done"
    agent_tools.build_work_packages()
    agent_tools.attach_schedule(fixtures_dir / "sample_schedule.json")
    co = agent_tools.co_activity_check()
    assert "flagged_count" in co


def test_clash_check_tool_applies_clearance(fixtures_dir, tmp_path):
    """The tool's clearance argument reaches the clash engine (soft band widens)."""
    import pytest

    agent_tools.SESSION.output_dir = tmp_path
    agent_tools.ingest_dexpi(fixtures_dir / "sample_pid_rich.xml")
    agent_tools.run_pipeline_stage("piping")

    narrow = agent_tools.clash_check(clearance=0.0)
    wide = agent_tools.clash_check(clearance=2.0)

    assert narrow["payload"]["clearance_m"] == 0.0
    assert wide["payload"]["clearance_m"] == 2.0
    assert wide["clearance"] == 2.0
    assert wide["payload"]["soft_count"] > narrow["payload"]["soft_count"]
    # Hard clashes do not depend on the soft clearance band.
    assert wide["payload"]["hard_count"] == narrow["payload"]["hard_count"]
    # The written report carries the requested clearance too.
    written = json.loads((tmp_path / "clash" / "clash_report.json").read_text(encoding="utf-8"))
    assert written["clearance_m"] == 2.0

    with pytest.raises(ValueError):
        agent_tools.clash_check(clearance=-0.1)
