"""Rules over HTTP: who may do what, and what a failure leaves behind."""
from __future__ import annotations

import json

import pytest

import app.api.rules as rules_api
from app.api.auth import ROLE_OPERATOR, ROLE_REVIEWER, issue_key
from app.config import get_settings
from app.llm import LLMUnavailable, LLMUnusableAnswer
from app.models import LedgerEvent, Project, RuleCandidate
from tests.spec_models import ScriptedModel, message, requirement
from tests.unit.test_specification import pdf

DUCTS = "Ducts shall be kept not less than 600 mm from cable trays."
DRAINS = "Foul drains shall clear all other services by 150 mm."
SPEC = f"4.2 {DUCTS}\n\n5.1 {DRAINS}".encode()
ANSWER = [
    requirement(DUCTS, "ventilation", "electrical_lv", 600, clause="4.2"),
    requirement(DRAINS, "drainage_foul", "*", 150, clause="5.1"),
]


@pytest.fixture
def model(monkeypatch):
    scripted = ScriptedModel(ANSWER)
    monkeypatch.setattr(rules_api, "get_client", lambda: scripted)
    return scripted


def upload(client, project_id, name="spec.txt", data=SPEC):
    return client.post(
        f"/projects/{project_id}/rules/extract",
        files={"specification": (name, data, "application/octet-stream")},
    )


def decide(client, project_id, candidate_id, **body):
    body = {"decision": "approve", "reviewer": "an engineer", **body}
    return client.post(f"/projects/{project_id}/rules/{candidate_id}/decision", json=body)


def key_for(db, project, role):
    key = issue_key(db, project, f"{role} key", role=role)
    db.commit()
    return key


@pytest.mark.parametrize("name", ["spec.txt", "spec.md", "spec.pdf"])
def test_a_specification_becomes_pending_candidates(client, db, project, model, name):
    data = pdf(f"4.2 {DUCTS}", f"5.1 {DRAINS}") if name.endswith("pdf") else SPEC
    response = upload(client, project.id, name, data)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["source_doc"] == name and body["unread"] == [] and body["refused"] == []
    assert [(c["status"], c["clause"], c["quote"], c["min_gap_mm"], c["decided_by"])
            for c in body["candidates"]] == [
        ("pending_approval", "4.2", DUCTS, 600.0, None),
        ("pending_approval", "5.1", DRAINS, 150.0, None),
    ]
    listed = client.get(f"/projects/{project.id}/rules").json()
    assert {c["id"] for c in listed} == {c["id"] for c in body["candidates"]}
    event = db.query(LedgerEvent).filter_by(entity="project", entity_id=project.id).one()
    assert event.payload["rule_ids"] == [c["rule_id"] for c in body["candidates"]]


def test_a_scanned_page_and_a_refused_item_are_in_the_answer(client, project, model):
    model.answers = [[*ANSWER, requirement("Sentence that is nowhere.", "ventilation", "*", 5, "9")]]
    body = upload(client, project.id, "s.pdf", pdf(f"4.2 {DUCTS}", "", f"5.1 {DRAINS}")).json()
    assert [u["where"] for u in body["unread"]] == ["page 2"]
    assert [(r["clause"], r["quote"]) for r in body["refused"]] == [("9", "Sentence that is nowhere.")]


@pytest.mark.parametrize(
    ("name", "data", "status", "says"),
    [
        ("scan.pdf", pdf(""), 422, "text recognition"),
        ("broken.pdf", b"%PDF-1.7 nothing", 422, "could not be read"),
        ("spec.docx", b"PK", 422, ".pdf, .txt or .md"),
        ("big.txt", b"x" * 2049, 413, "larger than"),
    ],
)
def test_a_file_that_cannot_be_used_is_refused_before_the_model_is_asked(
    client, db, project, model, monkeypatch, name, data, status, says
):
    monkeypatch.setenv("MEPJ_MAX_SPEC_BYTES", "2048")
    get_settings.cache_clear()
    response = upload(client, project.id, name, data)
    assert response.status_code == status
    assert says in response.json()["message"]
    assert model.prompts == []
    assert db.query(RuleCandidate).count() == 0


def test_the_text_limit_is_a_setting(client, project, model, monkeypatch):
    monkeypatch.setenv("MEPJ_MAX_SPEC_CHARS", "50")
    get_settings.cache_clear()
    response = upload(client, project.id)
    assert response.status_code == 422 and "50 characters" in response.json()["message"]


def test_without_a_key_the_answer_is_503_and_says_what_to_set(client, db, project):
    response = upload(client, project.id)
    assert response.status_code == 503
    assert response.json()["code"] == "dependency_unavailable"
    assert "ANTHROPIC_API_KEY" in response.json()["message"]
    assert db.query(RuleCandidate).count() == 0


