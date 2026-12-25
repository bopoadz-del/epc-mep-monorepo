"""A move is judged for all that is joined, and what cannot be known is said and not passed.

Three things a verdict used to leave out: the other pieces of a run, the pieces a move
pulls apart in a model that records no joints, and rules that were loaded but govern
nothing in the model.
"""
from __future__ import annotations

from pathlib import Path

import ifcopenshell
import ifcopenshell.guid
import pytest

from app.blocks import clearance_rules
from app.kit.engine import load_model
from app.kit.joints import joined_run
from app.monitors import ALL_MONITORS, FAIL, PASS, UNPROVABLE, MonitorContext, run_all
from app.monitors.geometry import in_reach, reach_m
from app.store.local import LocalModelStore
from tests.conftest import ALIASES
from tests.fixtures.build_fixtures import BoxSpec, build

SEGMENT = "IfcFlowSegment"


def duct(name: str, x: float, y: float = 0.0, z: float = 3.0, length: float = 1.0, what="ventilation duct") -> BoxSpec:
    """A piece along X, 300 mm square, that begins at ``x``."""
    return BoxSpec(f"{what} {name}", SEGMENT, x + length / 2, y, z, length, 0.3, 0.3)


#: Three ducts end to end.
RUN = [duct("A", 0.0), duct("B", 1.0), duct("C", 2.0)]


def rule(a: str, b: str, gap_mm: float, axis: str = "any"):
    source = {"doc": "spec", "clause": "1", "text_hash": "h"}
    raw = {"rule_id": f"{a}-{b}", "system_a": a, "system_b": b, "min_gap_mm": gap_mm, "axis": axis,
           "precedence": "project_spec", "source": source}
    return clearance_rules.load_rules([raw])


@pytest.fixture
def load(tmp_path):
    def _load(*specs: BoxSpec, joints: tuple[str, ...] = ()):
        """``joints``: pairs of names, such as "AB", that the file itself says are joined."""
        path = build(list(specs), tmp_path / f"{len(list(tmp_path.iterdir()))}.ifc")
        if joints:
            _record(path, joints)
        return Case(load_model(path, aliases_path=str(ALIASES)))

    return _load


def _record(path: Path, joints: tuple[str, ...]) -> None:
    file = ifcopenshell.open(str(path))
    segments = {s.Name[-1]: s for s in file.by_type(SEGMENT)}

    def port(name):
        made = file.create_entity("IfcDistributionPort", GlobalId=ifcopenshell.guid.new())
        file.create_entity("IfcRelConnectsPortToElement", GlobalId=ifcopenshell.guid.new(),
                           RelatingPort=made, RelatedElement=segments[name])
        return made

    for a, b in joints:
        file.create_entity("IfcRelConnectsPorts", GlobalId=ifcopenshell.guid.new(),
                           RelatingPort=port(a), RelatedPort=port(b))
    file.write(str(path))


class Case:
    """A model whose elements go by the last letter of their name."""

    def __init__(self, model):
        self.model = model
        self.gid = {e.name[-1]: e.global_id for e in model.elements}

    def judge(self, names: str, vector, **kw):
        """Move the elements named, the first being the one the move is for."""
        lead, *others = (self.gid.get(n, f"no-{n}") for n in names)
        fields = {
            "zone_gids": sorted(self.gid.values()), "buffer_gids": [], "neighbour_zone_gids": {}, "rules": [],
            **kw,
        }
        fields["neighbour_zone_gids"] = {
            zone: [self.gid[n] for n in held] for zone, held in fields["neighbour_zone_gids"].items()
        }
        if "partner" in fields:
            fields["partner_gid"] = self.gid[fields.pop("partner")]
        verdict, results = run_all(ALL_MONITORS, MonitorContext(
            model=kw.pop("model", None) or self.model, element_gid=lead, with_gids=tuple(others),
            vector_mm=vector, zone_key="z", **{k: v for k, v in fields.items() if k != "model"},
        ))
        return verdict, {c.name: c for r in results.values() for c in r.checks}, results

    def touched(self, check) -> set[str]:
        """The pairs a check names, as "BC": B is taken away from C."""
        name = {gid: n for n, gid in self.gid.items()}
        return {name[j["element"]] + name[j["touches"]] for j in check.data["possible_joints"]}


