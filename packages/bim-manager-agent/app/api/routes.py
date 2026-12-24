"""The HTTP surface."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import events
from app.api.auth import Principal, authenticate, issue_key
from app.api.errors import (
    BadRequest,
    Conflict,
    ErrorBody,
    Forbidden,
    IngestFailed,
    NotFound,
    UnprocessableModel,
)
from app.api.schemas import (
    ClashOut,
    DiffOut,
    HealthOut,
    IngestOut,
    IngestQueued,
    KeyIssued,
    ModelVersionOut,
    ProjectIn,
    ProjectOut,
    ProposalOut,
    ReviewIn,
    ReviewOut,
    ZoneOut,
)
from app.api.uploads import StoredUpload, store_upload
from app.config import get_settings
from app.db import get_db
from app.kit.engine import NothingToJudge
from app.models import (
    CLASH_STATES,
    SOURCE_FILENAME,
    ZONE_STATES,
    ApiKey,
    Clash,
    ModelVersion,
    Project,
    Proposal,
    ReviewDecision,
    Zone,
)
from app.paths import VENDOR_LOCK
from app.pipeline import failure_reason, run_pipeline
from app.worker.queue import enqueue_ingest
from eng_common.ifc import UnreadableModel

log = logging.getLogger(__name__)
router = APIRouter()


# -- helpers --------------------------------------------------------------
def _get_project(db: Session, project_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise NotFound(f"project {project_id} does not exist")
    return project


def _get_model_version(db: Session, version_id: str, principal: Principal) -> ModelVersion:
    mv = db.get(ModelVersion, version_id)
    if mv is None:
        raise NotFound(f"model version {version_id} does not exist")
    principal.require_project(mv.project_id)
    return mv


def _get_zone(db: Session, zone_id: str, principal: Principal) -> Zone:
    zone = db.get(Zone, zone_id)
    if zone is None:
        raise NotFound(f"zone {zone_id} does not exist")
    mv = db.get(ModelVersion, zone.model_version_id)
    if mv is not None:
        principal.require_project(mv.project_id)
    return zone


# -- projects and keys ----------------------------------------------------
@router.post("/projects", response_model=ProjectOut, status_code=201, tags=["projects"])
def create_project(
    body: ProjectIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> ProjectOut:
    principal.require_operator()
    project = Project(name=body.name)
    db.add(project)
    db.commit()
    return ProjectOut(id=project.id, name=project.name, created_at=project.created_at)


@router.post("/projects/{project_id}/keys", response_model=KeyIssued, status_code=201, tags=["projects"])
def create_key(
    project_id: str,
    label: str = Form(default=""),
    role: str = Form(default="reviewer"),
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> KeyIssued:
    principal.require_operator()
    project = _get_project(db, project_id)
    plaintext = issue_key(db, project, label=label, role=role)
    db.commit()
    return KeyIssued(key=plaintext, role=role, label=label)


# -- models ---------------------------------------------------------------
@router.post(
    "/projects/{project_id}/models",
    response_model=IngestOut,
    status_code=201,
    tags=["models"],
    responses={
        201: {"description": "Judged in the request; the zones are ready to read."},
        202: {
            "model": IngestQueued,
            "description": "background=true: stored and checked, waiting for the worker.",
        },
        422: {
            "description": "Not a model this service can judge, or a malformed request.",
            "content": {
                "application/json": {
                    "schema": {
                        "anyOf": [
                            {"$ref": "#/components/schemas/ErrorBody"},
                            {"$ref": "#/components/schemas/HTTPValidationError"},
                        ]
                    }
                }
            },
        },
        500: {"model": ErrorBody, "description": "The run failed; the model version says why."},
        503: {
            "model": ErrorBody,
            "description": "background=true and the job queue is unreachable; nothing was kept.",
        },
    },
)
def upload_model(
    project_id: str,
    ifc: UploadFile = File(...),
    programme: UploadFile | None = File(default=None),
    aliases: UploadFile | None = File(default=None),
    parent_id: str | None = Form(default=None),
    background: bool = Form(default=False),
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> IngestOut | JSONResponse:
    principal.require_operator()
    principal.require_project(project_id)
    project = _get_project(db, project_id)

    if parent_id is not None:
        parent = db.get(ModelVersion, parent_id)
        if parent is None or parent.project_id != project.id:
            raise NotFound(f"model version {parent_id} does not exist in this project")

    upload = store_upload(Path(get_settings().upload_dir) / project.id, ifc, programme, aliases)
    mv = ModelVersion(
        project_id=project.id,
        ifc_sha256=upload.ifc_sha256,
        ifc_path=str(upload.ifc),
        programme_path=str(upload.programme) if upload.programme else None,
        aliases_path=str(upload.aliases) if upload.aliases else None,
        parent_id=parent_id,
        status="waiting" if background else "ingesting",
        stats={SOURCE_FILENAME: upload.source_filename},
    )
    try:
        db.add(mv)
        db.commit()
    except Exception:
        db.rollback()
        upload.discard()
        raise

    if background:
        return _queue_ingest(db, mv, upload)

    version_id = mv.id
    try:
        result = run_pipeline(db, mv)
    except (UnreadableModel, NothingToJudge) as exc:
        # The run worked; the file is what has to change. The version stays, as
        # for every run that ended without a result, and says why.
        raise UnprocessableModel(
            str(exc),
            {
                "filename": upload.source_filename,
                "model_version_id": version_id,
                "reason": failure_reason(exc),
            },
        ) from exc
    except Exception as exc:
        log.exception("ingest of model version %s failed", version_id)
        reason = failure_reason(exc)
        raise IngestFailed(
            f"the model could not be judged: {reason}",
            {"model_version_id": version_id, "reason": reason},
        ) from exc
    db.refresh(mv)

    return IngestOut(
        model_version=_mv_out(mv),
        zones_created=result.zones_created,
        clashes_created=result.clashes_created,
        joints_excluded=result.joints_excluded,
        pairs_admitted=result.pairs_admitted,
        boundary_owned=result.boundary_owned,
        proposals_verified=result.proposals_verified,
        proposals_conditional=result.proposals_conditional,
        provable_check_ratio=result.provable_check_ratio,
    )


def _queue_ingest(db: Session, mv: ModelVersion, upload: StoredUpload) -> JSONResponse:
    """Hand a committed version to the worker, or take the whole upload back.

    The commit comes first because the worker may pick the job up before this
    function returns. So a queue that cannot take the job leaves a row behind,
    and that row has to go: it would read "waiting" with nothing coming.
    """
    try:
        job_id = enqueue_ingest(mv.id)
    except Exception:
        db.delete(mv)
        db.commit()
        upload.discard()
        raise
    # Read back: a quick worker may have started on it already.
    db.refresh(mv)
    queued = IngestQueued(model_version=_mv_out(mv), job_id=job_id)
    return JSONResponse(status_code=202, content=queued.model_dump(mode="json"))


def _mv_out(mv: ModelVersion) -> ModelVersionOut:
    return ModelVersionOut(
        id=mv.id,
        project_id=mv.project_id,
        ifc_sha256=mv.ifc_sha256,
        element_count=mv.element_count,
        status=mv.status,
        speckle_stream=mv.speckle_stream,
        ingested_at=mv.ingested_at,
        stats=mv.stats or {},
    )


@router.get("/models/{version_id}", response_model=ModelVersionOut, tags=["models"])
def get_model(
    version_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> ModelVersionOut:
    return _mv_out(_get_model_version(db, version_id, principal))


@router.get("/models/{version_id}/zones", response_model=list[ZoneOut], tags=["zones"])
def list_zones(
    version_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> list[ZoneOut]:
    _get_model_version(db, version_id, principal)
    zones = db.execute(
        select(Zone).where(Zone.model_version_id == version_id).order_by(Zone.priority.desc())
    ).scalars()
    return [
        ZoneOut(
            id=z.id,
            zone_key=z.zone_key,
            level=z.level,
            grid_cell=z.grid_cell,
            buffer_m=z.buffer_m,
            congestion=z.congestion,
            programme_rank=z.programme_rank,
            priority=z.priority,
            status=z.status,
            element_count=z.element_count,
            dedicated_reason=z.dedicated_reason,
            branch=z.branch,
        )
        for z in zones
    ]


@router.get("/zones/{zone_id}/clashes", response_model=list[ClashOut], tags=["zones"])
def list_clashes(
    zone_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> list[ClashOut]:
    zone = _get_zone(db, zone_id, principal)
    clashes = db.execute(
        select(Clash).where(Clash.zone_id == zone.id).order_by(Clash.resolution_rank, Clash.clash_key)
    ).scalars()
    return [
        ClashOut(
            id=c.id,
            clash_key=c.clash_key,
            a_gid=c.a_gid,
            b_gid=c.b_gid,
            kind=c.kind,
            depth_or_gap_mm=c.depth_or_gap_mm,
            systems=list(c.systems or []),
            state=c.state,
            attempts=c.attempts,
            owner=c.owner,
            rule_id=c.rule_id,
            required_gap_mm=c.required_gap_mm,
            note=c.note,
        )
        for c in clashes
    ]


@router.get("/zones/{zone_id}/proposals", response_model=list[ProposalOut], tags=["zones"])
def list_proposals(
    zone_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> list[ProposalOut]:
    zone = _get_zone(db, zone_id, principal)
    rows = db.execute(
        select(Proposal)
        .join(Clash, Clash.id == Proposal.clash_id)
        .where(Clash.zone_id == zone.id)
        .order_by(Proposal.created_at)
    ).scalars()
    return [
        ProposalOut(
            id=p.id,
            clash_id=p.clash_id,
            element_gid=p.element_gid,
            move_type=p.move_type,
            move_vector=[float(v) for v in (p.move_vector or [])],
            rule_ids=list(p.rule_ids or []),
            clause_text=p.clause_text,
            verdict=p.verdict,
            attempt=p.attempt,
            monitor_geometry=p.monitor_geometry,
            monitor_boundary=p.monitor_boundary,
            monitor_integrity=p.monitor_integrity,
            unprovable_checks=list(p.unprovable_checks or []),
            created_at=p.created_at,
        )
        for p in rows
    ]


# -- review ---------------------------------------------------------------
@router.post("/zones/{zone_id}/review", response_model=ReviewOut, tags=["review"])
def review_zone(
    zone_id: str,
    body: ReviewIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> ReviewOut:
    from app.review import apply_review

    zone = _get_zone(db, zone_id, principal)
    if zone.status == "merged" and body.decision != "reject":
        raise Conflict(
            "zone is already merged; reopen it with a new model version rather than re-approving",
            {"zone_status": zone.status},
        )
    result = apply_review(db, zone, body, actor=principal.name())
    db.commit()
    return result


@router.get("/zones/{zone_id}/change_set.json", tags=["review"])
def get_change_set(
    zone_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
):
    zone = _get_zone(db, zone_id, principal)
    path = Path(get_settings().artifacts_dir) / "review" / zone.id / "change_set.json"
    if not path.exists():
        raise NotFound(
            "no change set for this zone yet; it is produced when the zone reaches review",
            {"zone_status": zone.status},
        )
    return json.loads(path.read_text(encoding="utf-8"))


@router.get("/zones/{zone_id}/bcf.zip", tags=["review"])
def get_bcf(
    zone_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> FileResponse:
    zone = _get_zone(db, zone_id, principal)
    path = Path(get_settings().artifacts_dir) / "review" / zone.id / "issues.bcfzip"
    if not path.exists():
        raise NotFound("no BCF for this zone yet", {"zone_status": zone.status})
    return FileResponse(
        path, media_type="application/octet-stream", filename=f"{zone.zone_key}.bcfzip"
    )


@router.get("/models/{version_id}/diff/{previous_id}", response_model=DiffOut, tags=["models"])
def diff_models(
    version_id: str,
    previous_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> DiffOut:
    from app.agents.coordinator import Coordinator

    current = _get_model_version(db, version_id, principal)
    previous = _get_model_version(db, previous_id, principal)
    if current.id == previous.id:
        raise BadRequest("a model version cannot be diffed against itself")
    for version in (current, previous):
        # A version without a result has no clashes, which would read as every one resolved.
        if version.status != "reviewed":
            raise Conflict(
                f"model version {version.id} is {version.status}, not reviewed, so there is nothing to compare",
                {"model_version_id": version.id, "status": version.status},
            )

    result = Coordinator(db).diff_against(current, previous)
    db.commit()
    return DiffOut(**result.as_dict())


# -- events ---------------------------------------------------------------
def subscribable_topic(
    topic: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(authenticate),
) -> str:
    """The topic, once the key is known to be allowed to hear it.

    A topic is the id of a model version or of a zone, and belongs to the project
    that one belongs to. ``*`` belongs to no project, so only the principal that
    has none may listen to it.
    """
    if topic == events.ALL_TOPICS:
        if principal.project_id is not None:
            raise Forbidden("only the bootstrap operator may subscribe to every topic")
    elif db.get(ModelVersion, topic) is not None:
        _get_model_version(db, topic, principal)
    elif db.get(Zone, topic) is not None:
        _get_zone(db, topic, principal)
    else:
        raise NotFound(f"no model version or zone has the id {topic}")
    # The stream outlives this check by hours, and the session is only closed
    # after it. Ending the transaction gives the connection back to the pool.
    db.rollback()
    return topic


@router.get("/events/{topic}", tags=["events"])
async def event_stream(topic: str = Depends(subscribable_topic)):
    return StreamingResponse(
        events.stream(topic),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# -- health ---------------------------------------------------------------
@router.get("/health", response_model=HealthOut, tags=["ops"])
def health(db: Session = Depends(get_db)) -> HealthOut:
    from sqlalchemy import text

    from app.blocks.geometry_engine import exact_backend_available
    from app.store import store_status

    settings = get_settings()
    try:
        db.execute(text("select 1"))
        database = "ok"
    except Exception as exc:  # a service that says ok with no database is lying
        database = f"unavailable: {exc}"

    lock_path = VENDOR_LOCK
    vendored: dict[str, Any] = {"pinned": False}
    if lock_path.exists():
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        vendored = {"pinned": True, "sha": lock["sha"], "files": len(lock["files"])}

    # The most recent run's ratio, so an operator can see at a glance how much of
    # what this service last reported as accepted was actually checkable.
    ratio = None
    try:
        latest = db.execute(
            select(ModelVersion).order_by(ModelVersion.ingested_at.desc()).limit(1)
        ).scalars().first()
        if latest is not None:
            ratio = (latest.stats or {}).get("verdicts", {}).get("provable_check_ratio")
    except Exception:  # a health endpoint must not fail on a reporting extra
        ratio = None

    return HealthOut(
        status="ok" if database == "ok" else "degraded",
        build_sha=settings.build_sha,
        provable_check_ratio=ratio,
        database=database,
        store=store_status(settings),
        exact_geometry_backend=exact_backend_available(),
        vendored_kit=vendored,
        verification={
            "verdicts": ["verified", "verified_conditional"],
            "note": (
                "verified means every check of all three monitors passed. "
                "verified_conditional means no monitor objected and at least one "
                "check could not be answered by the model; approving one requires "
                "acknowledging each unanswered check by name."
            ),
        },
    )


__all__ = ["router", "ApiKey", "CLASH_STATES", "ReviewDecision", "ZONE_STATES"]
