"""H2 — a model may propose a clearance figure; only a person may apply one."""
from __future__ import annotations

import json

import pytest

from app.ledger import history
from app.llm.rule_extraction import extract_candidates
from app.models import Project, RuleCandidate
from app.paths import KIT_RULE_SCHEMA
from app.rules.approval import (
    STATUS_APPROVED,
    STATUS_PENDING,
    STATUS_REJECTED,
    AlreadyDecided,
    NotApproved,
    approved_rules,
    candidates_for,
    decide,
    read_rule_file,
    store_candidates,
    write_rule_file,
)
from app.specification import read_specification
from tests.spec_models import ScriptedModel, requirement

GAS_LV = "Gas mains shall be 400 mm clear of LV cables."
GAS_ANY = "Gas mains shall be 300 mm clear of every service."


def extracted(name: str = "spec.txt", extra: str = "", items: list | None = None):
    spec = read_specification(name, f"3.1 {GAS_LV}\n\n3.2 {GAS_ANY}{extra}".encode(), 10_000)
    items = items or [
        requirement(GAS_LV, "gas_main", "electrical_lv", 400, clause="3.1"),
        requirement(GAS_ANY, "gas_main", "*", 300, clause="3.2"),
    ]
    return spec.sha256, extract_candidates(spec, ScriptedModel(items)).candidates


@pytest.fixture
def candidates(db, project):
    rows = store_candidates(db, project.id, *extracted())
    db.commit()
    return rows


def test_everything_arrives_pending(db, project, candidates):
    assert [c.status for c in candidates] == [STATUS_PENDING, STATUS_PENDING]
    assert approved_rules(db, project.id) == [], (
        "an extracted candidate reached the rule table without anyone approving it"
    )


def test_approving_one_does_not_approve_the_other(db, project, candidates):
    first, second = candidates
    decide(db, first, approve=True, reviewer="an engineer")
    assert [r["rule_id"] for r in approved_rules(db, project.id)] == [first.rule_id]
    assert second.status == STATUS_PENDING


def test_a_rejection_is_recorded_as_a_decision_not_as_silence(db, project, candidates):
    decide(db, candidates[1], approve=False, reviewer="an engineer", note="wrong edition")

    assert candidates[1].status == STATUS_REJECTED
    assert approved_rules(db, project.id) == []
    (event,) = history(db, "rule_candidate", candidates[1].id)
    assert event.to_state == STATUS_REJECTED
    assert event.payload["note"] == "wrong edition"


@pytest.mark.parametrize("nobody", ["", "   "])
def test_an_approval_must_name_somebody(db, candidates, nobody):
    with pytest.raises(NotApproved):
        decide(db, candidates[0], approve=True, reviewer=nobody)
    assert candidates[0].status == STATUS_PENDING
    assert history(db, "rule_candidate", candidates[0].id) == []


@pytest.mark.parametrize(("index", "clause", "gap"), [(0, "3.1", 400), (1, "3.2", 300)])
def test_the_ledger_records_who_what_and_against_which_clause(db, candidates, index, clause, gap):
    row = candidates[index]
    decide(db, row, approve=True, reviewer=" A Reviewer ", key_label="site key")

    (event,) = history(db, "rule_candidate", row.id)
    assert (event.actor, event.from_state, event.to_state) == (
        "A Reviewer", STATUS_PENDING, STATUS_APPROVED,
    )
    assert event.payload["clause"] == clause
    assert event.payload["min_gap_mm"] == gap
    assert event.payload["source_doc"] == "spec.txt"
    assert event.payload["source_sha256"] == row.source_sha256
    assert event.payload["key_label"] == "site key"
    assert row.decided_by == "A Reviewer" and row.decided_at is not None


# -- a second decision -----------------------------------------------------
@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("second", [True, False])
def test_a_second_decision_is_refused_and_changes_nothing(db, candidates, first, second):
    row = candidates[0]
    decide(db, row, approve=first, reviewer="first", note="original")
    with pytest.raises(AlreadyDecided, match="by first"):
        decide(db, row, approve=second, reviewer="second", note="changed my mind")
    assert row.status == (STATUS_APPROVED if first else STATUS_REJECTED)
    assert (row.decided_by, row.note) == ("first", "original")
    assert len(history(db, "rule_candidate", row.id)) == 1


@pytest.mark.parametrize(
    ("first", "standing", "final"),
    [(True, STATUS_APPROVED, STATUS_REJECTED), (False, STATUS_REJECTED, STATUS_APPROVED)],
)
def test_a_decision_is_overturned_by_naming_it_and_saying_why(
    db, project, candidates, first, standing, final
):
    row = candidates[0]
    decide(db, row, approve=first, reviewer="first")
    with pytest.raises(NotApproved, match="why"):
        decide(db, row, approve=not first, reviewer="second", overturns=standing)
    with pytest.raises(AlreadyDecided):
        decide(db, row, approve=not first, reviewer="second", overturns=final, note="n")
    with pytest.raises(AlreadyDecided):
        decide(db, row, approve=first, reviewer="second", overturns=standing, note="n")

    decide(db, row, approve=not first, reviewer="second", overturns=standing, note="revision B")
    assert row.status == final
    assert len(approved_rules(db, project.id)) == (0 if first else 1)
    events = history(db, "rule_candidate", row.id)
    assert [(e.from_state, e.to_state, e.actor) for e in events] == [
        (STATUS_PENDING, standing, "first"),
        (standing, final, "second"),
    ]