# -- a run is moved as one ----------------------------------------------------
@pytest.mark.parametrize(
    ("moved", "status"),
    [("A", FAIL), ("B", FAIL), ("AB", FAIL), ("BC", FAIL), ("ABC", PASS), ("CAB", PASS)],
)
def test_a_recorded_run_moves_together_or_not_at_all(load, moved, status):
    case = load(*RUN, joints=("AB", "BC"))
    verdict, checks, _ = case.judge(moved, (0.0, 0.0, 400.0))
    assert checks["still_connected"].status == status
    assert (verdict == "fail") is (status == FAIL)
    if status == FAIL:
        torn = {case.gid[n] for n in {"A": "B", "B": "AC", "AB": "C", "BC": "A"}[moved]}
        assert set(checks["still_connected"].data["partners"]) == torn


@pytest.mark.parametrize("moved", ["AF", "FA", "FFA"])
def test_a_run_with_a_drain_in_it_keeps_its_height(load, moved):
    case = load(duct("A", 0.0), duct("F", 1.0, what="vuilwater afvoer"))
    assert case.judge(moved, (0.0, 0.0, 10.0))[1]["fall_preserved"].status == FAIL
    assert case.judge(moved, (0.0, 500.0, 0.0))[1]["fall_preserved"].status == PASS


def test_what_a_run_ends_in_is_found_whichever_piece_meets_it(load):
    # A tray 500 mm above C. Raising A is harmless for A alone, and not for the run.
    case = load(*RUN, duct("T", 2.2, z=3.5, length=0.5, what="electric cable tray"))
    up = (0.0, 0.0, 400.0)
    alone, together = case.judge("A", up)[1], case.judge("ABC", up)[1]
    assert (alone["no_new_clash"].status, together["no_new_clash"].status) == (PASS, FAIL)
    (hit,) = together["no_new_clash"].data["introduced"]
    assert set(hit["clash_id"].split("::")) == {case.gid["C"], case.gid["T"]}
    # The pieces do not count as in each other's way, nor as something the move was checked against.
    clear = case.judge("ABC", (0.0, 0.0, -400.0))
    assert clear[1]["no_new_clash"].status == PASS
    assert clear[2]["geometry"].evidence["scope_elements"] == 1
    assert clear[2]["geometry"].evidence["moved_together"] == [case.gid[n] for n in "ABC"]
    assert "moved_together" not in case.judge("A", up)[2]["geometry"].evidence


def test_a_run_is_checked_against_the_zones_beside_it(load, tmp_path):
    store = LocalModelStore(tmp_path / "streams")
    stream = store.ensure_stream("mv", "test")
    case = load(*RUN, duct("T", 2.2, z=3.5, length=0.5, what="electric cable tray"))
    up, around = (0.0, 0.0, 400.0), {"next": "CT"}  # C is held by the zone beside, and goes along
    judged = [
        case.judge(moved, up, neighbour_zone_gids=around, store=store, stream=stream)[1] for moved in ("A", "ABC")
    ]
    assert [c["nothing_pushed_into_neighbour"].status for c in judged] == [PASS, FAIL]
    assert len(judged[1]["nothing_pushed_into_neighbour"].data["introduced"]) == 1
    # Lengthways every piece ends where the next one stood, and C has gone from there by then.
    along = case.judge("ABC", (900.0, 0.0, 0.0), neighbour_zone_gids=around, store=store, stream=stream)[1]
    assert along["nothing_pushed_into_neighbour"].status == PASS


@pytest.mark.parametrize("which", ["rules", "access_rules"])
def test_every_piece_of_a_run_is_held_to_the_rules(load, which):
    check = {"rules": "clearances_satisfied", "access_rules": "access_preserved"}[which]
    case = load(*RUN, duct("T", 2.2, z=3.8, length=0.5, what="electric cable tray"))
    table = {which: rule("ventilation", "electrical_lv", 200.0)}
    up = (0.0, 0.0, 400.0)  # leaves 100 mm between C and the tray
    assert case.judge("A", up, **table)[1][check].status == PASS
    assert case.judge("ABC", up, **table)[1][check].status == FAIL


