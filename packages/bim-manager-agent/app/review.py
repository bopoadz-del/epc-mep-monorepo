"""Reviewer decisions.

Approve merges the zone branch and exports the change set. Reject sends the
zone's clashes back to the queue with the reviewer's note attached. Edit is the
interesting one: a reviewer supplies their own vector, and it is re-run through
all three monitors before it is accepted.

Re-running a human's vector is not distrust of the human. It is the same
courtesy the resolver gets -- every proposal in this system, whoever authored
it, carries the evidence of having been checked. A reviewer's move that skipped
the monitors would be the only change in the change set with nothing behind it,
and it would be indistinguishable from the ones that were checked.

A move is judged on the building as the other accepted moves leave it, so it may
rest on one of them. When a reviewer changes or rejects a move, the ones around
it are judged again, and those that do not hold any more are reopened.

One review of a model version runs at a time, and it is made whole or not at
all: the ledger, the branches and the change sets change together at the end.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.agents.coordinator import (
    Coordinator,
    RuleFileMissing,
    load_access_rules,
    load_project_rules,
)
from app.agents.zone_resolver import SAME_GLOBAL_ID, as_vector3
from app.api.errors import AcknowledgementRequired, BadRequest, Conflict, DependencyUnavailable, NotFound
from app.api.schemas import ReviewIn, ReviewOut
from app.config import get_settings
from app.kit.engine import LoadedModel, is_move, load_model
from app.ledger import record, transition
from app.models import CLASH_STATES, ZONE_STATES, Clash, ModelVersion, Proposal, ReviewDecision, Zone
from app.monitors import VERDICT_CONDITIONAL, VERDICT_FAIL, VERDICT_PASS, MonitorResult, unprovable_across
from app.store import StoreUnavailable, store_holding
from app.store.held import HeldStore
from eng_common.ifc import UnreadableModel

log = logging.getLogger(__name__)

#: A clash in one of these has a move on the zone's branch that review can still undo.
ACCEPTED = ("verified", "verified_conditional")
#: In one of these too, once a later version of the model was compared with this one.
COMPARED = ("resolved", "regressed")

#: The longest move an edit may ask for: a kilometre. More is a slip of the pen, and
#: added to a branch it would round off the moves that are there.
MAX_MOVE_MM = 1_000_000.0


def _zone_clashes(db: Session, zone: Zone) -> list[Clash]:
    return list(db.execute(select(Clash).where(Clash.zone_id == zone.id)).scalars())


@dataclass
class _Bench:
    """What it takes to judge a move of a version that was run earlier."""

    coordinator: Coordinator
    store: HeldStore
    mv: ModelVersion
    model: LoadedModel
    rules: list[Any]
    access_rules: list[Any]


def _bench(db: Session, zone: Zone) -> _Bench:
    mv = db.get(ModelVersion, zone.model_version_id)
    if mv is None:
        raise NotFound("model version for this zone no longer exists")
    try:
        store = HeldStore(store_holding(mv.speckle_stream))
    except StoreUnavailable as exc:
        raise DependencyUnavailable(
            f"the moves of this run are on a Speckle server that cannot be used: {exc}", {"model_version_id": mv.id}
        ) from exc

    coordinator = Coordinator(db, store=store)
    apart = coordinator.out_of_step(mv)
    if apart:
        raise Conflict(
            "the moves kept for this model version are not the ones that were accepted, so nothing can be judged "
            "on them. Upload the model again. Versions that an earlier release reviewed can be like this.",
            {"model_version_id": mv.id, "elements": apart[:10]},
        )

    try:
        rules = load_project_rules(mv.rules_path)
        access_rules = load_access_rules(mv.rules_path)
    except RuleFileMissing as exc:
        raise Conflict(str(exc), {"model_version_id": mv.id}) from exc
    try:
        model = load_model(mv.ifc_path, cache_dir=coordinator._cache_dir(), aliases_path=mv.aliases_path)
    except UnreadableModel as exc:  # taken in before damaged files were refused, or damaged on the disk since
        raise Conflict(str(exc), {"model_version_id": mv.id}) from exc
    except OSError as exc:
        raise Conflict(
            "the IFC file of this model version cannot be read any more; upload the model again",
            {"model_version_id": mv.id},
        ) from exc
    return _Bench(coordinator, store, mv, model, rules, access_rules)


def _take_back(bench: _Bench, clash: Clash, why: str) -> list[tuple[str, Any]]:
    """Undo the accepted move of a clash, if it has one. Returns the element and itself where it stood."""
    accepted = bench.coordinator.accepted_proposal(clash)
    if accepted is None or not is_move(as_vector3(accepted.move_vector)):
        return []
    was = bench.coordinator.standing(bench.model, bench.mv).element(accepted.element_gid)
    bench.coordinator.take_back(bench.mv, clash, accepted, why)
    return [(accepted.element_gid, was)]


def _make_room(bench: _Bench, clash: Clash) -> list[tuple[str, Any]]:
    """Undo what stands for a clash, because the reviewer has a move of their own for it."""
    moved = _take_back(bench, clash, "edited by the reviewer")
    latest = bench.coordinator._latest_proposal(clash.id)
    if latest is not None:
        latest.superseded = 1
        bench.coordinator.session.flush()
    return moved


def _re_monitor(db: Session, zone: Zone, edits: list[Any], bench: _Bench) -> list[dict[str, Any]]:
    """Run the reviewer's own vectors through the full monitor set."""
    coordinator, mv = bench.coordinator, bench.mv
    plan = next((p for p in coordinator._plans_for(mv.id) if p.zone_key == zone.zone_key), None)
    if plan is None:
        raise NotFound("zone plan is not reproducible from the stored model version")

    asked: list[tuple[Any, Proposal, Clash]] = []
    for edit in edits:
        proposal = db.get(Proposal, edit.proposal_id)
        if proposal is None:
            raise NotFound(f"proposal {edit.proposal_id} does not exist")
        clash = db.get(Clash, proposal.clash_id)
        if clash is None or clash.zone_id != zone.id:
            raise BadRequest(
                "proposal does not belong to this zone",
                {"proposal_id": edit.proposal_id, "zone_id": zone.id},
            )
        if clash.a_gid == clash.b_gid:
            raise BadRequest(SAME_GLOBAL_ID, {"proposal_id": edit.proposal_id})
        if not all(abs(v) <= MAX_MOVE_MM for v in edit.move_vector):  # nor is anything that is not a number
            raise BadRequest(
                f"a move is three numbers of at most {MAX_MOVE_MM:.0f} mm", {"proposal_id": edit.proposal_id}
            )
        asked.append((edit, proposal, clash))

    # All of them first: the reviewer's moves replace these, and may need the room.
    changed: list[tuple[str, Any]] = []
    for _, proposal, clash in asked:
        changed += _make_room(bench, clash)
        proposal.superseded = 1
    db.flush()

    def judge(edited: Proposal, clash: Clash) -> tuple[str, dict[str, MonitorResult]]:
        return coordinator.judge_move(
            mv, plan, clash, edited.element_gid, as_vector3(edited.move_vector),
            coordinator.standing(bench.model, mv), bench.rules, bench.access_rules, zone.buffer_m,
        )

    made: list[tuple[Proposal, Clash, dict[str, Any]]] = []
    for edit, proposal, clash in asked:
        changed += _make_room(bench, clash)  # an earlier edit of the same clash, in this request
        edited = Proposal(
            clash_id=clash.id,
            element_gid=proposal.element_gid,
            move_type="reviewer_edit",
            move_vector=list(as_vector3(edit.move_vector)),
            rule_ids=list(proposal.rule_ids or []),
            clause_text=proposal.clause_text,
            attempt=proposal.attempt + 1,
        )
        db.add(edited)
        made.append((edited, clash, {"replaces": proposal.id}))
        changed += _settle(bench, edited, clash, judge(edited, clash), made[-1][2])

    # A move may need the room that an edit after it in the list makes.
    again = True
    while again:
        again = False
        for edited, clash, said in made:
            if edited.verdict == "rejected" and not edited.superseded:
                verdict, results = judge(edited, clash)
                if verdict != VERDICT_FAIL:
                    changed += _settle(bench, edited, clash, (verdict, results), said)
                    again = True

    return [said for _, _, said in made] + _reopened(bench, changed)


