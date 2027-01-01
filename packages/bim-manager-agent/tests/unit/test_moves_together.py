"""Accepted moves are made together, so together they have to be right.

The rooms are cut down from random ones in which moves that were each clear of
the drawing ended in each other, or in which a second move undid the first.
"""
from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path

import ifcopenshell
import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import review_package
from app.agents.coordinator import Coordinator, load_project_rules
from app.kit.engine import NO_MOVE_MM, full_pass, load_model
from app.ledger import history
from app.models import Clash, Proposal, Zone
from app.pipeline import run_pipeline
from app.store.local import LocalModelStore
from tests.conftest import ALIASES, make_model_version
from tests.fixtures.build_fixtures import BoxSpec, build

SEGMENT = "IfcFlowSegment"
#: Two ducts, each moved out of its own clash into the same free place.
SAME_PLACE = [
    BoxSpec("ventilation duct D-0", SEGMENT, 0.06, 1.65, 2.57, 0.52, 1.7, 0.3),
    BoxSpec("ventilation duct D-1", SEGMENT, 0.52, 0.32, 2.53, 0.37, 2.2, 0.31),
    BoxSpec("ventilation duct D-3", SEGMENT, 0.75, 0.74, 2.57, 0.55, 2.5, 0.27),
    BoxSpec("vuilwater afvoer F-4", SEGMENT, 0.94, 2.3, 2.52, 3.3, 0.1, 0.13),
    BoxSpec("gas main G-7", SEGMENT, 0.96, 1.68, 2.94, 3.4, 0.06, 0.07),
]
#: One duct with two clashes, raised for both of them and so into the slab.
TWICE_UP = [
    BoxSpec("ventilation duct D-1", SEGMENT, 2.42, 1.08, 2.78, 0.38, 2.3, 0.37),
    BoxSpec("ventilation duct D-4", SEGMENT, 2.59, 2.24, 2.69, 0.47, 2.4, 0.33),
    BoxSpec("vuilwater afvoer F-5", SEGMENT, 1.5, 0.31, 2.89, 3.5, 0.15, 0.12),
    BoxSpec("concrete slab SL", "IfcSlab", 0, 0, 3.6, 7.0, 7, 0.2),
]
#: One duct with two clashes, moved to and fro and so still in both.
TO_AND_FRO = [
    BoxSpec("ventilation duct D-0", SEGMENT, 2.56, 0.75, 2.53, 3.5, 0.41, 0.23),
    BoxSpec("electric cable tray T-1", SEGMENT, 2.58, 1.53, 2.62, 0.4, 3.5, 0.1),
    BoxSpec("electric cable tray T-3", SEGMENT, 0.98, 0.41, 2.71, 0.31, 1.6, 0.1),
]
#: Nothing solves the duct in the slab in its turn, and the move for its other clash does.
SOLVED_LATER = [
    BoxSpec("ventilation duct D-4", SEGMENT, 2.55, 2.55, 2.7, 2.45, 0.45, 0.4),
    BoxSpec("ventilation duct D-5", SEGMENT, 2.45, 1.55, 2.65, 0.55, 2.5, 0.2),
    BoxSpec("concrete slab SL", "IfcSlab", 0, 0, 3.0, 12.0, 7, 0.2),
]
#: The same between two zones: one move proposed for a shared clash that is gone when it is decided.
SHARED_AND_GONE = [
    BoxSpec("ventilation duct D-4", SEGMENT, 5.2, 2.6, 2.95, 1.95, 0.45, 0.35),
    BoxSpec("vuilwater afvoer F-5", SEGMENT, 6.1, 1.9, 3.0, 0.2, 3.65, 0.2),
    BoxSpec("concrete slab SL", "IfcSlab", 0, 0, 3.0, 12.0, 7, 0.2),
]
#: Three ducts in a row, each with a tray in it. Two metres on is where the next one stands.
IN_A_ROW = [
    BoxSpec("ventilation duct D-A", SEGMENT, 0.45, 0.25, 2.6, 0.9, 0.5, 0.3),
    BoxSpec("electric cable tray T-a", SEGMENT, -0.175, 0.15, 2.7, 0.45, 0.1, 0.1),
    BoxSpec("ventilation duct D-B", SEGMENT, 0.6, 2.25, 2.6, 0.8, 0.5, 0.3),
    BoxSpec("electric cable tray T-b", SEGMENT, 1.175, 2.15, 2.7, 0.45, 0.1, 0.1),
    BoxSpec("ventilation duct D-C", SEGMENT, 0.5, 4.25, 2.6, 0.7, 0.5, 0.3),
    BoxSpec("electric cable tray T-c", SEGMENT, -0.035, 4.15, 2.7, 0.45, 0.1, 0.1),
]
ROOMS = {
    "same place": SAME_PLACE,
    "twice up": TWICE_UP,
    "to and fro": TO_AND_FRO,
    "solved later": SOLVED_LATER,
    "shared and gone": SHARED_AND_GONE,
}


