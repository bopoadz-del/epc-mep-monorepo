"""Putting work on the worker's queue.

The API side of the arq queue, and the one place both sides take the task's name,
its queue and its job id from: a name spelled twice is a job that is enqueued and
never picked up.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta

from arq.connections import RedisSettings, create_pool
from redis.exceptions import RedisError

from app.api.errors import DependencyUnavailable
from app.config import get_settings

INGEST_TASK = "ingest_and_resolve"

#: A client is waiting for the answer, so Redis gets this long to take the job.
ENQUEUE_TIMEOUT_SECONDS = 5.0

#: How long a job may wait for a worker before Redis forgets it.
JOB_LIFETIME = timedelta(days=7)


def ingest_job_id(model_version_id: str) -> str:
    """One job per model version: arq refuses a second one under the same id."""
    return f"ingest-{model_version_id}"


def enqueue_ingest(model_version_id: str) -> str:
    """Queue the background run of a committed model version. Returns the job id.

    Called from a request handler's thread, which has no event loop of its own,
    so the connection lives exactly as long as the call.
    """
    try:
        asyncio.run(asyncio.wait_for(_enqueue(model_version_id), ENQUEUE_TIMEOUT_SECONDS))
    except (RedisError, OSError) as exc:
        raise DependencyUnavailable(
            "the job queue cannot be reached, so nothing was queued. Try again later, or "
            "upload without background=true to have the model judged in the request.",
            {"dependency": "redis"},
        ) from exc
    return ingest_job_id(model_version_id)


async def _enqueue(model_version_id: str) -> None:
    settings = get_settings()
    redis = await create_pool(
        # One attempt: retrying is for the worker, which has nobody waiting on it.
        replace(RedisSettings.from_dsn(settings.redis_url), conn_retries=0),
        default_queue_name=settings.ingest_queue,
    )
    try:
        # None means the job is already there, which is the state asked for.
        await redis.enqueue_job(
            INGEST_TASK,
            model_version_id,
            _job_id=ingest_job_id(model_version_id),
            _expires=JOB_LIFETIME,
        )
    finally:
        await redis.aclose()