def test_a_clash_inside_the_run_is_not_cleared_by_moving_the_run(load):
    case = load(duct("A", 0.0), duct("B", 0.5))
    assert case.judge("A", (0.0, 400.0, 0.0), partner="B")[1]["clash_cleared"].status == PASS
    assert case.judge("AB", (0.0, 400.0, 0.0), partner="B")[1]["clash_cleared"].status == FAIL


def test_a_run_that_an_accepted_move_put_into_itself_is_not_taken_along(load):
    # B was accepted into the place of A, and A came back to it. Moving both together changes
    # nothing between them, and in the file they were apart.
    case = load(duct("A", 0.0), duct("B", 5.0))
    standing = case.model.moved({case.gid["B"]: (-4500.0, 0.0, 0.0)})
    assert case.judge("AB", (0.0, 900.0, 0.0), model=standing)[1]["no_new_clash"].status == FAIL
    # What overlapped in the file already is not new.
    drawn = load(duct("A", 0.0), duct("B", 0.5))
    there = drawn.model.moved({drawn.gid[n]: (0.0, 10.0, 0.0) for n in "AB"})
    assert drawn.judge("AB", (0.0, 900.0, 0.0), model=there)[1]["no_new_clash"].status == PASS


def test_a_piece_that_is_not_in_the_model_stops_all_three_monitors(load):
    verdict, _, results = load(*RUN).judge("AX", (0.0, 0.0, 400.0))
    assert verdict == "fail"
    for result in results.values():
        assert [(c.name, c.status) for c in result.checks] == [("element_present", FAIL)]
        assert "no-X" in result.reason


# -- joints the model does not record -----------------------------------------
@pytest.mark.parametrize(("moved", "left"), [("A", {"AB"}), ("B", {"BA", "BC"}), ("AB", {"BC"})])
def test_what_a_move_pulls_apart_is_named_and_not_called_a_joint(load, moved, left):
    case = load(*RUN)
    verdict, checks, _ = case.judge(moved, (0.0, 0.0, 400.0))
    check = checks["still_connected"]
    assert (verdict, check.status) == ("conditional", UNPROVABLE)
    assert case.touched(check) == left
    for pair in left:
        assert f"ventilation duct {pair[1]} ({case.gid[pair[1]]})" in check.detail
    assert "does not say whether those are joints" in check.detail


def test_a_run_moved_whole_leaves_nothing_behind_and_is_still_not_proven(load):
    check = load(*RUN).judge("ABC", (0.0, 0.0, 400.0))[1]["still_connected"]
    assert check.status == UNPROVABLE
    assert "possible_joints" not in check.data and "left behind" in check.detail


def test_the_clash_a_move_is_for_is_told_from_the_pieces_beside_it(load):
    case = load(*RUN, duct("D", 0.5, y=0.2))
    check = case.judge("A", (0.0, -400.0, 0.0), partner="D")[1]["still_connected"]
    how = {j["name"][-1]: (j["overlaps"], j["is_the_clash"]) for j in check.data["possible_joints"]}
    assert how == {"B": (False, False), "D": (True, True)}
    assert f"({case.gid['D']}, overlapping, the clash this move is for)" in check.detail


@pytest.mark.parametrize(
    ("other", "is_named"),
    [
        (duct("B", 1.0009), True),  # nine tenths of a millimetre apart: within what a joint can bear
        (duct("B", 1.0011), False),
        # Corner to corner, 0.9 mm off both ways: the boxes are that near, the surfaces are not.
        (duct("B", 1.0009, y=0.3009), False),
        (duct("B", 1.0, what="electric cable tray"), False),  # another service
        (duct("B", 0.5, what="electric cable tray"), False),
    ],
)
def test_only_pieces_of_one_system_that_meet_may_be_joined(load, other, is_named):
    check = load(duct("A", 0.0), other).judge("A", (0.0, 0.0, 400.0))[1]["still_connected"]
    assert check.status == UNPROVABLE
    assert ("possible_joints" in check.data) is is_named