def across(boxes: list[BoxSpec], x: float = 4.5) -> list[BoxSpec]:
    """The same room, put over the line between two zones."""
    return [replace(b, x=b.x + x) for b in boxes]


@pytest.fixture
def run(db, project, settings, store, tmp_path, monkeypatch):
    """Run a room, and hand back what is needed to look at it as it stands."""

    def start(boxes, max_elements=40):
        from app.config import get_settings

        monkeypatch.setenv("MEPJ_MAX_ELEMENTS_PER_ZONE", str(max_elements))
        get_settings.cache_clear()
        settings.max_elements_per_zone = max_elements
        mv = make_model_version(db, project, build(boxes, tmp_path / "room.ifc"))
        run_pipeline(db, mv, store=store, top_n=50, settings=settings)
        return Room(db, mv, store, settings)

    return start


class Room:
    def __init__(self, db, mv, store, settings):
        self.db, self.mv, self.store, self.settings = db, mv, store, settings
        self.model = load_model(mv.ifc_path, aliases_path=str(ALIASES))
        self.rules = load_project_rules()

    def coordinator(self) -> Coordinator:
        """A new one, so that it reads the branches and not what it remembers of them."""
        return Coordinator(self.db, settings=self.settings, store=self.store)

    def clashes(self) -> list[Clash]:
        self.db.flush()
        return self.db.query(Clash).filter_by(model_version_id=self.mv.id).order_by(Clash.clash_key).all()

    def accepted(self) -> list[tuple[Clash, Proposal]]:
        found = ((c, self.coordinator().accepted_proposal(c)) for c in self.clashes())
        return [(c, p) for c, p in found if p is not None]

    def zone(self, clash: Clash) -> Zone:
        return self.db.get(Zone, clash.zone_id)

    def name(self, gid: str) -> str:
        return self.model.element(gid).name

    def between(self, a: str, b: str) -> Clash:
        (clash,) = [c for c in self.clashes() if {self.name(c.a_gid)[-3:], self.name(c.b_gid)[-3:]} == {a, b}]
        return clash

    def _active(self, model) -> set[frozenset[str]]:
        findings = full_pass(model, self.rules)["findings"]
        return {frozenset((f.element_a, f.element_b)) for f in findings if f.kind in ("clash", "clearance")}

    def hold(self) -> None:
        """The building with every accepted move made: nothing new in it, and what was solved is gone."""
        asked: dict[str, list[float]] = {}
        for _, p in self.accepted():
            before = asked.get(p.element_gid, [0, 0, 0])
            asked[p.element_gid] = [a + b for a, b in zip(before, p.move_vector, strict=True)]
        standing = self.coordinator().standing(self.model, self.mv)
        for gid in {*asked, *standing.moves}:
            on_the_branches = standing.moves.get(gid, (0.0, 0.0, 0.0))
            assert asked.get(gid, [0, 0, 0]) == pytest.approx(on_the_branches, abs=NO_MOVE_MM), self.name(gid)

        for clash, p in self.accepted():
            judged = p.monitor_geometry["evidence"]["vector_mm"]
            assert judged == pytest.approx(list(p.move_vector)), f"{clash.clash_key} has the evidence of another move"

        active = self._active(standing)
        assert active <= self._active(self.model), "accepted moves run into each other"
        assert not active & {frozenset((c.a_gid, c.b_gid)) for c, _ in self.accepted()}, "a solved clash is still there"

    def review(self, client, zone: Zone, decision: str, **body) -> dict:
        self.db.commit()
        answer = client.post(f"/zones/{zone.id}/review", json={"decision": decision, "reviewer": "r", **body})
        assert answer.status_code == 200, answer.text
        return answer.json()

    def package(self, zone: Zone) -> Path:
        return Path(self.settings.artifacts_dir) / "review" / zone.id

    def change_set(self, zone: Zone) -> dict[str, dict]:
        text = (self.package(zone) / "change_set.json").read_text(encoding="utf-8")
        return {e["clash_id"]: e for e in json.loads(text)["entries"]}

    def moves(self) -> dict[str, tuple[float, float, float]]:
        """Where the branches have each element, by the end of its name."""
        return {self.name(g)[-3:]: v for g, v in self.coordinator().standing(self.model, self.mv).moves.items()}

    def edit(self, client, *moves: tuple[Clash, list[float]]) -> list[dict]:
        """Ask for these moves of these clashes, in one review, whatever stands for them now."""
        look = self.coordinator()
        edits = [{"proposal_id": look._latest_proposal(c.id).id, "move_vector": v} for c, v in moves]
        return self.review(client, self.zone(moves[0][0]), "edit", edits=edits)["re_monitored"]


