"""What becomes of a background run: every way it can end leaves a true status.

Each test calls the arq task itself, with the job context arq gives it, and most
let it start its real ingest process. No Redis is needed for that: progress
events are the only thing a run sends there, and a run does without them.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time

import pytest
from arq import Retry
from arq.connections import create_pool
from sqlalchemy.exc import OperationalError

from app.ledger import history
from app.models import ModelVersion
from app.worker import tasks
from app.worker.queue import INGEST_TASK, ingest_job_id
from tests.conftest import GENERATED
from tests.unit.test_uploads import NOTHING_TO_JUDGE

UNPARSABLE = b"ISO-10303-21;\nHEADER;garbage;\nDATA;\n#1=foo\nEND-ISO-10303-21;\n"


@pytest.fixture
def waiting(db, project, no_redis):
    """Commit a version the way a background upload leaves it."""

    def make(ifc_path=GENERATED / "gravity_trap.ifc", status="waiting") -> str:
        mv = ModelVersion(
            project_id=project.id, ifc_sha256="0" * 64, ifc_path=str(ifc_path), status=status
        )
        db.add(mv)
        db.commit()
        return mv.id

    return make


def _version(db, version_id: str) -> ModelVersion:
    db.expire_all()
    return db.get(ModelVersion, version_id)


def _path(db, version_id: str) -> list[str]:
    return [e.to_state for e in history(db, "model_version", version_id) if e.from_state]


def _python(monkeypatch, code: str) -> None:
    """Have the task start ``code`` instead of the ingest process."""
    monkeypatch.setattr(tasks, "ingest_command", lambda version_id: [sys.executable, "-c", code])


def _no_process(monkeypatch) -> None:
    def refuse(version_id: str) -> list[str]:
        raise AssertionError(f"a run of {version_id} was started")

    monkeypatch.setattr(tasks, "ingest_command", refuse)


async def test_a_run_ends_reviewed_and_the_worker_stays_responsive_meanwhile(db, waiting):
    version_id = waiting()
    gaps: list[float] = []

    async def tick() -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.01)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    started = time.monotonic()
    ticking = asyncio.create_task(tick())
    result = await tasks.ingest_and_resolve({"job_try": 1}, version_id)
    ticking.cancel()

    assert result == {"model_version_id": version_id, "status": "reviewed"}
    mv = _version(db, version_id)
    assert mv.status == "reviewed" and mv.element_count > 0
    assert _path(db, version_id) == ["ingesting", "queued", "reviewed"]
    # The run took far longer than any pause the loop saw.
    assert max(gaps) < 0.5 * (time.monotonic() - started)


async def test_a_run_that_fails_ends_failed_with_the_pipelines_own_reason(db, waiting, tmp_path):
    broken = tmp_path / "broken.ifc"
    broken.write_bytes(UNPARSABLE)
    version_id = waiting(broken)

    with pytest.raises(tasks.IngestJobFailed):
        await tasks.ingest_and_resolve({"job_try": 1}, version_id)

    mv = _version(db, version_id)
    assert mv.status == "failed"
    assert "Unable to parse IFC SPF header" in mv.stats["failure"]["reason"]
    assert _path(db, version_id) == ["ingesting", "failed"], "one failure, recorded once"


async def test_a_model_with_nothing_to_judge_ends_failed_and_not_reviewed(db, waiting, tmp_path):
    empty = tmp_path / "empty.ifc"
    empty.write_bytes(NOTHING_TO_JUDGE["no elements"])
    version_id = waiting(empty)

    with pytest.raises(tasks.IngestJobFailed):
        await tasks.ingest_and_resolve({"job_try": 1}, version_id)

    mv = _version(db, version_id)
    assert mv.status == "failed"
    assert "nothing was judged" in mv.stats["failure"]["reason"]
    assert _path(db, version_id) == ["ingesting", "failed"]


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("import os, signal; os.kill(os.getpid(), signal.SIGSEGV)", "killed by SIGSEGV"),
        ("import os, signal; os.kill(os.getpid(), signal.SIGKILL)", "killed by SIGKILL"),
        ("raise SystemExit(7)", "ended with exit code 7"),
    ],
)
async def test_a_process_that_dies_without_a_word_is_a_failed_run(
    db, waiting, monkeypatch, code, reason
):
    _python(monkeypatch, code)
    version_id = waiting()
    with pytest.raises(tasks.IngestJobFailed, match=reason):
        await tasks.ingest_and_resolve({"job_try": 1}, version_id)
    mv = _version(db, version_id)
    assert mv.status == "failed"
    assert reason in mv.stats["failure"]["reason"]


def _pid_from(path) -> int:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if path.exists() and path.read_text():
            return int(path.read_text())
        time.sleep(0.02)
    raise AssertionError("the process never started")


def _sleeper(path) -> str:
    return f"import os, time; open({str(path)!r}, 'w').write(str(os.getpid())); time.sleep(60)"


async def test_a_run_past_its_time_is_stopped_and_failed(db, waiting, monkeypatch, tmp_path):
    _python(monkeypatch, _sleeper(tmp_path / "pid"))
    monkeypatch.setattr(tasks, "RUN_TIMEOUT_SECONDS", 1.5)
    version_id = waiting()

    with pytest.raises(tasks.IngestJobFailed, match="stopped after 1.5 s"):
        await tasks.ingest_and_resolve({"job_try": 1}, version_id)

    assert _version(db, version_id).status == "failed"
    with pytest.raises(ProcessLookupError):  # nothing is left to commit a result later
        os.kill(_pid_from(tmp_path / "pid"), 0)


async def test_a_worker_told_to_stop_puts_the_model_back_in_the_queue(
    db, waiting, monkeypatch, tmp_path
):
    _python(monkeypatch, _sleeper(tmp_path / "pid"))
    version_id = waiting()
    job = asyncio.create_task(tasks.ingest_and_resolve({"job_try": 1}, version_id))
    pid = await asyncio.to_thread(_pid_from, tmp_path / "pid")
    assert _version(db, version_id).status == "ingesting"

    job.cancel()
    with pytest.raises(asyncio.CancelledError):  # which is what makes arq keep the job
        await job

    assert _version(db, version_id).status == "waiting"
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_a_model_that_never_gets_through_is_given_up_on(db, waiting, monkeypatch):
    _no_process(monkeypatch)
    version_id = waiting(status="ingesting")

    with pytest.raises(tasks.IngestJobFailed, match="none of 3 runs"):
        await tasks.ingest_and_resolve({"job_try": tasks.MAX_RUNS + 1}, version_id)

    assert "none of 3 runs" in _version(db, version_id).stats["failure"]["reason"]
    # arq fails a job past its own limit without calling the task at all.
    assert tasks.WorkerSettings.max_tries > tasks.MAX_RUNS


@pytest.mark.parametrize("status", ["reviewed", "failed"])
async def test_a_finished_model_is_not_run_again(db, waiting, monkeypatch, status):
    _no_process(monkeypatch)
    version_id = waiting(status=status)
    result = await tasks.ingest_and_resolve({"job_try": 2}, version_id)
    assert result == {"model_version_id": version_id, "status": status}
    assert _path(db, version_id) == []


async def test_a_job_whose_model_is_gone_ends_quietly(db, no_redis, monkeypatch):
    _no_process(monkeypatch)
    result = await tasks.ingest_and_resolve({"job_try": 1}, "f" * 32)
    assert result == {"model_version_id": "f" * 32, "status": None}


async def test_a_job_without_a_database_is_tried_again_later(monkeypatch):
    def unreachable(*_):
        raise OperationalError("select 1", {}, Exception("connection refused"))

    monkeypatch.setattr(tasks, "_set_status", unreachable)
    with pytest.raises(Retry) as retry:
        await tasks.ingest_and_resolve({"job_try": 1}, "f" * 32)
    assert retry.value.defer_score == tasks.DATABASE_RETRY_SECONDS * 1000


class _RecordingQueue:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, str, str]] = []

    async def enqueue_job(self, task: str, version_id: str, *, _job_id: str, _expires) -> None:
        self.jobs.append((task, version_id, _job_id))


async def test_a_starting_worker_queues_the_uploads_still_waiting(db, waiting):
    lost = [waiting(), waiting()]
    waiting(status="reviewed")
    waiting(status="ingesting")
    queue = _RecordingQueue()
    ctx = {"redis": queue}

    await tasks.startup(ctx)
    await tasks.shutdown(ctx)

    assert queue.jobs == [(INGEST_TASK, v, ingest_job_id(v)) for v in lost]


async def test_a_worker_started_before_the_migrations_still_starts(settings, no_redis):
    from app.db import reset_engine

    reset_engine()  # a database file with no tables in it
    queue = _RecordingQueue()
    ctx = {"redis": queue}
    try:
        await tasks.startup(ctx)
        await tasks.shutdown(ctx)
    finally:
        reset_engine()
    assert queue.jobs == []


async def test_the_workers_connection_outlives_a_dropped_one(live_redis, redis_proxy):
    async with redis_proxy(live_redis) as proxy:
        pool = await create_pool(tasks.worker_redis_settings(proxy.url))
        try:
            await pool.ping()
            await proxy.interrupt(seconds=1.0)
            assert await pool.ping() is True
        finally:
            await pool.aclose()


@pytest.mark.parametrize("fixture", ["arbitration_trap.ifc", "gravity_trap.ifc"])
def test_a_second_run_is_not_judged_against_the_moves_of_an_interrupted_one(
    db, project, settings, store, monkeypatch, fixture
):
    """The ledger rolls an interrupted run back. The store's commits stay behind."""
    from app.agents.coordinator import Coordinator
    from app.pipeline import run_pipeline
    from tests.conftest import make_model_version

    class Interrupted(BaseException):
        """What a stopped process looks like to the code it stops: nothing handles it."""

    def moves(mv: ModelVersion) -> dict[str, dict]:
        keys = [z.zone_key for z in mv.zones]
        return {k: h.offsets for k, h in store.heads(mv.speckle_stream, keys).items()}

    def interrupt(self, zone, model):
        raise Interrupted

    clean = make_model_version(db, project, GENERATED / fixture)
    run_pipeline(db, clean, store=store)

    repeated = make_model_version(db, project, GENERATED / fixture)
    with monkeypatch.context() as patched:
        patched.setattr(Coordinator, "assemble_review_package", interrupt)
        with pytest.raises(Interrupted):
            run_pipeline(db, repeated, store=store)
    db.rollback()
    run_pipeline(db, repeated, store=store)

    assert any(moves(clean).values()), "the fixture must commit at least one move"
    assert moves(repeated) == moves(clean)