def test_joints_are_looked_for_where_the_file_has_them(load):
    case = load(duct("A", 0.0), duct("B", 1.0), duct("D", 1.0, y=5.0))
    up = (0.0, 0.0, 400.0)
    # D was moved beside A, and was never joined to it. B has gone up already, and A follows it.
    standing = case.model.moved({case.gid["B"]: up, case.gid["D"]: (0.0, -5000.0, 0.0)})
    check = case.judge("A", up, model=standing)[1]["still_connected"]
    assert "possible_joints" not in check.data, "the two are together again, and D was never joined"
    assert case.touched(case.judge("A", (0.0, 0.0, 800.0), model=standing)[1]["still_connected"]) == {"AB"}


def test_a_piece_the_model_forgot_to_connect_is_named_beside_recorded_joints(load):
    case = load(*RUN, joints=("AB",))
    check = case.judge("AB", (0.0, 0.0, 400.0))[1]["still_connected"]
    assert (check.status, case.touched(check)) == (UNPROVABLE, {"BC"})
    # And a recorded joint that breaks is a fact, whatever else touches.
    assert case.judge("B", (0.0, 0.0, 400.0))[1]["still_connected"].status == FAIL


def test_the_run_of_an_element_goes_on_to_its_ends_and_stops_at_other_services(load):
    case = load(*RUN, duct("T", 3.0, what="electric cable tray"), duct("D", 0.0, y=5.0), joints=("AB",))
    run = joined_run(case.model, case.gid["A"])
    assert run.gids == [case.gid[n] for n in "ABC"]
    assert run.by_contact == [(case.gid["B"], case.gid["C"])]  # A-B is in the file, B-C only looks it
    assert joined_run(case.model, case.gid["D"]).gids == [case.gid["D"]]


# -- rules that say nothing about an element ----------------------------------
TRAY = duct("T", 0.0, y=9.0, what="electric cable tray")
GAS = duct("G", 0.0, y=20.0, what="gas main")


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
def test_a_rule_that_governs_nothing_here_was_not_satisfied(load, which, table, others, status):
    name = {"rules": "clearances_satisfied", "access_rules": "access_preserved"}[which]
    verdict, checks, _ = load(duct("A", 0.0), *others).judge("A", (0.0, 100.0, 0.0), **{which: table})
    assert checks[name].status == status
    assert verdict == "conditional"
    if status == UNPROVABLE:
        assert "none of the 1" in checks[name].detail and "ventilation" in checks[name].detail


@pytest.mark.parametrize("which", ["rules", "access_rules"])
def test_one_piece_that_no_rule_governs_leaves_the_run_unproven(load, which):
    name = {"rules": "clearances_satisfied", "access_rules": "access_preserved"}[which]
    case = load(duct("A", 0.0), duct("P", 1.0, what="gas main"), TRAY)
    table = {which: rule("gas_main", "electrical_lv", 200.0)}
    assert case.judge("P", (0.0, 100.0, 0.0), **table)[1][name].status == PASS
    check = case.judge("PA", (0.0, 100.0, 0.0), **table)[1][name]
    assert check.status == UNPROVABLE and "governs ventilation against" in check.detail


def test_the_search_goes_as_far_as_the_rules_for_this_element(load):
    # The five metres between a building and a gas main are no reason to look at them round a duct.
    tray, main = duct("T", 0.0, y=-0.5, what="electric cable tray"), duct("G", 0.0, y=4.0, what="gas main")
    case = load(duct("A", 0.0), main, tray)
    rules = rule("gas_main", "building", 5000.0) + rule("ventilation", "electrical_lv", 300.0)
    ctx = MonitorContext(
        model=case.model, element_gid=case.gid["A"], vector_mm=(0.0, 100.0, 0.0), zone_key="z",
        zone_gids=[], buffer_gids=[], neighbour_zone_gids={}, rules=rules,
    )
    element = ctx.element()
    assert reach_m(ctx, element) == pytest.approx(0.4)
    assert [e.global_id for e in in_reach(ctx, element)] == [case.gid["T"]]
