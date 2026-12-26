"""The whole run, in the order the coordinator defines it.

This is one function on purpose. The pipeline is the part of the system where
order is load-bearing -- zones must exist before clashes can be assigned to
them, boundary clashes must be arbitrated after the zones that own them have
proposed something, and review packages must be built after arbitration or they
will quote verdicts that arbitration went on to overturn. Spreading that order
across HTTP handlers and worker callbacks would make it a property of the
deployment rather than of the code.

The arq worker's ingest process calls this same function. There is no second
implementation of the sequence for the background path, because two
implementations of an ordering constraint is one implementation and one bug
waiting.

A run is one transaction. It commits whole, or it rolls back whole and leaves
the model version ``failed`` with the reason written down: a version still
reading ``ingesting`` after its run has died is a client waiting for ever.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.coordinator import Coordinator, load_project_rules
from app.agents.results import IngestResult
from app.api.events import BUS
from app.config import Settings, get_settings
from app.kit.engine import load_model
from app.ledger import transition
from app.models import (
    MODEL_FINAL_STATES,
    MODEL_STATES,
    Clash,
    ModelVersion,
    Proposal,
    Zone,
)

log = logging.getLogger(__name__)


#: An exception's text can carry a whole SQL statement. The reason kept in the
#: ledger is its first line, up to this many characters.
MAX_REASON = 500


def _emit(topic: str, event: str, **data: Any) -> None:
    BUS.publish(topic, event, data)


def failure_reason(exc: BaseException) -> str:
    """One line saying what went wrong, for the ledger, the stats and the client."""
    lines = str(exc).strip().splitlines()
    detail = f": {lines[0][:MAX_REASON]}" if lines else ""
    return f"{type(exc).__name__}{detail}"


def record_failure(db: Session, model_version_id: str, reason: str) -> str | None:
    """Mark a run that did not finish as ``failed``, and commit that.

    Returns the version's status afterwards, or ``None`` when there is no such
    version. A run that already reached an end keeps it: the worker calls this
    for an ingest process that died, and a process may die after it has recorded
    its own failure or committed its result.
    """
    model_version = db.get(ModelVersion, model_version_id)
    if model_version is None:
        return None
    if model_version.status in MODEL_FINAL_STATES:
        return model_version.status
    model_version.stats = {**(model_version.stats or {}), "failure": {"reason": reason}}
    transition(
        db,
        model_version,
        entity="model_version",
        to_state="failed",
        allowed=MODEL_STATES,
        payload={"reason": reason},
    )
    db.commit()
    _emit(model_version_id, "run.failed", model_version_id=model_version_id, reason=reason)
    return model_version.status


def run_pipeline(
    db: Session,
    model_version: ModelVersion,
    programme_csv: str | Path | None = None,
    rules_path: str | Path | None = None,
    aliases_path: str | Path | None = None,
    settings: Settings | None = None,
    store: Any = None,
    monitors: list[Any] | None = None,
    top_n: int | None = None,
) -> IngestResult:
    """Judge ``model_version``, already committed by the caller, and commit the result.

    Whatever stops the run is recorded on the version and then raised again, so
    a caller can neither miss the failure nor leave the version half done.
    """
    model_version_id = model_version.id
    try:
        ingest = _run_steps(
            db,
            model_version,
            programme_csv=programme_csv,
            rules_path=rules_path,
            aliases_path=aliases_path,
            settings=settings or get_settings(),
            store=store,
            monitors=monitors,
            top_n=top_n,
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        record_failure(db, model_version_id, failure_reason(exc))
        raise
    # After the commit, not before: a client reads the zones the moment it sees
    # this event, and until the commit there are none to read.
    _emit(
        model_version_id,
        "run.complete",
        model_version_id=model_version_id,
        verified=ingest.proposals_verified,
        verified_conditional=ingest.proposals_conditional,
        provable_check_ratio=ingest.provable_check_ratio,
    )
    return ingest


def _run_steps(
    db: Session,
    model_version: ModelVersion,
    *,
    programme_csv: str | Path | None,
    rules_path: str | Path | None,
    aliases_path: str | Path | None,
    settings: Settings,
    store: Any,
    monitors: list[Any] | None,
    top_n: int | None,
) -> IngestResult:
    coordinator = Coordinator(db, settings=settings, store=store, monitors=monitors)
    topic = model_version.id

    _emit(topic, "ingest.started", model_version_id=model_version.id, sha256=model_version.ifc_sha256)
    ingest = coordinator.ingest(
        model_version,
        programme_csv=programme_csv,
        rules_path=rules_path,
        aliases_path=aliases_path,
    )
    db.flush()
    _emit(
        topic,
        "ingest.complete",
        zones=ingest.zones_created,
        clashes=ingest.clashes_created,
        joints_excluded=ingest.joints_excluded,
        boundary_owned=ingest.boundary_owned,
    )

    rules = load_project_rules(model_version.rules_path)
    model = load_model(
        model_version.ifc_path,
        cache_dir=coordinator._cache_dir(),
        aliases_path=model_version.aliases_path,
    )

    limit = top_n if top_n is not None else settings.worker_concurrency
    zones = coordinator.zones_by_priority(model_version.id, limit=limit)
    _emit(topic, "dispatch", zones=[z.zone_key for z in zones], concurrency=limit)

    for zone in zones:
        _emit(topic, "zone.started", zone_id=zone.id, zone_key=zone.zone_key, priority=zone.priority)
        result = coordinator.resolve_zone(zone, model, rules)
        db.flush()
        _emit(
            topic,
            "zone.resolved",
            zone_id=zone.id,
            zone_key=zone.zone_key,
            verified=result.verified,
            escalated=result.escalated,
            handed_to_coordinator=result.handed_to_coordinator,
            resolve_rate=result.resolve_rate,
        )

    # Boundary clashes that a zone proposed but was not allowed to commit.
    pending = list(
        db.execute(
            select(Clash).where(
                Clash.model_version_id == model_version.id,
                Clash.owner == "coordinator",
                Clash.state == "proposed",
            )
        ).scalars()
    )
    for clash in pending:
        verdict = coordinator.arbitrate(clash, model, rules)
        db.flush()
        _emit(
            topic,
            "arbitrated",
            clash_key=clash.clash_key,
            committed=verdict.committed,
            reason=verdict.reason,
            zones=verdict.zones_checked,
            rebased=verdict.rebase_enqueued,
        )

    coordinator.clear_what_is_gone(model_version, model, rules)

    for zone in db.execute(
        select(Zone).where(
            Zone.model_version_id == model_version.id, Zone.status == "awaiting_review"
        )
    ).scalars():
        package = coordinator.assemble_review_package(zone, model)
        db.flush()
        _emit(topic, "review.ready", zone_id=zone.id, zone_key=zone.zone_key, **package)

    _tally_verdicts(db, model_version, ingest)
    transition(
        db,
        model_version,
        entity="model_version",
        to_state="reviewed",
        allowed=MODEL_STATES,
        payload=model_version.stats["verdicts"],
    )
    return ingest


def _tally_verdicts(db: Session, model_version: ModelVersion, ingest: IngestResult) -> None:
    """Count what was verified outright against what was merely not objected to.

    Reported separately and never summed. A single "resolved" number would put
    back exactly the conflation the conditional verdict removes, one level up
    from where it was removed.
    """
    proposals = list(
        db.execute(
            select(Proposal)
            .join(Clash, Clash.id == Proposal.clash_id)
            .where(Clash.model_version_id == model_version.id, Proposal.superseded == 0)
        ).scalars()
    )
    ingest.proposals_verified = sum(1 for p in proposals if p.verdict == "verified")
    ingest.proposals_conditional = sum(
        1 for p in proposals if p.verdict == "verified_conditional"
    )

    checked = unprovable = 0
    for proposal in proposals:
        for field_name in ("monitor_geometry", "monitor_boundary", "monitor_integrity"):
            payload = getattr(proposal, field_name) or {}
            checks = payload.get("checks") or []
            checked += len(checks)
            unprovable += sum(1 for c in checks if c.get("status") == "unprovable")
    ingest.provable_check_ratio = (
        round((checked - unprovable) / checked, 4) if checked else None
    )
    stats = dict(model_version.stats or {})
    stats["verdicts"] = {
        "proposals_verified": ingest.proposals_verified,
        "proposals_conditional": ingest.proposals_conditional,
        "provable_check_ratio": ingest.provable_check_ratio,
        "checks_run": checked,
        "checks_unprovable": unprovable,
    }
    model_version.stats = stats