def _settle(
    bench: _Bench,
    edited: Proposal,
    clash: Clash,
    judged: tuple[str, dict[str, MonitorResult]],
    said: dict[str, Any],
) -> list[tuple[str, Any]]:
    """Put down what the monitors made of a reviewer's move, and make it if they accept it."""
    db, (verdict, results) = bench.coordinator.session, judged
    unprovable = unprovable_across(results)
    objections = [f"{n}: {r.reason}" for n, r in results.items() if r.failed]
    edited.monitor_geometry = results["geometry"].as_dict()
    edited.monitor_boundary = results["boundary"].as_dict()
    edited.monitor_integrity = results["integrity"].as_dict()
    edited.unprovable_checks = unprovable
    edited.verdict = {VERDICT_PASS: "verified", VERDICT_FAIL: "rejected"}.get(verdict, "verified_conditional")
    db.flush()
    transition(
        db,
        clash,
        entity="clash",
        to_state="escalated" if verdict == VERDICT_FAIL else edited.verdict,
        allowed=CLASH_STATES,
        actor="reviewer",
        payload={
            "reviewer_edit": True,
            "vector_mm": list(edited.move_vector),
            "verdict": verdict,
            "unprovable_checks": unprovable,
            "objections": objections,
        },
    )
    said.update(
        proposal_id=edited.id,
        clash_key=clash.clash_key,
        verdict=verdict,
        passed=verdict == VERDICT_PASS,
        unprovable_checks=unprovable,
        objections=objections,
    )
    if verdict == VERDICT_FAIL:
        return []
    bench.coordinator.commit_move(
        bench.mv, edited.element_gid, as_vector3(edited.move_vector), f"reviewer's move for {clash.clash_key}",
        {"clash_key": clash.clash_key},
    )
    return [(edited.element_gid, None)]