def test_there_is_nothing_to_overturn_on_a_pending_candidate(db, candidates):
    with pytest.raises(NotApproved, match="no decision"):
        decide(db, candidates[0], approve=True, reviewer="r", overturns=STATUS_REJECTED, note="n")
    assert candidates[0].status == STATUS_PENDING


def test_two_people_deciding_at_once_do_not_both_succeed(db, candidates):
    """The second one still holds the row as it was when they opened it."""
    from app.db import get_session_factory

    other = get_session_factory()()
    try:
        stale = other.get(RuleCandidate, candidates[0].id)
        other.rollback()
        assert stale.status == STATUS_PENDING
        decide(db, candidates[0], approve=False, reviewer="first")
        db.commit()
        with pytest.raises(AlreadyDecided):
            decide(other, stale, approve=True, reviewer="second")
    finally:
        other.close()


# -- storing ---------------------------------------------------------------
def test_reading_the_same_file_again_keeps_the_decisions(db, project, candidates):
    decide(db, candidates[0], approve=True, reviewer="r")
    decide(db, candidates[1], approve=False, reviewer="r")
    # The same sentence, quoted without its last word this time.
    again = [
        requirement(GAS_LV[:-1], "electrical_lv", "gas_main", 400, clause="3.1"),
        requirement(GAS_ANY, "gas_main", "*", 300, clause="3.2"),
    ]
    rows = store_candidates(db, project.id, *extracted(items=again))
    assert [r.id for r in rows] == [c.id for c in candidates]
    assert [r.status for r in rows] == [STATUS_APPROVED, STATUS_REJECTED]
    assert len(candidates_for(db, project.id)) == 2


def test_a_new_issue_of_the_document_is_asked_about_again(db, project, candidates):
    decide(db, candidates[0], approve=True, reviewer="r")
    rows = store_candidates(db, project.id, *extracted("spec_b.txt", extra="\n\nRevision B"))
    assert [r.status for r in rows] == [STATUS_PENDING, STATUS_PENDING]
    assert not {r.id for r in rows} & {c.id for c in candidates}


def test_one_projects_rules_are_not_anothers(db, project, candidates):
    other = Project(name="other")
    db.add(other)
    db.flush()
    rows = store_candidates(db, other.id, *extracted())
    decide(db, rows[0], approve=True, reviewer="r")
    assert approved_rules(db, project.id) == []
    assert len(approved_rules(db, other.id)) == 1
    assert candidates_for(db, project.id) == candidates


# -- the rule file ---------------------------------------------------------
def test_the_rule_file_holds_the_approved_rules_and_passes_the_kit_loader(
    db, project, candidates, tmp_path
):
    decide(db, candidates[0], approve=True, reviewer="r")
    path = write_rule_file(db, project.id, tmp_path / "new" / "rules.json")
    (rule,) = read_rule_file(path, "clearance")
    assert read_rule_file(path, "access") == []
    assert (rule.rule_id, rule.min_gap_mm, rule.source.clause) == (candidates[0].rule_id, 400.0, "3.1")
    schema = json.loads(KIT_RULE_SCHEMA.read_text(encoding="utf-8"))
    (raw,) = json.loads(path.read_text(encoding="utf-8"))
    assert raw.pop("applies_to") == "clearance"
    assert set(raw) == set(schema["properties"]), "the kit's schema allows no other key"


def test_a_project_with_nothing_approved_still_gets_a_file(db, project, candidates, tmp_path):
    path = write_rule_file(db, project.id, tmp_path / "rules.json")
    assert json.loads(path.read_text(encoding="utf-8")) == []


def test_there_is_no_approve_everything():
    """The interface has to make the careless thing impossible, not just rude."""
    import app.rules.approval as approval

    forbidden = [n for n in dir(approval) if "all" in n.lower() and "approve" in n.lower()]
    assert not forbidden, f"bulk approval helpers exist: {forbidden}"


def test_the_acceptance_check_agrees():
    from scripts.acceptance import a08

    ok, evidence = a08()
    assert ok, evidence


@pytest.mark.parametrize("applies_to", ["clearance", "access"])
def test_the_person_approving_says_what_the_figure_governs(db, project, candidates, tmp_path, applies_to):
    decide(db, candidates[0], approve=True, reviewer="r", applies_to=applies_to)
    path = write_rule_file(db, project.id, tmp_path / "rules.json")
    found = {kind: [r.rule_id for r in read_rule_file(path, kind)] for kind in ("clearance", "access")}
    assert found == {"clearance": [], "access": [], applies_to: [candidates[0].rule_id]}
    assert history(db, "rule_candidate", candidates[0].id)[-1].payload["applies_to"] == applies_to
    with pytest.raises(ValueError, match="clearance or access"):
        decide(db, candidates[1], approve=True, reviewer="r", applies_to="slope")
    assert candidates[1].status == "pending_approval"
