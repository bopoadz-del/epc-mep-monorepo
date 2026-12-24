"""One test per rule of the judgement, each on a case where only that rule decides."""
from __future__ import annotations

import random
from types import SimpleNamespace

import pytest

import app.agents.zone_resolver as zone_resolver
import app.monitors.boundary as boundary_monitor
import app.monitors.geometry as geometry_monitor
import app.monitors.integrity as integrity_monitor
from app.agents.coordinator import Coordinator, load_project_rules
from app.agents.zone_resolver import ZoneResolver
from app.agents.zoning import DEDICATED_CORRIDOR, DEDICATED_RISER, ZonePlan, buffer_gids, plan_zones
from app.blocks import clearance_rules
from app.kit.engine import candidate_pairs, load_model, translated
from app.models import Clash, Zone
from app.monitors import GeometryMonitor, MonitorContext
from app.monitors.base import Check, MonitorResult
from app.monitors.boundary import BoundaryMonitor
from app.monitors.integrity import IntegrityMonitor
from app.pipeline import run_pipeline
from tests.conftest import ALIASES, make_model_version
from tests.fixtures.build_fixtures import BoxSpec, build
from tests.unit.test_zoning import FakeElement


@pytest.fixture
def load(tmp_path, mesh_cache):
    def _load(*specs: BoxSpec):
        path = build(list(specs), tmp_path / "case.ifc")
        return load_model(path, cache_dir=mesh_cache, aliases_path=str(ALIASES))

    return _load


def _named(model, name: str):
    return next(e for e in model.elements if name in e.name)


# -- a move is re-judged where the element would really be ------------------
@pytest.mark.parametrize("vector", [(700.0, 0, 0), (0, -700.0, 0), (0, 0, 700.0), (0, 0, -300.0), (50.0, 60.0, 70.0)])
@pytest.mark.parametrize("meshed", [True, False])
def test_a_moved_copy_is_displaced_on_every_axis_and_the_original_stays(load, vector, meshed):
    element = load(BoxSpec("ventilation duct D", "IfcFlowSegment", 1.0, 2.0, 3.0, 0.4, 0.5, 0.6)).elements[0]
    if not meshed:
        element.mesh = None
    before = list(element.bbox)
    moved = translated(element, vector)
    step = [v / 1000.0 for v in vector] * 2
    assert list(moved.bbox) == pytest.approx([b + s for b, s in zip(before, step, strict=True)])
    assert list(element.bbox) == before
    if meshed:
        assert moved.mesh.bounds.flatten() == pytest.approx(moved.bbox)
        assert element.mesh.bounds.flatten() == pytest.approx(before)


@pytest.mark.parametrize(
    ("other", "vector"),
    [
        ((5, 5, 3.0), (0, 0, 700.0)),
        ((5, 5, 1.0), (0, 0, -700.0)),
        ((6, 5, 2.0), (700.0, 0, 0)),
        ((5, 4, 2.0), (0, -700.0, 0)),
    ],
)
def test_a_move_into_another_duct_is_caught_whichever_way_it_goes(load, other, vector):
    model = load(
        BoxSpec("ventilation duct MOVES", "IfcFlowSegment", 5, 5, 2.0, 0.4, 0.4, 0.4),
        BoxSpec("ventilation duct STAYS", "IfcFlowSegment", *other, 0.4, 0.4, 0.4),
    )

    def verdict(v):
        return GeometryMonitor().run(
            MonitorContext(
                model=model, element_gid=_named(model, "MOVES").global_id, vector_mm=v, zone_key="z",
                zone_gids=[e.global_id for e in model.elements], buffer_gids=[], neighbour_zone_gids={},
                rules=load_project_rules(),
            )
        )

    assert verdict(vector).failed
    assert not verdict(tuple(-x for x in vector)).failed


# -- structure is never moved -----------------------------------------------
def _resolve(model, a: str, b: str, zone: list[str]):
    a_gid, b_gid = _named(model, a).global_id, _named(model, b).global_id
    clash = SimpleNamespace(
        id="c", clash_key="k", a_gid=a_gid, b_gid=b_gid, kind="hard", required_gap_mm=200.0, severity_mm=200.0,
        rule_id=None, systems=[], owner="zone",
    )
    resolver = ZoneResolver(
        zone_id="z", zone_key="z", model=model, zone_gids=[_named(model, n).global_id for n in zone],
        buffer_gids=[], neighbour_zone_gids={}, rules=load_project_rules(),
    )
    return resolver.resolve_clash(clash)