@pytest.mark.parametrize(
    ("failure", "status", "code"),
    [
        (LLMUnavailable("a rate limit was reached"), 503, "dependency_unavailable"),
        (LLMUnusableAnswer("the answer was cut off"), 502, "dependency_failed"),
    ],
)
def test_a_failed_model_call_is_an_error_and_stores_nothing(
    client, db, project, model, failure, status, code
):
    model.answers = [failure]
    response = upload(client, project.id)
    assert (response.status_code, response.json()["code"]) == (status, code)
    assert str(failure) in response.json()["message"]
    assert db.query(RuleCandidate).count() == 0
    assert db.query(LedgerEvent).count() == 0


def test_a_call_that_fails_halfway_stores_nothing_of_the_first_half(client, db, project, model):
    model.answers = [ANSWER, LLMUnavailable("connection lost")]
    long = SPEC + b"\n\n" + b"General conditions apply to all works. " * 600
    assert upload(client, project.id, data=long).status_code == 503
    assert len(model.prompts) == 2
    assert db.query(RuleCandidate).count() == 0


def test_the_whole_way_through_the_real_sdk(client, project, model_api):
    model_api.body = message(json.dumps({"requirements": ANSWER}))
    body = upload(client, project.id).json()
    assert [c["min_gap_mm"] for c in body["candidates"]] == [600.0, 150.0]

    model_api.fails_with(401, "authentication_error", "invalid key")
    response = upload(client, project.id)
    assert response.status_code == 503
    assert "ANTHROPIC_API_KEY" in response.json()["message"]


# -- deciding --------------------------------------------------------------
@pytest.mark.parametrize(
    ("decision", "status"), [("approve", "approved"), ("reject", "rejected")]
)
def test_a_decision_is_returned_and_listed(client, project, model, decision, status):
    first, second = upload(client, project.id).json()["candidates"]
    decided = decide(client, project.id, first["id"], decision=decision, note="checked")
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == status

    listed = {c["id"]: c for c in client.get(f"/projects/{project.id}/rules").json()}
    assert (listed[first["id"]]["status"], listed[first["id"]]["decided_by"]) == (status, "an engineer")
    assert listed[first["id"]]["note"] == "checked" and listed[first["id"]]["decided_at"]
    assert listed[second["id"]]["status"] == "pending_approval"


def test_a_decided_rule_is_not_flipped_back_silently(client, project, model):
    rule = upload(client, project.id).json()["candidates"][0]
    decide(client, project.id, rule["id"])

    refused = decide(client, project.id, rule["id"], decision="reject", reviewer="someone else")
    assert refused.status_code == 409
    assert refused.json()["detail"]["status"] == "approved"
    assert refused.json()["detail"]["decided_by"] == "an engineer"

    unexplained = decide(client, project.id, rule["id"], decision="reject", overturns="approved")
    assert unexplained.status_code == 400

    overturned = decide(
        client, project.id, rule["id"], decision="reject", overturns="approved", note="revision B"
    )
    assert overturned.status_code == 200
    assert overturned.json()["status"] == "rejected"


def test_a_blank_reviewer_is_refused(client, project, model):
    rule = upload(client, project.id).json()["candidates"][0]
    assert decide(client, project.id, rule["id"], reviewer="  ").status_code == 400
    assert decide(client, project.id, rule["id"], reviewer="").status_code == 422


# -- who may ---------------------------------------------------------------
def test_reviewers_read_and_decide_but_only_operators_extract(client, db, project, model):
    reviewer, operator = (key_for(db, project, r) for r in (ROLE_REVIEWER, ROLE_OPERATOR))
    client.headers["X-API-Key"] = reviewer
    assert upload(client, project.id).status_code == 403
    assert model.prompts == []

    client.headers["X-API-Key"] = operator
    first, second = upload(client, project.id).json()["candidates"]
    assert decide(client, project.id, first["id"]).status_code == 200

    client.headers["X-API-Key"] = reviewer
    assert len(client.get(f"/projects/{project.id}/rules").json()) == 2
    assert decide(client, project.id, second["id"]).status_code == 200


def test_a_key_for_another_project_reaches_none_of_it(client, db, project, model):
    rule = upload(client, project.id).json()["candidates"][0]
    other = Project(name="other")
    db.add(other)
    db.flush()
    client.headers["X-API-Key"] = key_for(db, other, ROLE_OPERATOR)
    assert upload(client, project.id).status_code == 403
    assert client.get(f"/projects/{project.id}/rules").status_code == 403
    assert decide(client, project.id, rule["id"]).status_code == 403
    # And a rule cannot be reached by naming one's own project in the address.
    assert decide(client, other.id, rule["id"]).status_code == 404
    assert db.get(RuleCandidate, rule["id"]).status == "pending_approval"


def test_unknown_projects_and_candidates_are_404(client, project, model):
    assert upload(client, "nope").status_code == 404
    assert client.get("/projects/nope/rules").status_code == 404
    assert decide(client, project.id, "nope").status_code == 404