@pytest.mark.parametrize("x", [0.0, 3.43, 4.5, 5.1])  # in one zone, and cut in two at three places
@pytest.mark.parametrize("room", ROOMS)
def test_the_accepted_moves_of_a_run_hold_when_they_are_all_made(run, room, x):
    here = run(across(ROOMS[room], x), 1)
    here.hold()
    assert here.accepted()


def test_a_clash_that_another_move_clears_gets_no_move_of_its_own(run):
    here = run(TO_AND_FRO)
    first, second = sorted(here.accepted(), key=lambda cp: not any(cp[1].move_vector))
    assert any(first[1].move_vector) and first[1].element_gid == second[1].element_gid
    assert (second[1].move_type, second[1].move_vector) == ("none", [0.0, 0.0, 0.0])
    assert second[0].state == first[0].state == "verified_conditional"
    assert second[1].monitor_geometry["checks"][0]["name"] == "clash_cleared"
    head = here.store.branch_head(here.mv.speckle_stream, here.zone(first[0]).zone_key)
    assert head.commit_count == 1


def test_a_shared_clash_that_another_move_clears_gets_none_either(run):
    here = run(across(TO_AND_FRO), max_elements=1)
    assert {c.owner: any(p.move_vector) for c, p in here.accepted()} == {"zone": True, "coordinator": False}


def test_a_move_is_put_on_the_branch_of_the_zone_that_holds_the_element(run):
    here = run(across(TO_AND_FRO), max_elements=1)
    moved = 0
    for zone in here.db.query(Zone).filter_by(model_version_id=here.mv.id):
        head = here.store.branch_head(here.mv.speckle_stream, zone.zone_key)
        assert set(head.offsets) <= set(zone.element_gids)
        moved += len(head.offsets)
    assert moved


@pytest.mark.parametrize("x", [0.0, 4.5])
def test_when_a_move_is_edited_away_what_rested_on_it_is_reopened(run, client, x):
    here = run(across(TO_AND_FRO, x), 1)
    (moving, move), (resting, _) = sorted(here.accepted(), key=lambda cp: not any(cp[1].move_vector))
    edits = [{"proposal_id": move.id, "move_vector": [0, 0, 5]}]
    judged, reopened = here.review(client, here.zone(moving), "edit", edits=edits)["re_monitored"]
    assert (judged["clash_key"], judged["verdict"]) == (moving.clash_key, "fail")
    assert (reopened["clash_key"], reopened["reopened"]) == (resting.clash_key, True)
    assert "clash_cleared" in reopened["objections"][0]
    assert (moving.state, resting.state) == ("escalated", "proposed")
    assert history(here.db, "clash", resting.id)[-1].payload["trigger"]["element"] == move.element_gid
    assert here.accepted() == []
    here.hold()
    for clash in (moving, resting):
        entry = here.change_set(here.zone(clash))[clash.clash_key]
        assert (entry["status"], entry["verification"]) == ("rejected", "none")