def test_structure_is_never_moved_even_when_only_it_belongs_to_the_zone(load):
    model = load(
        BoxSpec("steel beam BM", "IfcBeam", 5, 5, 2.0, 0.3, 3.0, 0.3),
        BoxSpec("ventilation duct DU", "IfcFlowSegment", 5, 5, 2.1, 3.0, 0.3, 0.3),
    )
    for pair in (("BM", "DU"), ("DU", "BM")):
        for zone in (["BM"], ["DU"], ["BM", "DU"]):
            assert _resolve(model, *pair, zone).element_gid == _named(model, "DU").global_id


def test_two_structural_elements_go_to_a_person_with_no_move(load):
    model = load(
        BoxSpec("steel beam BM", "IfcBeam", 5, 5, 2.0, 0.3, 3.0, 0.3),
        BoxSpec("concrete wall WA", "IfcWall", 5, 5, 0.0, 3.0, 0.3, 3.0),
    )
    outcome = _resolve(model, "BM", "WA", ["BM", "WA"])
    assert (outcome.verdict, outcome.element_gid, outcome.move_type) == ("escalated", "", "none")
    assert outcome.vector_mm == (0.0, 0.0, 0.0)
    assert outcome.committed_as is None


def test_the_drain_stays_and_the_duct_moves(load):
    model = load(
        BoxSpec("vuilwater afvoer DR", "IfcFlowSegment", 5, 5, 2.0, 0.2, 3.0, 0.2),
        BoxSpec("ventilation duct DU", "IfcFlowSegment", 5, 5, 2.1, 3.0, 0.3, 0.3),
    )
    for pair in (("DR", "DU"), ("DU", "DR")):
        assert _resolve(model, *pair, ["DR", "DU"]).element_gid == _named(model, "DU").global_id


# -- the order zones are worked in ------------------------------------------
def _zone(key: str, *systems: str) -> tuple[ZonePlan, dict]:
    elements = {f"{key}-{i}": SimpleNamespace(system=s) for i, s in enumerate(systems)}
    return ZonePlan(zone_key=key, level="L", grid_cell=key, element_gids=list(elements)), elements


def test_the_earliest_date_in_a_zone_sets_its_place_in_the_programme(db, settings, store):
    ranks = Coordinator(db, settings=settings, store=store)._programme_ranks
    zones = [_zone("late", "duct"), _zone("undated", "unknown"), _zone("early", "duct", "gas"),
             _zone("middle", "tray"), _zone("same day", "tray", "duct")]
    plans, by_id = [p for p, _ in zones], {g: e for _, es in zones for g, e in es.items()}
    dates = {"duct": "2027-05-01", "gas": "2027-01-10", "tray": "2027-03-01"}
    expected = {"early": 1, "middle": 2, "same day": 2, "late": 3, "undated": 4}
    assert ranks(plans, by_id, dates) == expected
    assert ranks(plans[::-1], by_id, dates) == expected
    assert set(ranks(plans, by_id, {}).values()) == {0}
    swapped = {"duct": "2027-01-10", "gas": "2027-05-01", "tray": "2027-03-01"}
    assert ranks(plans, by_id, swapped)["late"] == 1


def test_priority_is_congestion_then_programme_then_size():
    p = Coordinator._priority
    assert p(0.2, 0, 1) > p(0.1, 1, 900)
    assert p(0.1, 1, 1) > p(0.1, 2, 100) > p(0.1, 3, 100) > p(0.1, 0, 100)
    assert p(0.1, 1, 11) - p(0.1, 1, 1) == pytest.approx(0.01)


