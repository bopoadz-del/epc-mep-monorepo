"""arq worker.

Geometry is minutes of CPU, so it does not belong in a request handler. The
worker exists to move that work off the web process; it does not own any of the
logic. Its one task runs :func:`app.pipeline.run_pipeline`, the function the
inline upload calls, so the background path and the inline path cannot drift.

What this module does own is the state of the job around the run. Every way a run
can end -- finished, failed, crashed, out of time, interrupted by a restart -- has
to leave the model version in a status that is true, because the client that
uploaded it is reading nothing else.
"""
from __future__ import annotations

import asyncio
import logging
import signal
import sys
from dataclasses import replace
from typing import Any

from arq import Retry
from arq.connections import RedisSettings
from redis.asyncio.retry import Retry as RedisRetry
from redis.backoff import ExponentialBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy import select
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.api.events import BUS
from app.api.redis_events import RedisEventPublisher
from app.config import get_settings
from app.db import session_scope
from app.ledger import transition
from app.models import MODEL_FINAL_STATES, MODEL_STATES, ModelVersion
from app.pipeline import record_failure
from app.worker.queue import INGEST_TASK, JOB_LIFETIME, ingest_job_id

log = logging.getLogger(__name__)

#: Longest a single run may take before it is stopped and recorded as failed.
RUN_TIMEOUT_SECONDS = 3600

#: How often a run cut off by a worker that stopped is started again. A model
#: that takes the worker down every time must not be handed to it for ever.
MAX_RUNS = 3

#: How long a job waits before its next run when the database was unavailable.
DATABASE_RETRY_SECONDS = 60

#: Time the task keeps, on top of the run itself, to write down how it ended.
BOOKKEEPING_SECONDS = 60


class IngestJobFailed(RuntimeError):
    """The run ended without a result; the reason is on the model version."""


def _set_status(model_version_id: str, to_state: str, payload: dict[str, Any]) -> str | None:
    """Move an unfinished version to ``to_state``. Returns the status it now has.

    ``None`` when the version does not exist. A finished version keeps its status.
    """
    with session_scope() as db:
        mv = db.get(ModelVersion, model_version_id)
        if mv is None:
            return None
        if mv.status not in MODEL_FINAL_STATES:
            transition(
                db,
                mv,
                entity="model_version",
                to_state=to_state,
                allowed=MODEL_STATES,
                actor="worker",
                payload=payload,
            )
        return mv.status


def _record_failure(model_version_id: str, reason: str) -> str | None:
    with session_scope() as db:
        return record_failure(db, model_version_id, reason)


def ingest_command(model_version_id: str) -> list[str]:
    return [sys.executable, "-m", "app.worker.ingest", model_version_id]


async def _stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        process.kill()
        await process.wait()


async def ingest_and_resolve(ctx: dict, model_version_id: str) -> dict[str, Any]:
    """Run the pipeline for one uploaded model version."""
    try:
        return await _ingest(model_version_id, run_number=ctx["job_try"])
    except OperationalError as exc:
        # Without the database there is no way to say how the run ended, and a
        # job that ended here would leave a status nobody is going to correct.
        log.warning("database unavailable, model version %s runs again: %s", model_version_id, exc)
        raise Retry(defer=DATABASE_RETRY_SECONDS) from exc