def test_an_edit_replaces_the_move_it_is_for(run, client):
    here = run(TO_AND_FRO)
    move = next(p for _, p in here.accepted() if any(p.move_vector))
    clash = here.db.get(Clash, move.clash_id)
    # Two for one clash: the last one counts.
    edits = [{"proposal_id": move.id, "move_vector": [0, 0, z]} for z in (900, 700)]
    answer = here.review(client, here.zone(clash), "edit", edits=edits)
    assert [r["passed"] or r["verdict"] == "conditional" for r in answer["re_monitored"]] == [True, True]
    assert here.coordinator().standing(here.model, here.mv).moves == {move.element_gid: (0.0, 0.0, 700.0)}
    assert here.change_set(here.zone(clash))[clash.clash_key]["move_vector_mm"] == [0.0, 0.0, 700.0]
    here.hold()


def test_an_edit_into_the_place_another_move_took_is_refused(run, client):
    here = run(SAME_PLACE)
    moved = {p.element_gid: (c, p) for c, p in here.accepted() if any(p.move_vector)}
    assert len(moved) >= 2
    (gid, (clash, move)), (other, _) = list(moved.items())[:2]
    standing = here.coordinator().standing(here.model, here.mv)
    onto = [(b - a) * 1000 for a, b in zip(here.model.element(gid).bbox, standing.element(other).bbox, strict=True)][:3]
    edits = [{"proposal_id": move.id, "move_vector": onto}]
    judged = here.review(client, here.zone(clash), "edit", edits=edits)["re_monitored"][0]
    assert judged["verdict"] == "fail" and "no_new_clash" in " ".join(judged["objections"])
    here.hold()


def test_a_rejected_zone_leaves_no_moves_behind(run, client):
    here = run(TO_AND_FRO, max_elements=1)
    (moving, _), (resting, _) = sorted(here.accepted(), key=lambda cp: not any(cp[1].move_vector))
    here.review(client, here.zone(moving), "reject")
    assert here.coordinator().standing(here.model, here.mv).moves == {}
    assert moving.state == "open" and resting.state in ("open", "proposed")
    assert here.change_set(here.zone(moving))[moving.clash_key]["verification"] == "none"
    here.hold()


def test_a_move_in_another_zone_that_rested_on_a_rejected_one_is_reopened_there(run, client):
    # The other way round in the file, so that the shared clash is listed under the zone of duct D-4.
    here = run(across(TWICE_UP, 3.43)[::-1], max_elements=1)
    (moving, _), (resting, _) = sorted(here.accepted(), key=lambda cp: not any(cp[1].move_vector))
    near, far = here.zone(moving), here.zone(resting)
    assert near.id != far.id and here.change_set(far)[resting.clash_key]["verification"] == "conditional"
    answer = here.review(client, near, "reject")
    assert [(r["zone_id"], r["clash_key"], r["reopened"]) for r in answer["re_monitored"]] == [
        (far.id, resting.clash_key, True)
    ]
    assert (resting.state, far.status) == ("proposed", "queued")
    assert here.change_set(far)[resting.clash_key]["verification"] == "none"
    here.hold()


def test_a_merged_move_that_no_longer_holds_is_reported_and_left(run, client):
    here = run(TO_AND_FRO)
    (moving, move), (resting, _) = sorted(here.accepted(), key=lambda cp: not any(cp[1].move_vector))
    zone, vector = here.zone(moving), list(move.move_vector)
    resting.state = "merged"
    (answer,) = here.review(client, zone, "reject")["re_monitored"]
    assert (answer["clash_key"], answer["verdict"], answer["reopened"]) == (resting.clash_key, "fail", False)
    assert resting.state == "merged"
    assert history(here.db, "clash", resting.id)[-1].payload["no_longer_holds"] is True
    # It is what gets built from, so it has to say so itself.
    entry = here.change_set(zone)[resting.clash_key]
    assert (entry["status"], entry["verification"]) == ("no_longer_holds", "no_longer_holds")
    assert "clash_cleared" in entry["objections"][0]

    judged, again = here.edit(client, (moving, vector))
    assert judged["verdict"] == "conditional"
    assert (again["clash_key"], again["verdict"], again["objections"]) == (resting.clash_key, "conditional", [])
    assert history(here.db, "clash", resting.id)[-1].payload["no_longer_holds"] is False
    assert here.change_set(zone)[resting.clash_key]["verification"] == "conditional"
    here.hold()