def test_a_run_works_the_zone_the_programme_wants_first(db, project, settings, store, tmp_path):
    """Two bays alike but for the service in them, so only the dates tell them apart."""
    settings.max_elements_per_zone = 2
    specs = []
    for x, service in ((3.0, "ventilation duct"), (9.0, "electric cable tray")):
        specs += [BoxSpec(f"{service} {x}-{i}", "IfcFlowSegment", x + i * 0.2, 3, 2, 0.4, 0.4, 0.4) for i in (0, 1)]
    path = build(specs, tmp_path / "bays.ifc")
    systems = {}
    for mine, other in (("ventilation", "electrical_lv"), ("electrical_lv", "ventilation")):
        csv = tmp_path / "plan.csv"
        csv.write_text(f"zone,planned_install_date\n{mine},2027-01-01\n{other},2027-06-01\n")
        version = make_model_version(db, project, path)
        run_pipeline(db, version, programme_csv=csv, store=store, settings=settings)
        zones = db.query(Zone).filter(Zone.model_version_id == version.id).order_by(Zone.priority.desc()).all()
        assert [z.programme_rank for z in zones] == [1, 2]
        first = db.query(Clash).filter(Clash.zone_id == zones[0].id).first()
        systems[mine] = first.systems
    assert set(systems["ventilation"]) == {"ventilation"}
    assert set(systems["electrical_lv"]) == {"electrical_lv"}


def test_clashes_are_worked_by_service_order_then_worst_first():
    resolver = ZoneResolver.__new__(ZoneResolver)
    clashes = [
        SimpleNamespace(clash_key=k, systems=s, severity_mm=mm)
        for k, s, mm in (
            ("tray", ["electrical_lv"], 900.0), ("drain small", ["electrical_lv", "drainage_foul"], 5.0),
            ("drain big", ["drainage_foul", "electrical_lv"], 50.0), ("b", [], 1.0), ("a", [], 1.0),
        )
    ]
    keys = [c.clash_key for c in resolver.order_clashes(clashes)]
    assert keys == ["drain big", "drain small", "tray", "a", "b"]


# -- what a zone holds and sees -----------------------------------------------
def _box(gid: str, *bbox: float, name: str = "duct", **kw) -> FakeElement:
    return FakeElement(global_id=gid, name=name, bbox=bbox, **kw)


@pytest.mark.parametrize("axis", [0, 1, 2])
@pytest.mark.parametrize(("gap", "seen"), [(1.9, True), (2.0, True), (2.1, False)])
@pytest.mark.parametrize("side", [1, -1])
def test_the_buffer_reaches_two_metres_in_every_direction(axis, gap, seen, side):
    lo, hi = [0.0] * 3, [1.0] * 3
    lo[axis], hi[axis] = (1.0 + gap, 2.0 + gap) if side > 0 else (-1.0 - gap, -gap)
    zone = _box("in", 0, 0, 0, 1, 1, 1)
    by_id = {"in": zone, "out": _box("out", *lo, *hi)}
    plan = ZonePlan(zone_key="z", level="L", grid_cell="0_0", element_gids=["in"])
    assert buffer_gids(plan, by_id, 2.0) == (["out"] if seen else [])


def test_risers_and_corridor_mains_get_zones_of_their_own():
    elements = [
        _box("tall", 0, 0, 0, 0.4, 0.4, 3.0),
        _box("tall but wide", 0, 0, 0, 0.8, 0.4, 3.0),
        _box("slim but short", 0, 0, 0, 0.1, 0.1, 2.4),
        _box("named", 0, 0, 0, 1, 1, 1, name="riser R1", system="gas"),
        _box("main", 0, 0, 0, 1, 1, 1, name="corridor main C1"),
    ]
    dedicated = {(p.dedicated_reason, tuple(p.element_gids)) for p in plan_zones(elements)}
    assert dedicated == {
        (DEDICATED_RISER, ("tall",)), (DEDICATED_RISER, ("named",)), (DEDICATED_CORRIDOR, ("main",)),
        (None, ("slim but short", "tall but wide")),
    }


def test_neighbouring_cells_fill_a_zone_exactly_to_its_limit():
    cells = [_box(f"c{c}-{i}", c * 6.0, 0, 0, c * 6.0 + 1, 1, 1) for c in range(4) for i in range(3)]
    sizes = {limit: [len(p.element_gids) for p in plan_zones(cells, max_elements=limit)] for limit in (3, 5, 6, 9, 12)}
    assert sizes == {3: [3, 3, 3, 3], 5: [3, 3, 3, 3], 6: [6, 6], 9: [9, 3], 12: [12]}
    names = [p.zone_key for p in plan_zones(cells, max_elements=9)]
    assert names == ["L0|0_0+2", "L0|3_0"]
    apart = [_box("a", 0, 0, 0, 1, 1, 1), _box("b", 18, 0, 0, 19, 1, 1)]
    assert len(plan_zones(apart)) == 2


