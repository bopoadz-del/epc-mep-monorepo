"""D2: no silent fabricated geometry — flags + maturity refuse."""

from __future__ import annotations

from pathlib import Path

from threadforge.exporters.pdf import export_iso_pdf, extract_pdf_text
from threadforge.generators import (
    generate_dlb,
    generate_isometric,
    generate_quantities,
    write_pcf_text,
)
from threadforge.ingest_dexpi import load_fixture
from threadforge.maturity import MaturityLevel, maturity_check
from threadforge.pcf_reader import parse_pcf
from threadforge.routing import route_pipeline


def test_lite_has_one_fabricated_line():
    g = load_fixture("sample_pid.xml")
    flags = {
        p.line_number: route_pipeline(g, p).get("geometry_source")
        for p in g.pipelines.values()
    }
    fabricated = [ln for ln, src in flags.items() if src == "fabricated"]
    real = [ln for ln, src in flags.items() if src == "nozzle_xyz"]
    assert fabricated == ["120-P-1002"]
    assert "120-P-1001" in real
    assert "124-LPWP-2505" in real


def test_rich_fixture_zero_fabricated():
    g = load_fixture("sample_pid_rich.xml")
    for p in g.pipelines.values():
        r = route_pipeline(g, p)
        assert r.get("geometry_source") == "nozzle_xyz", p.line_number
        assert r.get("status") == "ok"


def test_artefacts_carry_fabricated_flag(tmp_path):
    g = load_fixture("sample_pid.xml")
    qty = generate_quantities(g)
    row = next(r for r in qty.payload["rows"] if r["line_number"] == "120-P-1002")
    assert row["length_source"] == "fabricated"
    assert row["geometry_source"] == "fabricated"
    assert row["status"] == "degraded"

    lid = "LINE-120-P-1002"
    iso = generate_isometric(g, lid)
    assert iso.payload["geometry_source"] == "fabricated"
    assert iso.payload["status"] == "degraded"
    for line, marked in ((lid, True), ("LINE-120-P-1001", False)):
        generate_isometric(g, line, output_dir=tmp_path)
        number = g.pipelines[line].line_number
        drawings = [p.read_text(encoding="utf-8") for p in (tmp_path / "iso").glob(f"{number}*.svg")]
        drawings.append(extract_pdf_text(Path(export_iso_pdf(g, line, tmp_path / f"{line}.pdf").path)))
        assert len(drawings) >= 3
        assert all(("FABRICATED" in d) is marked for d in drawings), line

    pcf = write_pcf_text(g, lid)
    doc = parse_pcf(pcf)
    assert any("FABRICATED" in v.upper() for v in doc.attributes.values())

    dlb = generate_dlb(g)
    assert "120-P-1002" in dlb.payload["fabricated_lines"]


def test_maturity_refuses_pcf_export_when_fabricated():
    g = load_fixture("sample_pid.xml")
    check = maturity_check(MaturityLevel.IFC, MaturityLevel.IFC, action="pcf_export", graph=g)
    assert check["allowed"] is False
    assert "120-P-1002" in check["fabricated_lines"]
    assert "Refused" in check["message"]


def test_maturity_allows_when_no_fabricated():
    from tests.crafted import crafted_ifc_ready_graph

    g = crafted_ifc_ready_graph()
    check = maturity_check(MaturityLevel.IFC, MaturityLevel.IFC, action="ifc_export", graph=g)
    assert check["fabricated_lines"] == []
    assert check["allowed"] is True
