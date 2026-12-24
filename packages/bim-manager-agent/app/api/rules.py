"""Clearance rules from a project's specification: read, list, decide.

Reading a specification is the one place the service calls a language model, and
the answer changes nothing by itself. A candidate waits here until a named person
approves it; the rules approved by then are what the next model upload is judged
with. A version already judged keeps the rules it was judged with.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy.orm import Session

from app.api.auth import Principal, authenticate
from app.api.errors import (
    BadRequest,
    Conflict,
    DependencyFailed,
    DependencyUnavailable,
    NotFound,
    SpecificationTooLarge,
    UnprocessableSpecification,
)
from app.api.routes import _get_project
from app.api.schemas import (
    RefusedItem,
    RuleCandidateOut,
    RuleDecisionIn,
    RuleExtractionOut,
    UnreadPart,
)
from app.config import get_settings
from app.db import get_db
from app.ledger import record
from app.llm import LLMUnavailable, LLMUnusableAnswer, get_client
from app.llm.rule_extraction import extract_candidates
from app.models import RuleCandidate
from app.rules.approval import (
    AlreadyDecided,
    NotApproved,
    candidates_for,
    decide,
    store_candidates,
)
from app.specification import UnreadableSpecification, read_specification

router = APIRouter(tags=["rules"])


def _candidate_out(row: RuleCandidate) -> RuleCandidateOut:
    rule = row.payload
    return RuleCandidateOut(
        id=row.id,
        rule_id=row.rule_id,
        status=row.status,
        system_a=rule["system_a"],
        system_b=rule["system_b"],
        min_gap_mm=rule["min_gap_mm"],
        axis=rule["axis"],
        clause=rule["source"]["clause"],
        quote=rule["quote"],
        applies_to=rule.get("applies_to"),
        source_doc=row.source_doc,
        source_sha256=row.source_sha256,
        decided_by=row.decided_by,
        decided_at=row.decided_at,
        note=row.note,
        created_at=row.created_at,
    )


@router.post(
    "/projects/{project_id}/rules/extract", response_model=RuleExtractionOut, status_code=201
)
def extract_rules(
    project_id: str,
    specification: UploadFile = File(...),
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> RuleExtractionOut:
    """Read a specification (.pdf with text, .txt or .md) and store its clearance
    requirements as candidates for approval."""
    principal.require_operator()
    principal.require_project(project_id)
    _get_project(db, project_id)

    settings = get_settings()
    # One byte past the limit is enough to know, whatever size was announced.
    data = specification.file.read(settings.max_spec_bytes + 1)
    if len(data) > settings.max_spec_bytes:
        raise SpecificationTooLarge(
            f"the file is larger than {settings.max_spec_bytes / 1024 / 1024:.0f} MB; upload only "
            "the sections that state separations and clearances",
            {"max_bytes": settings.max_spec_bytes},
        )
    try:
        spec = read_specification(specification.filename or "", data, settings.max_spec_chars)
    except UnreadableSpecification as exc:
        raise UnprocessableSpecification(str(exc), {"filename": specification.filename}) from exc

    # The model can take minutes. End the read transaction first, so no database
    # connection is held while waiting for somebody else's server.
    db.commit()
    try:
        found = extract_candidates(spec, get_client())
    except LLMUnavailable as exc:
        raise DependencyUnavailable(f"no rules were read: {exc}") from exc
    except LLMUnusableAnswer as exc:
        raise DependencyFailed(
            f"no rules were read: {exc}. Try again, or upload a shorter part of the document"
        ) from exc

    # Two readings of one file must not both find its requirements missing.
    db.refresh(_get_project(db, project_id), with_for_update=True)
    rows = store_candidates(db, project_id, spec.sha256, found.candidates)
    record(
        db,
        entity="project",
        entity_id=project_id,
        to_state="specification_read",
        actor=principal.name(),
        payload={
            "source_doc": spec.name,
            "source_sha256": spec.sha256,
            "rule_ids": [row.rule_id for row in rows],
            "unread": found.unread,
            "refused": found.refused,
        },
    )
    db.commit()
    return RuleExtractionOut(
        source_doc=spec.name,
        source_sha256=spec.sha256,
        candidates=[_candidate_out(row) for row in rows],
        unread=[UnreadPart(**part) for part in found.unread],
        refused=[RefusedItem(**item) for item in found.refused],
    )


@router.get("/projects/{project_id}/rules", response_model=list[RuleCandidateOut])
def list_rules(
    project_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> list[RuleCandidateOut]:
    """Every rule read from the project's specifications, with its decision."""
    principal.require_project(project_id)
    _get_project(db, project_id)
    return [_candidate_out(row) for row in candidates_for(db, project_id)]


@router.post(
    "/projects/{project_id}/rules/{candidate_id}/decision", response_model=RuleCandidateOut
)
def decide_rule(
    project_id: str,
    candidate_id: str,
    body: RuleDecisionIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> RuleCandidateOut:
    """Approve or reject one rule. A decision already made answers 409, unless
    ``overturns`` names it and ``note`` says why; both stay in the ledger.

    ``applies_to`` says what an approved rule governs: ``clearance``, the distance
    two systems keep, or ``access``, the room a person needs to reach one of them.
    A clearance rule finds clashes; an access rule is checked on every proposed move."""
    principal.require_project(project_id)
    _get_project(db, project_id)
    candidate = db.get(RuleCandidate, candidate_id)
    if candidate is None or candidate.project_id != project_id:
        raise NotFound(f"rule candidate {candidate_id} does not exist in this project")
    try:
        decide(
            db,
            candidate,
            approve=body.decision == "approve",
            reviewer=body.reviewer,
            note=body.note,
            overturns=body.overturns,
            key_label=principal.name(),
            applies_to=body.applies_to,
        )
    except AlreadyDecided as exc:
        raise Conflict(
            f"{exc}. To change that, send overturns with the current status and a note",
            {"status": candidate.status, "decided_by": candidate.decided_by, "note": candidate.note},
        ) from exc
    except NotApproved as exc:
        raise BadRequest(str(exc)) from exc
    db.commit()
    return _candidate_out(candidate)


__all__ = ["router"]
