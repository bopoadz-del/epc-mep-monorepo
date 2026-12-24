"""Data-file resolution (_paths) for wheel and source layouts, and the demo entry point."""

from __future__ import annotations

from pathlib import Path

import pytest

from threadforge import _paths, cli


def _write_pyproject(path: Path, name: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "0"\n', encoding="utf-8")


def test_real_data_root_has_runtime_data():
    assert (_paths.FIXTURES_DIR / "sample_pid.xml").is_file()
    assert (_paths.PUBLIC_FIXTURES_DIR / "mspdi" / "mspdi.xsd").is_file()
    assert (_paths.PUBLIC_FIXTURES_DIR / "ifc" / "pipe_rack.ifc").is_file()
    assert _paths.ALEMBIC_INI.is_file()
    assert (_paths.ALEMBIC_DIR / "env.py").is_file()


def test_wheel_layout_uses_bundled_data(tmp_path):
    pkg = tmp_path / "site-packages" / "threadforge"
    (pkg / "_data" / "fixtures").mkdir(parents=True)
    assert _paths.resolve_data_root(pkg) == pkg / "_data"
    assert _paths.find_source_root(pkg) is None


def test_source_layout_finds_threadforge_distribution_not_outer_workspace(tmp_path):
    _write_pyproject(tmp_path, "some-workspace")
    (tmp_path / "fixtures").mkdir()
    dist = tmp_path / "packages" / "threadforge"
    _write_pyproject(dist, "threadforge")
    (dist / "fixtures").mkdir()
    pkg = dist / "src" / "threadforge"
    pkg.mkdir(parents=True)
    assert _paths.find_source_root(pkg) == dist
    assert _paths.resolve_data_root(pkg) == dist


def test_missing_data_is_reported(tmp_path):
    _write_pyproject(tmp_path, "not-threadforge")
    (tmp_path / "fixtures").mkdir()
    pkg = tmp_path / "src" / "threadforge"
    pkg.mkdir(parents=True)
    with pytest.raises(FileNotFoundError, match="data files not found"):
        _paths.resolve_data_root(pkg)


def test_cli_demo_runs_and_writes_artefacts(tmp_path, capsys):
    out = tmp_path / "demo-out"
    assert cli.main(["demo", "--output", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "DEMO COMPLETE" in printed
    assert list((out / "pcf").glob("*.pcf"))
    assert list((out / "iso").glob("*.svg"))
    assert (out / "clash" / "clash_report.json").is_file()
