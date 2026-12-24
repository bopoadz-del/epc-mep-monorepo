"""B28: FEED→DD→IFC from data; IFC refuses unless all gates pass."""

import pytest

from tests.crafted import crafted_150_into_300, crafted_feed_graph, crafted_ifc_ready_graph
from threadforge.maturity import failed_gates, issue_ifc, ladder_from_gates, maturity_check
from threadforge.models import FromTo, MaturityLevel


def test_ifc_ready_issues():
    r = issue_ifc(crafted_ifc_ready_graph())
    assert r["allowed"] is True
    assert r["ladder"] == "IFC"
    assert r["reasons"]["fabricated_count"] == 0
    assert r["reasons"]["flex_screen_pass"] is True


def test_feed_refuses_ifc():
    r = issue_ifc(crafted_feed_graph())
    assert r["allowed"] is False
    assert r["ladder"] == "FEED"
    assert "Refused" in r["message"]


def test_dd_when_pressure_but_flex_fails():
    assert (
        ladder_from_gates(
            {
                "fabricated_count": 0,
                "unmatched_opc_count": 0,
                "spec_break_violations": 0,
                "clash_hard": 0,
                "flex_screen_pass": False,
                "design_pressure_present": True,
            }
        )
        == "DD"
    )


# Each condition broken on its own, in the graph and not in the summary of it.


def _fabricated(g):
    g.routes["LINE-IFC-OK"]["geometry_source"] = "fabricated"


def _unmatched_opc(g):
    g.add_from_to(FromTo(id="OPC", from_id="IFC-N2", to_id="ELSEWHERE", connection_type="opc", matched=False))


def _spec_break(g):
    other = crafted_150_into_300()
    for lid, pipe in other.pipelines.items():
        pipe.metadata["DesignPressure"] = 10.0
        pipe.metadata["design_temp_c"] = 38.0
        g.pipelines[lid] = pipe
        # The ready line's own loop, moved well clear of it.
        g.routes[lid] = {
            **g.routes["LINE-IFC-OK"],
            "line_id": lid,
            "points": [{**p, "z": p["z"] + 20.0 * len(g.routes)} for p in g.routes["LINE-IFC-OK"]["points"]],
        }
    g.from_tos.update(other.from_tos)


def _hard_clash(g):
    twin = g.pipelines["LINE-IFC-OK"].model_copy(update={"id": "TWIN", "from_tag": "T1", "to_tag": "T2"}, deep=True)
    g.pipelines["TWIN"] = twin
    g.routes["TWIN"] = {**g.routes["LINE-IFC-OK"], "line_id": "TWIN", "line_number": "TWIN", "from": "T1", "to": "T2"}


def _stiff(g):
    g.routes["LINE-IFC-OK"]["points"] = [{"x": 0.0, "y": 0.0, "z": 5.0}, {"x": 10.0, "y": 0.0, "z": 5.0}]
    g.pipelines["LINE-IFC-OK"].metadata["design_temp_c"] = 200.0


def _no_pressure(g):
    del g.pipelines["LINE-IFC-OK"].metadata["DesignPressure"]


def _unreadable_pressure(g):
    g.pipelines["LINE-IFC-OK"].metadata["DesignPressure"] = "TBC"


@pytest.mark.parametrize(
    ("break_it", "gate", "ladder"),
    [
        (_fabricated, "fabricated_count", "DD"),
        (_unmatched_opc, "unmatched_opc_count", "DD"),
        (_spec_break, "spec_break_violations", "DD"),
        (_hard_clash, "clash_hard", "DD"),
        (_stiff, "flex_screen_pass", "DD"),
        (_no_pressure, "design_pressure_present", "FEED"),
        (_unreadable_pressure, "design_pressure_present", "FEED"),
    ],
)
def test_each_condition_alone_stops_ifc_issue(break_it, gate, ladder):
    g = crafted_ifc_ready_graph()
    break_it(g)
    refused = issue_ifc(g)
    assert refused["failed"] == [gate]
    assert refused["allowed"] is False
    assert refused["ladder"] == ladder
    assert gate in refused["message"]
    check = maturity_check(MaturityLevel.IFC, action="ifc_export", graph=g)
    assert check["allowed"] is False and check["failed"] == [gate]


@pytest.mark.parametrize("key", ["DesignPressure", "design_pressure", "design_pressure_barg"])
def test_a_design_pressure_is_accepted_under_every_name_the_hydrotest_reads(key):
    g = crafted_ifc_ready_graph()
    del g.pipelines["LINE-IFC-OK"].metadata["DesignPressure"]
    g.pipelines["LINE-IFC-OK"].metadata[key] = "10"
    assert issue_ifc(g)["allowed"] is True


def test_a_condition_nobody_evaluated_counts_as_failed():
    gates = issue_ifc(crafted_ifc_ready_graph())["reasons"]
    assert failed_gates(gates) == []
    for gate in gates:
        assert failed_gates({k: v for k, v in gates.items() if k != gate}) == [gate]