def _reopened(bench: _Bench, changed: list[tuple[str, Any]]) -> list[dict[str, Any]]:
    """What else is different now that these elements have moved.

    The accepted moves that do not hold any more, a merged one that holds again,
    and the clashes nothing had solved that are gone.
    """
    judged = bench.coordinator.recheck(bench.mv, changed, bench.model, bench.rules)
    cleared = bench.coordinator.clear_what_is_gone(bench.mv, bench.model, bench.rules)
    return [
        {
            "clash_key": r["clash_key"],
            "zone_id": r["zone_id"],
            "verdict": r["verdict"],
            "passed": r["verdict"] == VERDICT_PASS,
            "reopened": r["reopened"],
            "objections": r["objections"],
        }
        for r in judged
    ] + [
        {
            "clash_key": c["clash_key"],
            "zone_id": c["zone_id"],
            "verdict": VERDICT_PASS if c["state"] == "verified" else VERDICT_CONDITIONAL,
            "passed": c["state"] == "verified",
            "reopened": False,
            "cleared_by_other_moves": True,
            "unprovable_checks": c["unprovable_checks"],
            "objections": [],
        }
        for c in cleared
    ]


@contextmanager
def _packages(bench: _Bench, zone_ids: set[str]) -> Iterator[None]:
    """Write the change sets of these zones again, where there is one: they list moves that are gone.

    If the block under it fails, the files are what they were.
    """
    before: dict[Path, bytes] = {}
    try:
        for zone_id in sorted(zone_ids):
            folder = bench.coordinator.package_dir(zone_id)
            if (folder / "change_set.json").exists():
                before.update((f, f.read_bytes()) for f in folder.iterdir() if f.is_file())
                bench.coordinator.assemble_review_package(
                    bench.coordinator.session.get_one(Zone, zone_id), bench.model
                )
        yield
    except BaseException:
        for file, content in before.items():
            file.write_bytes(content)
        raise


@contextmanager
def _not_busy(db: Session) -> Iterator[None]:
    """Say that the database was held by another change, where it would only say that it is locked."""
    try:
        yield
    except OperationalError as exc:
        db.rollback()
        raise DependencyUnavailable(
            "the database is busy with another change; nothing was done, so send this again"
        ) from exc


def _alone(db: Session, zone: Zone) -> None:
    """Wait until no other review of this model version runs, and look at what it left.

    A review in one zone can reopen moves in another, so the version is what is
    held. Writing to its row holds it on both databases until the commit.
    """
    db.flush()
    with _not_busy(db):
        db.execute(
            update(ModelVersion)
            .where(ModelVersion.id == zone.model_version_id)
            .values(status=ModelVersion.status)
            .execution_options(synchronize_session=False)
        )
    db.expire_all()


def unacknowledged(db: Session, zone: Zone, acknowledged: list[str]) -> list[str]:
    """Unanswered checks on this zone's approvable proposals that were not named.

    The reviewer has to list them individually. A blanket approval is exactly
    the rubber stamp the conditional verdict exists to prevent, so an empty
    acknowledgement against a conditional zone is refused, and so is a partial
    one.
    """
    named = set(acknowledged)
    outstanding: set[str] = set()
    for clash in _zone_clashes(db, zone):
        if clash.state != "verified_conditional":
            continue
        latest = (
            db.execute(
                select(Proposal)
                .where(Proposal.clash_id == clash.id, Proposal.superseded == 0)
                .order_by(Proposal.created_at.desc(), Proposal.attempt.desc())
            )
            .scalars()
            .first()
        )
        if latest is None:
            continue
        outstanding.update(set(latest.unprovable_checks or []) - named)
    return sorted(outstanding)


