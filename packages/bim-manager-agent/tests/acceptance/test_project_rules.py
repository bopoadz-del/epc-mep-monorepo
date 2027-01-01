"""A rule read from a specification, approved, and used to judge a model.

Over HTTP throughout, with the model's answer scripted and everything after it
real: a model that passes today, the same model failing a cited clause once a
person has approved it, and a reviewer's edit judged by the table its version was
ingested with.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.api.rules as rules_api
from app.agents.coordinator import Coordinator, RuleFileMissing, load_access_rules, load_project_rules
from app.models import Clash, ModelVersion, Proposal
from app.pipeline import run_pipeline
from tests.conftest import GENERATED, make_model_version
from tests.fixtures.build_fixtures import BoxSpec, connected_trap
from tests.spec_models import ScriptedModel, requirement

pytestmark = pytest.mark.acceptance

TRAYS = "Cable trays shall be kept 80 mm clear of any other service."
DUCTS = "A distance of 1.2 m shall be maintained between ducts and cable trays."
BESIDE = "Ducts shall be kept 20 mm clear of cable trays."
DRAINS = "Foul drains shall run at least 1600 mm from cable trays."


@pytest.fixture
def approve(client, project, monkeypatch):
    """Upload a one-clause specification and, on request, approve what it states."""

    def _approve(clause, sentence, a, b, gap, decision="approve", **body):
        answer = [requirement(sentence, a, b, gap, clause=clause)]
        monkeypatch.setattr(rules_api, "get_client", lambda: ScriptedModel(answer))
        response = client.post(
            f"/projects/{project.id}/rules/extract",
            files={"specification": ("mep_spec.txt", f"{clause} {sentence}".encode(), "text/plain")},
        )
        assert response.status_code == 201, response.text
        (rule,) = response.json()["candidates"]
        if decision:
            done = client.post(
                f"/projects/{project.id}/rules/{rule['id']}/decision",
                json={"decision": decision, "reviewer": "an engineer", **body},
            )
            assert done.status_code == 200, done.text
            rule = done.json()
        return rule

    return _approve


def ingest(client, project, name):
    path = GENERATED / name  # an absolute path stays as it is
    response = client.post(
        f"/projects/{project.id}/models",
        files={"ifc": (path.name, path.read_bytes(), "application/octet-stream")},
    )
    assert response.status_code == 201, response.text
    return response.json()["model_version"]


def zones_with_clashes(client, version_id):
    for zone in client.get(f"/models/{version_id}/zones").json():
        for clash in client.get(f"/zones/{zone['id']}/clashes").json():
            yield zone["id"], clash


def edit(client, zone_id, clash_id, vector):
    proposal = [
        p for p in client.get(f"/zones/{zone_id}/proposals").json() if p["clash_id"] == clash_id
    ][-1]
    response = client.post(
        f"/zones/{zone_id}/review",
        json={
            "decision": "edit", "reviewer": "an engineer",
            "edits": [{"proposal_id": proposal["id"], "move_vector": vector}],
        },
    )
    assert response.status_code == 200, response.text
    judged, *rested_on_it = response.json()["re_monitored"]
    assert all(r["reopened"] for r in rested_on_it)
    after = client.get(f"/zones/{zone_id}/proposals").json()
    return judged, next(p for p in after if p["id"] == judged["proposal_id"])


def cited(proposal):
    """Every clause the monitors named when they objected."""
    return {
        (v["rule_id"], v["clause"], v["required_mm"])
        for check in proposal["monitor_integrity"]["checks"]
        for v in check["data"].get("violations", [])
    }


@pytest.mark.parametrize(
    ("ifc", "clause", "sentence", "a", "b", "gap", "short_by", "still_short"),
    [
        ("unsourced_trap.ifc", "7.2.1", TRAYS, "electrical_lv", "*", 80, 30, [0.0, 10.0, 0.0]),
        ("rebase_trap.ifc", "4.6", DUCTS, "ventilation", "electrical_lv", 1200, 150, [20.0, 0.0, 0.0]),
    ],
)
def test_an_approved_clause_is_what_the_next_upload_is_judged_with(
    client, db, project, approve, ifc, clause, sentence, a, b, gap, short_by, still_short
):
    rule = approve(clause, sentence, a, b, gap, decision=None)
    before = ingest(client, project, ifc)
    assert list(zones_with_clashes(client, before["id"])) == [], "a pending rule judged a model"
    assert before["stats"]["project_rules"] == []

    approve(clause, sentence, a, b, gap)
    after = ingest(client, project, ifc)
    ((zone_id, clash),) = zones_with_clashes(client, after["id"])
    assert (clash["kind"], clash["rule_id"]) == ("clearance", rule["rule_id"])
    assert clash["depth_or_gap_mm"] == pytest.approx(short_by, abs=0.5)
    assert [(r["rule_id"], r["doc"], r["clause"], r["min_gap_mm"])
            for r in after["stats"]["project_rules"]] == [
        (rule["rule_id"], "mep_spec.txt", clause, float(gap))
    ]
    proposals = client.get(f"/zones/{zone_id}/proposals").json()
    assert {p["clause_text"] for p in proposals} == {f"mep_spec.txt {clause}"}

    judged, edited = edit(client, zone_id, clash["id"], still_short)
    assert judged["verdict"] == "fail"
    assert (rule["rule_id"], clause, float(gap)) in cited(edited)

    # Nothing about the version judged before the approval has moved.
    assert list(zones_with_clashes(client, before["id"])) == []


def test_the_same_edit_is_judged_by_the_rules_of_its_own_version(client, project, approve):
    """Two uploads of one model, either side of an approval, and one edit on each."""

    def drain_clash(version):
        return next(
            (z, c) for z, c in zones_with_clashes(client, version["id"])
            if "drainage_foul" in c["systems"]
        )

    before = ingest(client, project, "gravity_trap.ifc")
    rule = approve("5.4", DRAINS, "drainage_foul", "electrical_lv", 1600)
    after = ingest(client, project, "gravity_trap.ifc")
    move = [408.0, 0.0, 0.0]

    zone_id, clash = drain_clash(before)
    judged, edited = edit(client, zone_id, clash["id"], move)
    assert judged["verdict"] != "fail", judged
    assert cited(edited) == set()

    zone_id, clash = drain_clash(after)
    judged, edited = edit(client, zone_id, clash["id"], move)
    assert judged["verdict"] == "fail"
    assert cited(edited) == {(rule["rule_id"], "5.4", 1600.0)}


def test_a_rejected_rule_and_a_withdrawn_one_judge_nothing(client, project, approve):
    approve("7.2.1", TRAYS, "electrical_lv", "*", 80, decision="reject")
    first = ingest(client, project, "unsourced_trap.ifc")
    assert first["stats"]["project_rules"] == []

    rule = client.get(f"/projects/{project.id}/rules").json()[0]
    for body, count in (
        ({"decision": "approve", "overturns": "rejected"}, 1),
        ({"decision": "reject", "overturns": "approved"}, 0),
    ):
        done = client.post(
            f"/projects/{project.id}/rules/{rule['id']}/decision",
            json={"reviewer": "an engineer", "note": "looked again", **body},
        )
        assert done.status_code == 200, done.text
        version = ingest(client, project, "unsourced_trap.ifc")
        assert len(version["stats"]["project_rules"]) == count


# -- every other load of a version ----------------------------------------
@pytest.fixture
def judged_version(client, db, project, approve, settings, store):
    """A version judged with one project rule, and another rule approved since."""
    rule = approve("5.4", DRAINS, "drainage_foul", "electrical_lv", 1600)
    mv = make_model_version(db, project, GENERATED / "gravity_trap.ifc")
    run_pipeline(db, mv, store=store, settings=settings)
    db.commit()
    approve("7.2.1", TRAYS, "electrical_lv", "*", 80)
    return mv, rule["rule_id"]


def project_rule_ids(rules):
    return {r.rule_id for r in rules if r.rule_id.startswith("SPEC-")}


def test_a_background_run_is_judged_with_the_projects_approved_rules(db, project, approve, no_redis):
    """The worker's ingest process, run here in-process, picks the rules up by itself."""
    from app.worker import ingest as ingest_process

    first = approve("5.4", DRAINS, "drainage_foul", "electrical_lv", 1600)
    second = approve("7.2.1", TRAYS, "electrical_lv", "*", 80)
    mv = make_model_version(db, project, GENERATED / "gravity_trap.ifc")

    assert ingest_process.run(mv.id) == 0
    db.expire_all()
    rules = load_project_rules(db.get(ModelVersion, mv.id).rules_path)
    assert project_rule_ids(rules) == {first["rule_id"], second["rule_id"]}


