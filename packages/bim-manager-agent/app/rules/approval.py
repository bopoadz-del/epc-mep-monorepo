"""Rules a model proposed, and the human step between proposing and applying.

``app/llm/rule_extraction.py`` can read a project specification and come back
with candidate clearance rules. This module is what stands between a candidate
and a number an engineer will move a duct to satisfy.

A candidate is inert. It is a database row, it is listed, it can be read -- and
it cannot reach the rule table until a named person approves that specific rule,
by id. Approving a batch, approving by count, approving anything the reviewer has
not looked at individually: none of those exist here, because a clearance figure
is exactly the kind of thing that gets waved through when the interface makes it
easy to.

Every approval and every rejection is a ledger row. The question an engineer will
eventually ask about a rule is not "is it approved" but "who approved it, when,
and against what text", and only the ledger can answer that.

A decision stands until somebody deliberately overturns it. Deciding a second
time is refused, unless the caller names the decision being overturned and says
why; the ledger then holds both. A project needs that way back, because a later
issue of a specification may relax a figure and the stricter rule would otherwise
govern for good.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.blocks import clearance_rules
from app.ledger import transition
from app.models import RULE_CANDIDATE_STATUSES, RuleCandidate
from app.rules import KIT_FIELDS
from app.rules.requirement import same_requirement

STATUS_PENDING, STATUS_APPROVED, STATUS_REJECTED = RULE_CANDIDATE_STATUSES

#: What an approved figure governs. The sentence alone does not settle it ("600 mm
#: shall be kept clear in front of panels"), so the person approving it says which:
#: the distance two systems keep, or the room somebody needs to reach one of them.
GOVERNS_CLEARANCE, GOVERNS_ACCESS = "clearance", "access"


class NotApproved(Exception):
    """A decision that does not say who is making it, or why it overturns another."""


class AlreadyDecided(Exception):
    """The candidate already carries a decision and this one does not overturn it."""

    def __init__(self, candidate: RuleCandidate):
        super().__init__(
            f"{candidate.rule_id} was already {candidate.status} by {candidate.decided_by}"
        )
        self.candidate = candidate


def candidates_for(session: Session, project_id: str) -> list[RuleCandidate]:
    """Every candidate of the project, whatever was decided about it, oldest first."""
    stmt = (
        select(RuleCandidate)
        .where(RuleCandidate.project_id == project_id)
        .order_by(RuleCandidate.created_at, RuleCandidate.rule_id)
    )
    return list(session.execute(stmt).scalars())


def store_candidates(
    session: Session, project_id: str, source_sha256: str, extracted: list[dict[str, Any]]
) -> list[RuleCandidate]:
    """Store what was extracted from one document. Everything new arrives pending.

    A requirement already stored from the same document is returned as it is, with
    whatever was decided about it: reading a file again must neither ask the same
    question twice nor undo an answer.
    """
    known = [c for c in candidates_for(session, project_id) if c.source_sha256 == source_sha256]
    out: list[RuleCandidate] = []
    for rule in extracted:
        row = next((c for c in known if same_requirement(c.payload, rule)), None)
        if row is None:
            row = RuleCandidate(
                project_id=project_id,
                source_doc=rule["source"]["doc"],
                source_sha256=source_sha256,
                rule_id=rule["rule_id"],
                payload=dict(rule),
                status=STATUS_PENDING,
            )
            session.add(row)
            known.append(row)
        if row not in out:
            out.append(row)
    session.flush()
    return out


def decide(
    session: Session,
    candidate: RuleCandidate,
    approve: bool,
    reviewer: str,
    note: str | None = None,
    overturns: str | None = None,
    key_label: str | None = None,
    applies_to: str = GOVERNS_CLEARANCE,
) -> RuleCandidate:
    """Approve or reject exactly one candidate, and write it to the ledger.

    One at a time, by id, with a name attached. There is deliberately no
    ``approve_all``: the reviewer has to have looked at the clause.

    ``overturns`` names the standing decision this one replaces. Without it, or
    when it names something other than what the row now says, a decided candidate
    raises :class:`AlreadyDecided`; with it, a note giving the reason is required.

    ``applies_to`` says what an approved rule governs, ``clearance`` or ``access``.
    """
    if applies_to not in (GOVERNS_CLEARANCE, GOVERNS_ACCESS):
        raise ValueError(f"a rule governs clearance or access, not {applies_to!r}")
    reviewer, note = reviewer.strip(), (note or "").strip() or None
    if not reviewer:
        raise NotApproved("a decision must name the person making it")

    # Read again, and locked where the database can: two people deciding at once
    # must not both find it pending.
    session.refresh(candidate, with_for_update=True)
    target = STATUS_APPROVED if approve else STATUS_REJECTED
    if candidate.status != STATUS_PENDING:
        if overturns != candidate.status or target == candidate.status:
            raise AlreadyDecided(candidate)
        if note is None:
            raise NotApproved("overturning a decision needs a note that says why")
    elif overturns is not None:
        raise NotApproved("there is no decision on this candidate to overturn")

    transition(
        session,
        candidate,
        entity="rule_candidate",
        to_state=target,
        allowed=(STATUS_APPROVED, STATUS_REJECTED),
        actor=reviewer,
        payload={
            "project_id": candidate.project_id,
            "rule_id": candidate.rule_id,
            "source_doc": candidate.source_doc,
            "source_sha256": candidate.source_sha256,
            "clause": candidate.payload["source"]["clause"],
            "min_gap_mm": candidate.payload["min_gap_mm"],
            "applies_to": applies_to if approve else None,
            "note": note,
            "key_label": key_label,
        },
    )
    if approve:
        candidate.payload = {**candidate.payload, "applies_to": applies_to}
    candidate.decided_by = reviewer
    candidate.decided_at = datetime.now(UTC)
    candidate.note = note
    session.flush()
    return candidate


def approved_rules(session: Session, project_id: str) -> list[dict[str, Any]]:
    """The project's approved candidates: the kit's own fields plus ``applies_to``."""
    return [
        {
            **{key: candidate.payload[key] for key in KIT_FIELDS},
            "applies_to": candidate.payload.get("applies_to", GOVERNS_CLEARANCE),
        }
        for candidate in candidates_for(session, project_id)
        if candidate.status == STATUS_APPROVED
    ]


def write_rule_file(session: Session, project_id: str, path: Path) -> Path:
    """Write the rules approved right now to ``path``, for one model version to keep.

    Written even when there are none. "No project rules" is then on record for
    that version too, instead of being looked up again after somebody approves one.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(approved_rules(session, project_id), indent=2), encoding="utf-8")
    return path


def read_rule_file(path: str | Path, applies_to: str) -> list[Any]:
    """The rules of one kind in a file ``write_rule_file`` wrote, cited like any other.

    A file without ``applies_to`` was written before there were two kinds; its
    rules are clearances.
    """
    records = json.loads(Path(path).read_text(encoding="utf-8"))
    return list(
        clearance_rules.load_rules(
            [
                {key: value for key, value in record.items() if key != "applies_to"}
                for record in records
                if record.get("applies_to", GOVERNS_CLEARANCE) == applies_to
            ]
        )
    )