def test_only_pairs_with_a_service_in_them_and_near_enough_are_judged():
    duct = _box("duct", 0, 0, 0, 1, 1, 1)
    wall = _box("wall", 1.2, 0, 0, 2, 1, 1, discipline="structural")
    slab = _box("slab", 1.3, 0, 0, 2, 1, 1, discipline="structural")
    far = _box("far", 9, 0, 0, 10, 1, 1)
    unmeshed = _box("unmeshed")
    pairs = {frozenset((a.global_id, b.global_id)) for a, b in candidate_pairs([duct, wall, slab, far, unmeshed], 0.25)}
    with_unmeshed = {frozenset((name, "unmeshed")) for name in ("duct", "wall", "slab", "far")}
    assert pairs == {frozenset(("duct", "wall"))} | with_unmeshed


@pytest.mark.parametrize(
    ("other", "expected"),
    [
        ((0.9, 0.2, 0.3, 2, 2, 2), 100.0), ((0.2, 0.8, 0.3, 2, 2, 2), 200.0), ((0.2, 0.3, 0.7, 2, 2, 2), 300.0),
        ((-1, -1, -1, 0.25, 0.9, 0.9), 250.0), ((1.0, 0, 0, 2, 1, 1), 0.0), ((5, 5, 5, 6, 6, 6), 0.0),
    ],
)
def test_the_way_out_of_an_overlap_is_its_thinnest_side(other, expected):
    a, b = _box("a", 0, 0, 0, 1, 1, 1), _box("b", *other)
    assert Coordinator._backout_mm(a, b) == pytest.approx(expected)
    assert Coordinator._backout_mm(b, a) == pytest.approx(expected)


# -- a move must clear the clash it was made for ------------------------------
@pytest.mark.parametrize(("shift", "cleared"), [(0.0, False), (-50.0, False), (-199.0, False), (-250.0, True)])
def test_a_move_that_leaves_its_own_clash_standing_is_refused(load, shift, cleared):
    model = load(
        BoxSpec("ventilation duct A", "IfcFlowSegment", 5.0, 5, 2.0, 0.4, 0.4, 0.4),
        BoxSpec("ventilation duct B", "IfcFlowSegment", 5.2, 5, 2.0, 0.4, 0.4, 0.4),
    )
    a, b = _named(model, "duct A").global_id, _named(model, "duct B").global_id
    result = GeometryMonitor().run(
        MonitorContext(
            model=model, element_gid=a, vector_mm=(shift, 0.0, 0.0), zone_key="z", zone_gids=[a, b], buffer_gids=[],
            neighbour_zone_gids={}, rules=load_project_rules(), partner_gid=b,
        )
    )
    check = next(c for c in result.checks if c.name == "clash_cleared")
    assert (check.status == "pass") is cleared
    assert result.failed is not cleared


def test_a_move_short_of_a_required_clearance_is_refused(load):
    rules = load_project_rules()
    model = load(
        BoxSpec("gas main GM", "IfcFlowSegment", 5.0, 5, 2.0, 0.2, 0.2, 0.2),
        BoxSpec("electric cable tray CT", "IfcFlowSegment", 5.25, 5, 2.0, 0.2, 0.2, 0.2),
    )
    a, b = _named(model, "CT").global_id, _named(model, "GM").global_id
    verdicts = {}
    for shift in (100.0, 1000.0):
        ctx = MonitorContext(
            model=model, element_gid=a, vector_mm=(shift, 0.0, 0.0), zone_key="z", zone_gids=[a, b], buffer_gids=[],
            neighbour_zone_gids={}, rules=rules, partner_gid=b,
        )
        verdicts[shift] = next(c for c in GeometryMonitor().run(ctx).checks if c.name == "clash_cleared").status
    assert verdicts == {100.0: "fail", 1000.0: "pass"}