# --- clashes that a later move solves ----------------------------------------


def test_an_escalated_clash_that_a_later_move_clears_is_not_left_escalated(run):
    here = run(SOLVED_LATER)
    clash = here.between("D-4", " SL")
    proposal = here.coordinator().accepted_proposal(clash)
    assert [e.to_state for e in history(here.db, "clash", clash.id)] == ["open", "escalated", "verified_conditional"]
    assert (proposal.move_type, proposal.move_vector) == ("none", [0.0, 0.0, 0.0])
    assert proposal.unprovable_checks and here.change_set(here.zone(clash))[clash.clash_key]["verification"] == (
        "conditional"
    )
    here.hold()


def test_an_escalated_clash_that_an_edit_clears_is_said_to_be_gone(run, client):
    here = run(SOLVED_LATER)
    slab, duct = here.between("D-4", " SL"), here.between("D-4", "D-5")
    vector = list(here.coordinator().accepted_proposal(duct).move_vector)
    zone = here.zone(slab)
    here.review(client, zone, "reject")
    judged, gone = here.edit(client, (duct, [0, 0, 5]))[0], here.edit(client, (slab, [0, 0, 5]))[0]
    assert (judged["verdict"], gone["verdict"], slab.state) == ("fail", "fail", "escalated")
    judged, gone = here.edit(client, (duct, vector))
    assert judged["verdict"] == "conditional"
    assert (gone["clash_key"], gone["cleared_by_other_moves"], gone["reopened"]) == (slab.clash_key, True, False)
    assert slab.state == "verified_conditional" and gone["unprovable_checks"]
    here.hold()


def test_two_elements_of_one_global_id_are_left_to_the_engineer(db, project, settings, store, client, tmp_path):
    path = build(TO_AND_FRO, tmp_path / "copied.ifc")
    file = ifcopenshell.open(str(path))
    duct, tray = file.by_type(SEGMENT)[:2]
    tray.GlobalId = duct.GlobalId
    file.write(str(path))
    mv = make_model_version(db, project, path)
    run_pipeline(db, mv, store=store, top_n=50, settings=settings)
    here = Room(db, mv, store, settings)
    (clash,) = [c for c in here.clashes() if c.a_gid == c.b_gid]
    assert clash.state == "escalated"
    told = history(db, "clash", clash.id)[-1].payload["alternatives"]
    assert "same GlobalId" in told[0]["reason"]
    db.commit()
    edits = [{"proposal_id": here.coordinator()._latest_proposal(clash.id).id, "move_vector": [0, 0, 500]}]
    body = {"decision": "edit", "reviewer": "r", "edits": edits}
    refused = client.post(f"/zones/{clash.zone_id}/review", json=body)
    assert refused.status_code == 400 and "same GlobalId" in refused.json()["message"]


# --- moves that rest on moves ------------------------------------------------


@pytest.fixture(params=["ABC", "BAC"])
def in_a_row(run, client, request):
    """Every duct of the row moved to where the next one stood, and the clashes from the first to the last.

    Clashes are gone through in the order of their keys, which come from the names. With the first two
    names changed over, the first move is looked at before the one it rests on, and not after it.
    """
    changed_over = dict(zip("ABCabc", request.param + request.param.lower(), strict=True))
    here = run([replace(b, name=b.name[:-1] + changed_over[b.name[-1]]) for b in IN_A_ROW])
    row = [here.between(f"D-{k}", f"T-{k.lower()}") for k in request.param]
    answers = here.edit(client, *((clash, [0, 2000, 0]) for clash in row))
    # The first two can only be made once the one after them has gone, and are judged again when it has.
    assert [a["verdict"] for a in answers] == ["conditional"] * 3
    assert here.moves() == {f"D-{k}": (0.0, 2000.0, 0.0) for k in "ABC"}
    here.hold()
    return here, row


