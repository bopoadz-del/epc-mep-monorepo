"""Boundary arbitration: both zones, or no commit.

These use a deliberate stand-in monitor. That is not a shortcut around the real
ones -- the real monitors are exercised end to end in the acceptance suite. What
is under test here is the *aggregation*: whether the coordinator commits on one
pass or insists on two. To test that, one zone has to say no while the other says
yes, and the cleanest way to arrange a disagreement is to have a monitor that
disagrees.
"""
from __future__ import annotations

import json

import pytest

from app.agents.coordinator import Coordinator, load_project_rules
from app.kit.engine import load_model
from app.ledger import history
from app.models import Clash, Proposal, Zone
from app.monitors import Monitor, MonitorResult
from app.monitors.base import FAIL, PASS, Check
from app.monitors.integrity import IntegrityMonitor
from app.pipeline import run_pipeline
from tests.conftest import ALIASES, GENERATED, make_model_version


class AlwaysPasses(Monitor):
    name = "geometry"

    def run(self, ctx):
        return MonitorResult.from_checks(self.name, [Check("ok", PASS, "fine")])


class PassesExceptInOneZone(Monitor):
    """Objects only when asked about a named zone."""

    name = "boundary"

    def __init__(self, objecting_zone: str):
        self.objecting_zone = objecting_zone

    def run(self, ctx):
        if ctx.zone_key == self.objecting_zone:
            return MonitorResult.from_checks(
                self.name, [Check("neighbour", FAIL, f"not acceptable in {ctx.zone_key}")]
            )
        return MonitorResult.from_checks(self.name, [Check("neighbour", PASS, "fine")])


class Integrity(Monitor):
    name = "integrity"

    def run(self, ctx):
        return MonitorResult.from_checks(self.name, [Check("ok", PASS, "fine")])


@pytest.fixture
def boundary_clash(db, project, settings, store):
    """A model version whose clash genuinely spans two zones."""
    # One element per zone, or the two adjacent cells merge into a single zone
    # and there is no boundary left to arbitrate across.
    settings.max_elements_per_zone = 1
    mv = make_model_version(db, project, GENERATED / "arbitration_trap.ifc")
    run_pipeline(db, mv, store=store, top_n=10, settings=settings)
    db.commit()

    shared = [
        c
        for c in db.query(Clash).filter(Clash.model_version_id == mv.id)
        if c.owner == "coordinator"
    ]
    assert shared, "the trap did not produce a clash shared between two zones"
    return mv, shared[0]


def _model(db, settings, store, mv):
    coordinator = Coordinator(db, settings=settings, store=store)
    return coordinator, load_model(
        mv.ifc_path, cache_dir=coordinator._cache_dir(), aliases_path=str(ALIASES)
    )


def test_arbitration_asks_both_zones(db, settings, store, boundary_clash):
    mv, clash = boundary_clash
    coordinator, model = _model(db, settings, store, mv)
    coordinator.monitors = [AlwaysPasses(), PassesExceptInOneZone("nowhere"), Integrity()]

    db.add(
        Proposal(
            clash_id=clash.id, element_gid=clash.a_gid, move_vector=[50.0, 0.0, 0.0],
            verdict="pending",
        )
    )
    db.flush()

    result = coordinator.arbitrate(clash, model, load_project_rules())
    assert len(result.zones_checked) == 2, (
        f"arbitration consulted {result.zones_checked}; a boundary decision needs both sides"
    )
    assert result.committed is True
    assert set(result.monitors) == set(result.zones_checked)


def test_a_single_zone_objection_blocks_the_commit(db, settings, store, boundary_clash):
    """One zone happy and the other not asked is the failure zoning introduces."""
    mv, clash = boundary_clash
    coordinator, model = _model(db, settings, store, mv)

    plans = coordinator._plans_for(mv.id)
    owning = [p for p in plans if clash.a_gid in p.element_gids or clash.b_gid in p.element_gids]
    objector = owning[-1].zone_key

    coordinator.monitors = [AlwaysPasses(), PassesExceptInOneZone(objector), Integrity()]
    db.add(
        Proposal(
            clash_id=clash.id, element_gid=clash.a_gid, move_vector=[50.0, 0.0, 0.0],
            verdict="pending",
        )
    )
    db.flush()

    result = coordinator.arbitrate(clash, model, load_project_rules())
    db.flush()

    assert result.committed is False, (
        "a proposal that one of the two zones rejected was committed anyway"
    )
    assert result.reason == f"{objector}/boundary: neighbour: not acceptable in {objector}"
    assert clash.state == "escalated"

    events = history(db, "clash", clash.id)
    assert events[-1].actor == "coordinator"
    assert events[-1].payload["arbitration"] == "rejected"
    assert events[-1].payload["objections"]