def test_an_edit_that_solves_nothing_sends_the_clash_to_a_person(client, db, project, store, settings):
    from tests.conftest import GENERATED

    version = make_model_version(db, project, GENERATED / "gravity_trap.ifc")
    run_pipeline(db, version, store=store, settings=settings)
    db.commit()
    (zone,) = client.get(f"/models/{version.id}/zones").json()
    move = next(
        p for p in client.get(f"/zones/{zone['id']}/proposals").json() if p["verdict"].startswith("verified")
    )
    answer = client.post(
        f"/zones/{zone['id']}/review",
        json={"decision": "edit", "reviewer": "r", "edits": [{"proposal_id": move["id"], "move_vector": [0, 0, 0]}]},
    ).json()
    assert answer["re_monitored"][0]["verdict"] == "fail"
    assert "clash_cleared" in answer["re_monitored"][0]["objections"][0]
    states = {c["clash_key"]: c["state"] for c in client.get(f"/zones/{zone['id']}/clashes").json()}
    assert states[answer["re_monitored"][0]["clash_key"]] == "escalated"


def test_a_rule_may_name_every_system_an_element_can_be_given():
    from app.kit.systems import DEFAULT_ALIASES, rule_systems

    systems = rule_systems()
    assert {a["system"] for a in DEFAULT_ALIASES} | {"structure"} <= set(systems)
    assert "*" not in systems


# -- a move is judged against everything it could reach -------------------------
def _rules(gap_mm: float, a: str = "ventilation", b: str = "*"):
    source = {"doc": "spec", "clause": "1", "text_hash": "h"}
    return clearance_rules.load_rules(
        [{"rule_id": "R", "system_a": a, "system_b": b, "min_gap_mm": gap_mm, "axis": "any",
          "precedence": "project_spec", "source": source}]
    )


def _context(model, vector, rules, *, zone=(), buffer=(), neighbour=(), access_rules=()):
    gids = {name: [_named(model, n).global_id for n in names]
            for name, names in (("zone", zone), ("buffer", buffer), ("neighbour", neighbour))}
    return MonitorContext(
        model=model, element_gid=_named(model, "MOVES").global_id, vector_mm=vector, zone_key="z",
        zone_gids=gids["zone"], buffer_gids=gids["buffer"],
        neighbour_zone_gids={"next": gids["neighbour"]} if neighbour else {},
        rules=rules, access_rules=list(access_rules),
    )


def _status(result, check: str) -> str:
    return next(c.status for c in result.checks if c.name == check)


@pytest.mark.parametrize(
    ("gap_mm", "vector", "clear_mm", "breached"),
    [
        # Only the length of the move brings the other duct near.
        (10.0, (1500.0, 0, 0), 1505.0, True), (10.0, (0, -1500.0, 0), 1505.0, True),
        (10.0, (0, 0, 1500.0), 1505.0, True),
        # Only the width of the rule does.
        (900.0, (50.0, 0, 0), 930.0, True), (900.0, (0, -50.0, 0), 930.0, True), (900.0, (0, 0, 50.0), 930.0, True),
        # It takes both.
        (600.0, (700.0, 0, 0), 1250.0, True), (600.0, (0, 0, 700.0), 1250.0, True),
        # And past both it is out of reach.
        (600.0, (700.0, 0, 0), 1350.0, False), (600.0, (0, 0, 700.0), 1350.0, False),
    ],
)
@pytest.mark.parametrize("seen_as", ["zone", "buffer", "neighbour"])
def test_a_move_is_judged_against_all_it_can_reach(load, gap_mm, vector, clear_mm, breached, seen_as):
    """``clear_mm`` is the free distance ahead of the move, before it is made."""
    ahead = [0.0, 0.0, 0.0]
    axis = max(range(3), key=lambda i: abs(vector[i]))
    ahead[axis] = (0.4 + clear_mm / 1000.0) * (1 if vector[axis] > 0 else -1)
    at = (10.0, 10.0, 5.0)
    model = load(
        BoxSpec("ventilation duct MOVES", "IfcFlowSegment", *at, 0.4, 0.4, 0.4),
        BoxSpec("electric cable tray OTHER", "IfcFlowSegment",
                *(p + s for p, s in zip(at, ahead, strict=True)), 0.4, 0.4, 0.4),
    )
    rules = _rules(gap_mm)
    where = {seen_as: ["OTHER"]}
    expected = "fail" if breached else "pass"
    if seen_as == "neighbour":
        result = BoundaryMonitor().run(_context(model, vector, rules, **where))
        assert _status(result, "nothing_pushed_into_neighbour") == expected
        return
    assert _status(GeometryMonitor().run(_context(model, vector, rules, **where)), "no_new_clash") == expected
    integrity = IntegrityMonitor()
    assert _status(integrity.run(_context(model, vector, rules, **where)), "clearances_satisfied") == expected
    # The access rule is the wide one here, and no clearance rule comes near its width.
    judged = integrity.run(_context(model, vector, _rules(1.0), access_rules=rules, **where))
    assert _status(judged, "access_preserved") == expected