def test_a_rebase_without_a_rule_table_uses_the_versions_own(
    db, judged_version, settings, store, monkeypatch
):
    import app.agents.coordinator as coordinator_module

    mv, rule_id = judged_version
    (kept,) = json.loads(Path(mv.rules_path).read_text())
    room = {**kept, "rule_id": "SPEC-ROOM", "min_gap_mm": 5.0, "applies_to": "access"}
    Path(mv.rules_path).write_text(json.dumps([kept, room]))
    seen = []

    def capture(monitors, ctx):
        seen.append((project_rule_ids(ctx.rules), project_rule_ids(ctx.access_rules)))
        return run_all(monitors, ctx)

    run_all = coordinator_module.run_all
    monkeypatch.setattr(coordinator_module, "run_all", capture)
    coordinator = Coordinator(db, settings=settings, store=store)
    from app.kit.engine import load_model

    model = load_model(mv.ifc_path, cache_dir=coordinator._cache_dir(), aliases_path=mv.aliases_path)
    clash = db.query(Clash).filter(
        Clash.model_version_id == mv.id, Clash.state == "verified_conditional"
    ).first()
    moved = db.query(Proposal).filter_by(clash_id=clash.id, superseded=0).first().element_gid
    coordinator.enqueue_rebase(mv.id, ["somewhere else"], moved, model=model)
    assert seen and all(ids == ({rule_id}, {"SPEC-ROOM"}) for ids in seen)