def apply_review(db: Session, zone: Zone, body: ReviewIn, actor: str) -> ReviewOut:
    """Make one decision on a zone, and commit it."""
    _alone(db, zone)
    if zone.status == "merged" and body.decision != "reject":
        raise Conflict(
            "zone is already merged; reopen it with a new model version rather than re-approving",
            {"zone_status": zone.status},
        )
    re_monitored: list[dict[str, Any]] = []
    bench: _Bench | None = None
    change_set_ref: str | None = None
    approved_fully = approved_conditionally = 0

    if body.decision == "edit":
        if not body.edits:
            raise BadRequest("an edit decision must carry at least one edit")
        bench = _bench(db, zone)
        re_monitored = _re_monitor(db, zone, body.edits, bench)

    clashes = _zone_clashes(db, zone)
    affected = 0

    if body.decision == "approve":
        missing = unacknowledged(db, zone, body.acknowledge_unprovable)
        if missing:
            raise AcknowledgementRequired(
                "this zone holds proposals every monitor accepted but could not fully "
                "check. Approving them means accepting the checks this model cannot "
                "answer. List each one in acknowledge_unprovable.",
                {"unacknowledged": missing},
            )

        path = Path(get_settings().artifacts_dir) / "review" / zone.id / "change_set.json"
        change_set_ref = str(path) if path.exists() else None
        for clash in clashes:
            if clash.state not in ("verified", "verified_conditional"):
                continue
            conditional = clash.state == "verified_conditional"
            transition(
                db, clash, entity="clash", to_state="approved", allowed=CLASH_STATES,
                actor=actor,
                payload={
                    "review": "approve",
                    "verification": "conditional" if conditional else "full",
                    "acknowledged": body.acknowledge_unprovable if conditional else [],
                },
            )
            transition(
                db, clash, entity="clash", to_state="merged", allowed=CLASH_STATES,
                actor=actor, payload={"review": "approve", "branch": zone.branch},
            )
            affected += 1
            if conditional:
                approved_conditionally += 1
            else:
                approved_fully += 1
        transition(
            db, zone, entity="zone", to_state="merged", allowed=ZONE_STATES, actor=actor,
            payload={
                "decision": "approve",
                "clashes_merged": affected,
                "approved_fully": approved_fully,
                "approved_conditionally": approved_conditionally,
                "acknowledged": body.acknowledge_unprovable,
                "change_set": change_set_ref,
            },
        )

    elif body.decision == "reject":
        rejected = [c for c in clashes if c.state in (*ACCEPTED, "proposed")]
        look = Coordinator(db)
        moved = [c for c in clashes if c.state in (*ACCEPTED, *COMPARED) and look.accepted_proposal(c)]
        changed: list[tuple[str, Any]] = []
        if moved:
            bench = _bench(db, zone)
            for clash in moved:
                changed += _take_back(bench, clash, "rejected by the reviewer")
                accepted = bench.coordinator.accepted_proposal(clash)
                if accepted is not None:
                    accepted.verdict = "rejected"
        for clash in rejected:
            transition(
                db, clash, entity="clash", to_state="open", allowed=CLASH_STATES, actor=actor,
                payload={"review": "reject", "notes": body.notes},
            )
            affected += 1
        transition(
            db, zone, entity="zone", to_state="queued", allowed=ZONE_STATES, actor=actor,
            payload={"decision": "reject", "clashes_reopened": affected, "notes": body.notes},
        )
        if bench is not None:
            re_monitored = _reopened(bench, changed)

    else:  # edit
        affected = len(re_monitored)
        if zone.status != "awaiting_review":
            transition(
                db, zone, entity="zone", to_state="awaiting_review", allowed=ZONE_STATES,
                actor=actor, payload={"decision": "edit", "edits": len(body.edits)},
            )

    decision = ReviewDecision(
        zone_id=zone.id,
        reviewer=body.reviewer,
        decision=body.decision,
        change_set_ref=change_set_ref,
        notes=body.notes,
    )
    db.add(decision)
    db.flush()
    record(
        db,
        entity="review_decision",
        entity_id=decision.id,
        to_state=body.decision,
        actor=actor,
        payload={"zone_id": zone.id, "reviewer": body.reviewer, "affected": affected},
    )

    db.flush()
    with _not_busy(db):
        if bench is None:
            db.commit()
        else:
            rewritten = {zone.id} | {r["zone_id"] for r in re_monitored if "zone_id" in r}
            with _packages(bench, rewritten), bench.store.sent():
                db.commit()

    return ReviewOut(
        zone_id=zone.id,
        decision=body.decision,
        zone_status=zone.status,
        clashes_affected=affected,
        change_set_ref=change_set_ref,
        re_monitored=re_monitored,
        approved_fully=approved_fully,
        approved_conditionally=approved_conditionally,
        acknowledged=list(body.acknowledge_unprovable),
    )