async def _ingest(model_version_id: str, run_number: int) -> dict[str, Any]:
    if run_number > MAX_RUNS:
        reason = f"none of {MAX_RUNS} runs of this model could be finished; the worker stopped first"
        await asyncio.to_thread(_record_failure, model_version_id, reason)
        raise IngestJobFailed(reason)

    status = await asyncio.to_thread(
        _set_status, model_version_id, "ingesting", {"run": run_number}
    )
    if status is None:
        log.warning("model version %s no longer exists; nothing to ingest", model_version_id)
    if status != "ingesting":
        return {"model_version_id": model_version_id, "status": status}

    # A session of its own, so a Ctrl-C meant for the worker reaches only the
    # worker, which then decides what becomes of the run.
    process = await asyncio.create_subprocess_exec(
        *ingest_command(model_version_id), start_new_session=True
    )
    try:
        code = await asyncio.wait_for(process.wait(), RUN_TIMEOUT_SECONDS)
        reason = _exit_reason(code)
    except TimeoutError:
        await _stop(process)
        reason = f"the run was stopped after {RUN_TIMEOUT_SECONDS} s without a result"
    except asyncio.CancelledError:
        # The worker is stopping. arq keeps the job and runs it again, so the
        # version goes back to waiting rather than claiming to be in progress.
        await _stop(process)
        await asyncio.to_thread(
            _set_status, model_version_id, "waiting", {"interrupted_run": run_number}
        )
        raise

    # A no-op for a run that recorded its own end; the record of one that could not.
    status = await asyncio.to_thread(_record_failure, model_version_id, reason)
    if status != "reviewed":
        raise IngestJobFailed(f"model version {model_version_id} is {status}: {reason}")
    return {"model_version_id": model_version_id, "status": status}


def _exit_reason(code: int) -> str:
    if code < 0:
        return f"the ingest process was killed by {signal.Signals(-code).name}"
    return f"the ingest process ended with exit code {code}"


async def startup(ctx: dict) -> None:
    settings = get_settings()
    publisher = RedisEventPublisher(settings.redis_url, settings.event_channel)
    BUS.forward_to(publisher.publish)
    ctx["events"] = publisher
    await _requeue_waiting(ctx)


async def _requeue_waiting(ctx: dict) -> None:
    """Queue every version still waiting for a run.

    The version is committed before its job is queued, so an API that stops in
    between, or a Redis that loses its queue, leaves a version waiting for a job
    that does not exist. For every other version this changes nothing: arq
    ignores a job id it already has.
    """
    try:
        waiting = await asyncio.to_thread(_waiting_versions)
    except SQLAlchemyError as exc:
        # Compose starts the worker beside the API that migrates the database.
        log.warning("could not look for uploads without a job: %s", exc)
        return
    for model_version_id in waiting:
        job = await ctx["redis"].enqueue_job(
            INGEST_TASK,
            model_version_id,
            _job_id=ingest_job_id(model_version_id),
            _expires=JOB_LIFETIME,
        )
        if job is not None:
            log.warning("model version %s was waiting without a job; queued it", model_version_id)


def _waiting_versions() -> list[str]:
    with session_scope() as db:
        return list(
            db.execute(
                select(ModelVersion.id)
                .where(ModelVersion.status == "waiting")
                .order_by(ModelVersion.ingested_at)
            ).scalars()
        )


async def shutdown(ctx: dict) -> None:
    BUS.forward_to(None)
    ctx["events"].close()


def worker_redis_settings(url: str) -> RedisSettings:
    """The queue's address, with the patience a long-running worker needs.

    By default the first command that finds the connection dropped ends the
    process. Where the API runs beside the worker that takes the API down too,
    for a Redis restart of a few seconds.
    """
    return replace(
        RedisSettings.from_dsn(url),
        retry=RedisRetry(ExponentialBackoff(cap=5, base=0.5), retries=5),
        retry_on_error=[RedisConnectionError, RedisTimeoutError, OSError],
    )


class WorkerSettings:
    """Read by ``arq app.worker.tasks.WorkerSettings``.

    arq takes the worker's options from this class's ``__dict__``, so each one
    must be a plain value: a method or staticmethod named ``redis_settings`` is
    handed to arq as the function object itself and the worker dies on start.
    The Redis address is resolved from ``MEPJ_REDIS_URL`` when the worker
    process imports this module.
    """

    functions = [ingest_and_resolve]
    queue_name = get_settings().ingest_queue
    on_startup = startup
    on_shutdown = shutdown
    # Each job is a process holding a whole meshed model. Two let a small model
    # past a large one without asking the machine for the memory of four.
    max_jobs = 2
    # One more than the task allows itself, so it is the task that ends the last
    # one: a job arq gives up on by itself never reaches the model version.
    max_tries = MAX_RUNS + 1
    job_timeout = RUN_TIMEOUT_SECONDS + BOOKKEEPING_SECONDS
    keep_result = 3600
    redis_settings = worker_redis_settings(get_settings().redis_url)