def test_leaving_distant_elements_out_never_changes_a_verdict(load, monkeypatch):
    """The monitors skip what is out of reach. Against a crowd, skipping nothing says the same."""
    rng = random.Random(7)
    crowd = [
        BoxSpec(f"{rng.choice(['electric cable tray', 'gas pipe', 'vuilwater afvoer'])} N{i:02d}", "IfcFlowSegment",
                *(rng.uniform(-3.0, 3.0) for _ in range(3)), *(rng.uniform(0.1, 0.5) for _ in range(3)))
        for i in range(24)
    ]
    model = load(BoxSpec("ventilation duct MOVES", "IfcFlowSegment", 0, 0, 0, 0.4, 0.4, 0.4), *crowd)
    names = [f"N{i:02d}" for i in range(24)]
    rules, access = _rules(300.0), _rules(700.0)
    vectors = [tuple(rng.uniform(-1500.0, 1500.0) for _ in range(3)) for _ in range(12)]
    monitors = [GeometryMonitor(), IntegrityMonitor(), BoundaryMonitor()]

    def judged():
        out = []
        for vector in vectors:
            ctx = _context(
                model, vector, rules, zone=names[:8], buffer=names[8:16], neighbour=names[16:], access_rules=access
            )
            for monitor in monitors:
                for check in monitor.run(ctx).checks:
                    out.append((vector, monitor.name, check.name, check.status, check.data))
        return out

    filtered = judged()
    for module in (geometry_monitor, boundary_monitor, integrity_monitor):
        monkeypatch.setattr(module, "in_range", lambda subject, others, pad_m: list(others))
    assert filtered == judged()
    statuses = {(name, status) for _, _, name, status, _ in filtered}
    for check in ("no_new_clash", "clearances_satisfied", "access_preserved", "nothing_pushed_into_neighbour"):
        assert {(check, "fail"), (check, "pass")} <= statuses, f"the crowd never decides {check}"


# -- what a refusal teaches the next attempt --------------------------------------
class _Refuses:
    """A monitor that refuses every move and remembers what it was shown."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.shown: list[tuple[float, float, float]] = []

    def run(self, ctx: MonitorContext) -> MonitorResult:
        self.shown.append(ctx.vector_mm)
        return MonitorResult.from_checks(self.name, [Check("no", "fail", "no")])


@pytest.mark.parametrize(
    ("refused_by", "tried"),
    [
        # A neighbour in the way is still in the way a little further on: turn round.
        ("boundary", [(100.0, 0.0, 0.0), (-100.0, 0.0, 0.0), (10.0, -200.0, 0.0)]),
        # Any other refusal may end one step further along the same heading.
        ("geometry", [(100.0, 0.0, 0.0), (200.0, 0.0, 0.0), (300.0, 20.0, 0.0)]),
    ],
)
def test_only_a_neighbours_refusal_rules_out_a_direction(monkeypatch, refused_by, tried):
    moves = [(100.0, 0, 0), (200.0, 0, 0), (300.0, 20.0, 0), (-100.0, 0, 0), (-150.0, 0, 0),
             (10.0, -200.0, 0), (0, 0, 50.0)]
    monkeypatch.setattr(zone_resolver.clash_resolver, "candidate_moves", lambda *_: [("offset", m) for m in moves])
    elements = {g: SimpleNamespace(global_id=g, bbox=None, discipline="mep") for g in ("a", "b")}
    monitor = _Refuses(refused_by)
    resolver = ZoneResolver(
        zone_id="z", zone_key="z", model=SimpleNamespace(element=elements.get), zone_gids=["a"], buffer_gids=[],
        neighbour_zone_gids={}, rules=[], monitors=[monitor],
    )
    clash = SimpleNamespace(id="c", clash_key="k", a_gid="a", b_gid="b", kind="hard", required_gap_mm=0.0, rule_id=None)
    outcome = resolver.resolve_clash(clash)
    assert monitor.shown == tried
    assert (outcome.verdict, outcome.attempt) == ("escalated", 3)
    assert [tuple(a["vector_mm"]) for a in outcome.alternatives] == tried