def test_ingesting_a_version_again_keeps_the_rules_it_was_first_judged_with(
    db, judged_version, settings, store
):
    """What a retried worker job does. The rule approved in between must wait."""
    mv, rule_id = judged_version
    first = mv.rules_path
    again = ModelVersion(
        project_id=mv.project_id, ifc_sha256=mv.ifc_sha256, ifc_path=mv.ifc_path, rules_path=first
    )
    db.add(again)
    db.flush()
    Coordinator(db, settings=settings, store=store).ingest(again)
    assert again.rules_path == first
    assert [r["rule_id"] for r in again.stats["project_rules"]] == [rule_id]


def test_a_missing_rule_file_is_an_error_and_not_a_shorter_table(client, db, judged_version):
    mv, _ = judged_version
    clash = db.query(Clash).filter_by(model_version_id=mv.id).first()
    proposal = db.query(Proposal).filter_by(clash_id=clash.id).first()
    Path(mv.rules_path).unlink()

    with pytest.raises(RuleFileMissing, match="upload the model again"):
        load_project_rules(mv.rules_path)
    response = client.post(
        f"/zones/{clash.zone_id}/review",
        json={
            "decision": "edit", "reviewer": "an engineer",
            "edits": [{"proposal_id": proposal.id, "move_vector": [1.0, 0.0, 0.0]}],
        },
    )
    assert response.status_code == 409
    assert "missing" in response.json()["message"]


def test_the_rule_file_is_the_versions_own_and_holds_only_kit_rules(judged_version, settings):
    mv, rule_id = judged_version
    path = Path(mv.rules_path)
    assert path.parent == Path(settings.artifacts_dir) / "rules" and path.stem == mv.id
    assert [r["rule_id"] for r in json.loads(path.read_text(encoding="utf-8"))] == [rule_id]


# -- access: room to reach a thing, not distance between services -----------
SPACE = "Free space of {gap} mm shall be left around ducts for their inspection."