def test_moves_are_reopened_until_nothing_rests_on_one_that_is_gone(in_a_row, client):
    here, (first, second, last) = in_a_row
    # The last duct stays where it was drawn: the one before it cannot be there, nor then the one before that.
    judged, *others = here.edit(client, (last, [0, 0, 0]))
    assert judged["verdict"] == "fail"
    assert [(r["clash_key"], r["reopened"]) for r in others] == [(second.clash_key, True), (first.clash_key, True)]
    assert here.moves() == {}
    here.hold()


def test_a_move_beside_a_place_that_is_taken_again_is_judged_by_the_rule_between_them(run, client):
    # The tray goes to 200 mm from where the gas main was drawn. The rule asks for more than that.
    here = run(
        [
            BoxSpec("gas main G-1", SEGMENT, 1.5, 0.05, 2.6, 3.0, 0.1, 0.1),
            BoxSpec("ventilation duct D-g", SEGMENT, 3.05, 0.05, 2.55, 0.5, 0.5, 0.3),
            BoxSpec("electric cable tray T-1", SEGMENT, 1.0, 3.1, 2.6, 2.0, 0.2, 0.1),
            BoxSpec("ventilation duct D-t", SEGMENT, 2.05, 3.15, 2.55, 0.5, 0.5, 0.3),
        ]
    )
    gas, tray = here.between("G-1", "D-g"), here.between("T-1", "D-t")
    for clash, name, vector in ((gas, "G-1", (0.0, -3000.0, 0.0)), (tray, "T-1", (0.0, -2700.0, 0.0))):
        proposal = here.coordinator()._latest_proposal(clash.id)
        if any(proposal.move_vector) and clash.state.startswith("verified"):
            here.coordinator().take_back(here.mv, clash, proposal, "for the test")
        gid = next(e.global_id for e in here.model.elements if e.name.endswith(name))
        proposal.element_gid, proposal.move_vector, proposal.verdict = gid, list(vector), "verified_conditional"
        proposal.monitor_geometry = {"evidence": {"vector_mm": list(vector)}}
        clash.state = "verified_conditional"
        here.coordinator().commit_move(here.mv, gid, vector, "for the test", {})
    here.hold()
    answer = here.edit(client, (gas, [0, 0, 0]))
    assert [(r["clash_key"], r.get("reopened")) for r in answer[1:]] == [(tray.clash_key, True)]
    assert "no_new_clash" in " ".join(answer[1]["objections"])
    here.hold()


def test_an_edit_that_leaves_an_element_where_another_was_moved_to_is_refused(in_a_row, client):
    # The second duct is taken back to where it was drawn, and the first stands there by now. A small
    # step out of its tray is no new collision for the building as it is, but it is one for the file.
    here, (_, second, _) = in_a_row
    (judged, *_) = here.edit(client, (second, [-100, 0, 0]))
    assert judged["verdict"] == "fail"
    assert [o.split(":")[1].strip() for o in judged["objections"] if o.startswith("geometry")] == ["no_new_clash"]
    here.hold()


