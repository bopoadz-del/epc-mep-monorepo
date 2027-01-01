"""A rule that governs nothing in the model was not satisfied by it.

The clearance and access checks used to count every loaded rule as satisfied,
also where none of them says anything about the element that moves.
"""
from __future__ import annotations

import pytest

from app.blocks import clearance_rules
from app.kit.engine import load_model
from app.monitors import ALL_MONITORS, PASS, UNPROVABLE, MonitorContext, run_all
from app.monitors.geometry import in_reach, reach_m
from tests.conftest import ALIASES
from tests.fixtures.build_fixtures import BoxSpec, build

SEGMENT = "IfcFlowSegment"


def duct(name: str, x: float, y: float = 0.0, z: float = 3.0, length: float = 1.0, what="ventilation duct") -> BoxSpec:
    """A piece along X, 300 mm square, that begins at ``x``."""
    return BoxSpec(f"{what} {name}", SEGMENT, x + length / 2, y, z, length, 0.3, 0.3)


def rule(a: str, b: str, gap_mm: float, axis: str = "any"):
    source = {"doc": "spec", "clause": "1", "text_hash": "h"}
    raw = {"rule_id": f"{a}-{b}", "system_a": a, "system_b": b, "min_gap_mm": gap_mm, "axis": axis,
           "precedence": "project_spec", "source": source}
    return clearance_rules.load_rules([raw])


TRAY = duct("T", 0.0, y=9.0, what="electric cable tray")
GAS = duct("G", 0.0, y=20.0, what="gas main")
CHECK = {"rules": "clearances_satisfied", "access_rules": "access_preserved"}


@pytest.fixture
def judge(tmp_path):
    """Move duct A by a vector in a model of these pieces; the checks by name, and the model."""

    def _judge(specs: list[BoxSpec], vector, **tables):
        model = load_model(build(specs, tmp_path / f"{len(list(tmp_path.iterdir()))}.ifc"), aliases_path=str(ALIASES))
        gid = {e.name[-1]: e.global_id for e in model.elements}
        ctx = MonitorContext(
            model=model, element_gid=gid["A"], vector_mm=vector, zone_key="z", zone_gids=sorted(gid.values()),
            buffer_gids=[], neighbour_zone_gids={}, **{"rules": [], **tables},
        )
        verdict, results = run_all(ALL_MONITORS, ctx)
        return verdict, {c.name: c for r in results.values() for c in r.checks}, ctx, gid

    return _judge


@pytest.mark.parametrize("which", ["rules", "access_rules"])
@pytest.mark.parametrize(
    ("table", "others", "status"),
    [
        (rule("ventilation", "electrical_lv", 200.0), [TRAY], PASS),  # governs, and the tray is far enough away
        (rule("electrical_lv", "*", 200.0), [TRAY], PASS),
        (rule("ventilation", "*", 200.0), [TRAY], PASS),
        (rule("gas_main", "electrical_lv", 200.0), [TRAY, GAS], UNPROVABLE),  # governs two others
        (rule("ventilation", "gas_main", 200.0), [TRAY], UNPROVABLE),  # governs what is not there
        (rule("ventilation", "ventilation", 200.0), [TRAY], UNPROVABLE),  # there is no second duct
        (rule("ventilation", "electrical_lv", 200.0, axis="vertical"), [TRAY], UNPROVABLE),  # never applied
    ],
)
def test_a_rule_that_governs_nothing_here_was_not_satisfied(judge, which, table, others, status):
    verdict, checks, _, _ = judge([duct("A", 0.0), *others], (0.0, 100.0, 0.0), **{which: table})
    assert checks[CHECK[which]].status == status
    assert verdict == "conditional"
    if status == UNPROVABLE:
        assert "none of the 1" in checks[CHECK[which]].detail and "ventilation" in checks[CHECK[which]].detail


@pytest.mark.parametrize("which", ["rules", "access_rules"])
def test_a_rule_that_governs_is_still_held_to(judge, which):
    # The tray lies 500 mm from the duct. Moved 400 mm towards it, the duct is 100 mm away: too near for 200.
    tray = duct("T", 0.0, y=0.8, what="electric cable tray")
    table = {which: rule("ventilation", "electrical_lv", 200.0) + rule("gas_main", "electrical_lv", 5000.0)}
    _, checks, _, _ = judge([duct("A", 0.0), tray], (0.0, 400.0, 0.0), **table)
    assert checks[CHECK[which]].failed
    _, checks, _, _ = judge([duct("A", 0.0), tray], (0.0, 100.0, 0.0), **table)
    assert checks[CHECK[which]].status == PASS and "all 1 sourced" in checks[CHECK[which]].detail


def test_the_search_goes_as_far_as_the_rules_for_this_element(judge):
    # The five metres between a building and a gas main are no reason to look at them round a duct.
    tray, main = duct("T", 0.0, y=-0.5, what="electric cable tray"), duct("G", 0.0, y=4.0, what="gas main")
    rules = rule("gas_main", "building", 5000.0) + rule("ventilation", "electrical_lv", 300.0)
    _, _, ctx, gid = judge([duct("A", 0.0), main, tray], (0.0, 100.0, 0.0), rules=rules)
    element = ctx.element()
    assert reach_m(ctx, element) == pytest.approx(0.4)
    assert [e.global_id for e in in_reach(ctx, element)] == [gid["T"]]
