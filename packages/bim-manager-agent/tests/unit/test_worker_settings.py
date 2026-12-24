"""The arq worker's settings class, read the way ``arq app.worker.tasks.WorkerSettings`` reads it.

arq builds its Worker from ``WorkerSettings.__dict__``. A ``redis_settings``
defined as a method reached arq as a bare staticmethod object, and the worker
died on start with ``AttributeError: 'staticmethod' object has no attribute
'host'``. These tests go through arq's own loader so that cannot come back.
"""
from __future__ import annotations

import importlib

import pytest
from arq.connections import RedisSettings
from arq.worker import Worker, create_worker, get_kwargs

from app.config import get_settings


@pytest.fixture
def worker_tasks(monkeypatch):
    """Import ``app.worker.tasks`` with MEPJ_REDIS_URL pointing at a known address."""
    monkeypatch.setenv("MEPJ_REDIS_URL", "redis://redis.invalid:6390/2")
    get_settings.cache_clear()
    import app.worker.tasks as tasks

    tasks = importlib.reload(tasks)
    yield tasks
    monkeypatch.undo()
    get_settings.cache_clear()
    importlib.reload(tasks)
    get_settings.cache_clear()


def test_redis_settings_come_from_mepj_redis_url(worker_tasks):
    kwargs = get_kwargs(worker_tasks.WorkerSettings)
    redis = kwargs["redis_settings"]
    assert isinstance(redis, RedisSettings)
    assert (redis.host, redis.port, redis.database) == ("redis.invalid", 6390, 2)


def test_arq_builds_a_worker_with_exactly_the_task_the_api_enqueues(worker_tasks):
    from app.worker.queue import INGEST_TASK

    worker = create_worker(worker_tasks.WorkerSettings)
    assert isinstance(worker, Worker)
    assert set(worker.functions) == {INGEST_TASK}
    assert worker.queue_name == get_settings().ingest_queue
    assert worker.redis_settings is worker_tasks.WorkerSettings.redis_settings