def test_a_move_is_held_to_an_access_rule_beyond_the_buffer(run):
    from app.agents.coordinator import load_access_rules

    here = run(
        [
            BoxSpec("ventilation duct D-1", SEGMENT, 1, 1, 2.6, 1.0, 0.4, 0.3),
            BoxSpec("electric cable tray T-1", SEGMENT, 1.4, 0.5, 2.6, 0.3, 1.5, 0.1),
            BoxSpec("electric cable tray T-9", SEGMENT, 11.0, 1, 2.6, 0.5, 0.4, 0.3),
        ],
        max_elements=1,
    )
    rules = json.loads((ALIASES.parent / "access_rules.json").read_text(encoding="utf-8"))
    path = Path(here.settings.artifacts_dir) / "access.json"
    path.write_text(json.dumps([{**r, "applies_to": "access"} for r in rules]), encoding="utf-8")
    access, look, clash = load_access_rules(path), here.coordinator(), here.between("D-1", "T-1")
    duct = next(e.global_id for e in here.model.elements if e.name.endswith("D-1"))
    plan = next(p for p in look._plans_for(here.mv.id) if duct in p.element_gids)
    for x, held in ((8900.0, "fail"), (6000.0, "pass")):  # to 100 mm from tray T-9, and to three metres
        _, results = look.judge_move(
            here.mv, plan, clash, duct, (x, 0.0, 0.0), here.model, here.rules, access, 2.0
        )
        assert {c.name: c.status for c in results["integrity"].checks}["access_preserved"] == held


# --- a review is made whole or not at all ------------------------------------


@pytest.fixture
def served(client):
    """The service as it runs: a database session for every request."""
    from app.db import get_db
    from app.main import app

    app.dependency_overrides.pop(get_db)
    return client


def _post(client, zone_id: str, **body) -> tuple[int, dict]:
    answer = client.post(f"/zones/{zone_id}/review", json={"reviewer": "r", **body})
    return answer.status_code, answer.json()


def _written(here: Room, zone: Zone) -> dict[str, str]:
    """The change set and what the branches hold, as they are on the disk."""
    return {
        "moves": json.dumps(here.moves(), sort_keys=True),
        **{f.name: f.read_bytes().hex() for f in sorted(here.package(zone).iterdir())},
    }


@pytest.fixture
def two_clashes(run):
    """A duct in two trays, one move for the both of them, and the bodies of a rejection and an edit."""
    here = run(TO_AND_FRO)
    (moving, move), _ = sorted(here.accepted(), key=lambda cp: not any(cp[1].move_vector))
    here.db.commit()
    edits = [{"proposal_id": move.id, "move_vector": [0, 0, 700]}]
    asked = {"reject": {"decision": "reject"}, "edit": {"decision": "edit", "edits": edits}}
    after = {"reject": {}, "edit": {here.name(move.element_gid)[-3:]: (0.0, 0.0, 700.0)}}
    return here, here.zone(moving), asked, after


@pytest.mark.parametrize("decision", ["reject", "edit"])
def test_a_review_that_is_sent_twice_at_once_is_made_once(two_clashes, served, decision):
    here, zone, asked, after = two_clashes
    answers: list[tuple[int, dict]] = []
    sent = [
        threading.Thread(target=lambda: answers.append(_post(served, zone.id, **asked[decision]))) for _ in range(3)
    ]
    for thread in sent:
        thread.start()
    for thread in sent:
        thread.join()
    assert [status for status, _ in answers] == [200, 200, 200]
    here.db.expire_all()
    assert here.moves() == after[decision]
    here.hold()