@pytest.fixture
def joined_model(tmp_path):
    """A duct through a cable tray, in a model that records its joints, so only the project's rules are missing."""
    return connected_trap(
        tmp_path / "joined.ifc",
        others=[
            BoxSpec("ventilation duct A", "IfcFlowSegment", 8.0, 5.0, 2.0, 0.4, 0.4, 0.4),
            BoxSpec("electric cable tray B", "IfcFlowSegment", 8.3, 5.0, 2.0, 0.4, 0.4, 0.4),
        ],
    )


def the_proposal(client, version):
    ((zone_id, clash),) = zones_with_clashes(client, version["id"])
    return zone_id, clash, client.get(f"/zones/{zone_id}/proposals").json()[-1]


def access_check(proposal):
    return next(c for c in proposal["monitor_integrity"]["checks"] if c["name"] == "access_preserved")


def test_the_projects_own_rules_are_what_makes_a_move_fully_verified(client, project, approve, joined_model):
    _, _, before = the_proposal(client, ingest(client, project, joined_model))
    # The shipped rules are for gas and sprinklers. They were loaded, and say nothing about a duct.
    assert (before["verdict"], before["unprovable_checks"]) == (
        "verified_conditional", ["integrity.access_preserved", "integrity.clearances_satisfied"]
    )

    beside = approve("5.2", BESIDE, "ventilation", "electrical_lv", 20)
    _, _, between = the_proposal(client, ingest(client, project, joined_model))
    assert (between["verdict"], between["unprovable_checks"]) == (
        "verified_conditional", ["integrity.access_preserved"]
    )

    rule = approve("8.1", SPACE.format(gap=20), "ventilation", "*", 20, applies_to="access")
    assert rule["applies_to"] == "access"
    version = ingest(client, project, joined_model)
    assert [(r["rule_id"], r["applies_to"]) for r in version["stats"]["project_rules"]] == [
        (beside["rule_id"], "clearance"), (rule["rule_id"], "access")
    ]
    _, clash, after = the_proposal(client, version)
    assert clash["rule_id"] != rule["rule_id"], "an access rule is not a separation between services"
    assert (after["verdict"], after["unprovable_checks"]) == ("verified", [])
    assert access_check(after)["status"] == "pass"


def test_a_move_that_blocks_the_way_to_a_duct_is_refused(client, project, approve, joined_model):
    approve("5.2", BESIDE, "ventilation", "electrical_lv", 20)
    rule = approve("8.1", SPACE.format(gap=900), "ventilation", "*", 900, applies_to="access")
    zone_id, clash, proposal = the_proposal(client, ingest(client, project, joined_model))
    assert proposal["verdict"] in ("rejected", "escalated")

    judged, edited = edit(client, zone_id, clash["id"], [0.0, 700.0, 0.0])
    assert judged["verdict"] == "fail"
    assert access_check(edited)["data"]["violations"][0]["rule_id"] == rule["rule_id"]
    judged, edited = edit(client, zone_id, clash["id"], [0.0, 1400.0, 0.0])
    assert (judged["verdict"], access_check(edited)["status"]) == ("pass", "pass")


def test_a_rule_file_from_before_access_rules_holds_clearances(tmp_path):
    record = {
        "rule_id": "OLD", "system_a": "gas", "system_b": "*", "min_gap_mm": 50, "axis": "any",
        "precedence": "project_spec", "source": {"doc": "d", "clause": "1", "text_hash": "h"},
    }
    path = tmp_path / "old.json"
    path.write_text(json.dumps([record]), encoding="utf-8")
    assert "OLD" in {r.rule_id for r in load_project_rules(path)}
    assert load_access_rules(path) == []
    path.write_text(json.dumps([{**record, "applies_to": "access"}]), encoding="utf-8")
    assert "OLD" not in {r.rule_id for r in load_project_rules(path)}
    assert [r.rule_id for r in load_access_rules(path)] == ["OLD"]
    assert load_access_rules(None) == []
    with pytest.raises(RuleFileMissing):
        load_access_rules(tmp_path / "gone.json")