@pytest.mark.parametrize(("room_mm", "committed"), [(1.0, True), (60_000.0, False)])
def test_both_zones_hold_a_move_to_the_projects_access_rules(
    db, settings, store, boundary_clash, tmp_path, room_mm, committed
):
    mv, clash = boundary_clash
    coordinator, model = _model(db, settings, store, mv)
    coordinator.monitors = [AlwaysPasses(), PassesExceptInOneZone("nowhere"), IntegrityMonitor()]
    path = tmp_path / "rules.json"
    path.write_text(json.dumps([{
        "rule_id": "ROOM", "system_a": "*", "system_b": "*", "min_gap_mm": room_mm, "axis": "any",
        "precedence": "project_spec", "applies_to": "access",
        "source": {"doc": "spec", "clause": "8.1", "text_hash": "h"},
    }]))
    mv.rules_path = str(path)
    db.add(Proposal(clash_id=clash.id, element_gid=clash.a_gid, move_vector=[0.0, 0.0, 9000.0], verdict="pending"))
    db.flush()

    result = coordinator.arbitrate(clash, model, [])
    assert result.committed is committed
    assert ("access_preserved" in result.reason) is not committed


def test_a_clash_that_is_not_actually_shared_is_not_arbitrated(
    db, project, settings, store
):
    mv = make_model_version(db, project, GENERATED / "gravity_trap.ifc")
    run_pipeline(db, mv, store=store, top_n=10, settings=settings)
    db.commit()

    clash = db.query(Clash).filter(Clash.model_version_id == mv.id).first()
    coordinator, model = _model(db, settings, store, mv)
    db.add(
        Proposal(clash_id=clash.id, element_gid=clash.a_gid, move_vector=[1.0, 0.0, 0.0])
    )
    db.flush()

    result = coordinator.arbitrate(clash, model, load_project_rules())
    assert result.committed is False
    assert "not actually shared" in result.reason


def test_arbitration_with_no_proposal_does_not_commit(db, settings, store, boundary_clash):
    mv, clash = boundary_clash
    coordinator, model = _model(db, settings, store, mv)
    db.query(Proposal).filter(Proposal.clash_id == clash.id).delete()
    db.flush()

    result = coordinator.arbitrate(clash, model, load_project_rules())
    assert result.committed is False
    assert "no proposal" in result.reason


def test_the_pipeline_arbitrates_this_versions_shared_clashes_and_no_others(
    db, project, settings, store, monkeypatch
):
    settings.max_elements_per_zone = 1
    earlier = make_model_version(db, project, GENERATED / "arbitration_trap.ifc")
    run_pipeline(db, earlier, store=store, top_n=10, settings=settings)
    left_over = db.query(Clash).filter_by(model_version_id=earlier.id, owner="coordinator").first()
    left_over.state = "proposed"
    db.commit()

    arbitrated = []
    arbitrate = Coordinator.arbitrate

    def capture(self, clash, *args):
        arbitrated.append((clash.model_version_id, clash.owner, clash.state))
        return arbitrate(self, clash, *args)

    monkeypatch.setattr(Coordinator, "arbitrate", capture)
    mv = make_model_version(db, project, GENERATED / "arbitration_trap.ifc")
    run_pipeline(db, mv, store=store, top_n=10, settings=settings)

    shared = db.query(Clash).filter_by(model_version_id=mv.id, owner="coordinator").count()
    assert arbitrated and len(arbitrated) <= shared
    assert set(arbitrated) == {(mv.id, "coordinator", "proposed")}
    assert left_over.state == "proposed"


@pytest.mark.parametrize(
    ("travel", "agreed", "judged_again"),
    [
        ((-400.0, 0.0, 0.0), False, True),  # onto the other duct
        ((-400.0, 0.0, 0.0), True, False),  # its zone has just been asked
        ((0.0, 0.0, 500_000.0), False, False),  # out of reach of the accepted move
    ],
)
def test_a_commit_has_every_move_judged_again_that_the_element_can_reach(
    db, settings, store, boundary_clash, travel, agreed, judged_again
):
    mv, clash = boundary_clash
    coordinator, model = _model(db, settings, store, mv)
    coordinator.monitors = [AlwaysPasses(), PassesExceptInOneZone("nowhere"), Integrity()]
    db.add(Proposal(clash_id=clash.id, element_gid=clash.a_gid, move_vector=[50.0, 0.0, 0.0], verdict="pending"))
    db.flush()
    assert coordinator.arbitrate(clash, model, []).committed
    home = db.get(Zone, clash.zone_id).zone_key

    asked = []
    judge_move = coordinator.judge_move
    coordinator.judge_move = lambda mv, plan, clash, *a: asked.append(clash.id) or judge_move(mv, plan, clash, *a)
    coordinator.commit_move(mv, clash.b_gid, travel, "a neighbour moves", {})
    coordinator.enqueue_rebase(mv.id, [home] if agreed else [], clash.b_gid, model=model, rules=[])
    assert (clash.id in asked) is judged_again