@pytest.mark.parametrize("fails", ["store", "change set", "commit"])
@pytest.mark.parametrize("decision", ["reject", "edit"])
def test_a_review_that_fails_changes_nothing_and_can_be_sent_again(
    two_clashes, served, monkeypatch, decision, fails
):
    here, zone, asked, after = two_clashes
    before = _written(here, zone)
    full = OSError("No space left on device")
    calls = {"n": 0}

    def once(real, error, at=1):
        def call(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == at:
                raise error
            return real(*args, **kwargs)

        return call

    with monkeypatch.context() as broken:
        if fails == "store":  # an edit makes two commits, and it is the second that fails
            broken.setattr(LocalModelStore, "commit", once(LocalModelStore.commit, full, at=1 + (decision == "edit")))
        elif fails == "change set":
            broken.setattr(review_package, "annotate_bcf", once(review_package.annotate_bcf, full))
        else:
            locked = OperationalError("COMMIT", {}, Exception("database is locked"))
            broken.setattr(Session, "commit", once(Session.commit, locked))
        if fails == "commit":
            status, answer = _post(served, zone.id, **asked[decision])
            assert (status, answer["code"]) == (503, "dependency_unavailable")
        else:
            with pytest.raises(OSError, match="No space left"):
                _post(served, zone.id, **asked[decision])
    assert calls["n"]
    here.db.expire_all()
    assert _written(here, zone) == before
    assert len(here.accepted()) == 2
    here.hold()

    assert _post(served, zone.id, **asked[decision])[0] == 200
    here.db.expire_all()
    assert here.moves() == after[decision]
    here.hold()


def test_a_review_while_the_database_is_held_says_to_send_it_again(two_clashes, served):
    from sqlalchemy import text

    from app.db import get_engine

    here, zone, asked, after = two_clashes
    before = _written(here, zone)
    with get_engine().connect() as other:  # as an upload does, for as long as its run takes
        other.execute(text("UPDATE project SET name = name"))
        status, answer = _post(served, zone.id, **asked["reject"])
        assert (status, answer["code"]) == (503, "dependency_unavailable") and "again" in answer["message"]
    assert _written(here, zone) == before
    assert _post(served, zone.id, **asked["reject"])[0] == 200
    here.db.expire_all()
    assert here.moves() == after["reject"]


def test_a_version_whose_branches_are_not_its_accepted_moves_is_not_judged_on_them(two_clashes, client):
    here, zone, asked, _ = two_clashes
    gid = zone.element_gids[0]
    # What an earlier release left when an edit was made: the ledger has it, the branch has not.
    here.store.commit(here.mv.speckle_stream, zone.zone_key, gid, (0.0, 0.0, 40.0), "stray")
    before = _written(here, zone)
    for body in asked.values():
        status, answer = _post(client, zone.id, **body)
        assert (status, answer["code"]) == (409, "conflict")
        assert "Upload the model again" in answer["message"] and answer["detail"]["elements"] == [gid]
    assert _written(here, zone) == before


def test_a_review_without_its_ifc_file_says_so(two_clashes, client):
    here, zone, asked, _ = two_clashes
    Path(here.mv.ifc_path).unlink()
    for body in asked.values():
        status, answer = _post(client, zone.id, **body)
        assert (status, answer["code"]) == (409, "conflict") and "upload the model again" in answer["message"]


@pytest.mark.parametrize("number", ["NaN", "1e999", "-1e999", "1e308", "1000001"])
def test_an_edit_by_what_is_not_a_length_is_refused(two_clashes, client, number):
    here, zone, asked, _ = two_clashes
    before = _written(here, zone)
    # Only the vector: the proposal's id is random and can hold the same digits.
    sent = json.dumps({"reviewer": "r", **asked["edit"]})
    body = sent.replace('"move_vector": [0, 0, 700]', f'"move_vector": [0, 0, {number}]')
    assert body != sent
    answer = client.post(f"/zones/{zone.id}/review", content=body, headers={"Content-Type": "application/json"})
    assert (answer.status_code, answer.json()["code"]) == (400, "bad_request")
    assert _written(here, zone) == before


def test_a_zone_rejected_after_a_later_version_was_compared_keeps_no_move(two_clashes, client):
    here, zone, asked, _ = two_clashes
    clashes = here.clashes()
    for clash, state in zip(clashes, ("resolved", "regressed"), strict=True):
        clash.state = state
    here.db.commit()
    assert _post(client, zone.id, **asked["reject"])[0] == 200
    assert here.moves() == {} and here.accepted() == []
    assert [c.state for c in clashes] == ["resolved", "regressed"]
    assert {e["verification"] for e in here.change_set(zone).values()} == {"none"}


def test_a_model_with_a_move_taken_back_is_the_model_that_was_loaded(run):
    here = run(TO_AND_FRO)
    gid = here.model.elements[0].global_id
    there = here.model.moved({gid: (100.1, 0.2, 0.3)})
    assert there.moves == {gid: (100.1, 0.2, 0.3)} and there.element(gid).bbox != here.model.element(gid).bbox
    back = there.moved({gid: (-100.1, -0.2, -0.3)})
    assert back.moves == {} and back.element(gid) is here.model.element(gid)
    assert there.as_loaded().element(gid) is here.model.element(gid)
    assert here.model.moved({gid: (0.0, 0.0, 0.0)}) is here.model
