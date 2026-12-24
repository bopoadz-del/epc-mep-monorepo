"""One background run, in a process of its own: ``python -m app.worker.ingest <model version id>``.

The worker starts this for every job instead of calling the pipeline itself. A
thread would keep the event loop free, but nothing can stop a thread: a run past
its time limit would carry on and commit after its job had been reported failed,
and a worker told to stop would hang until the run was over. And the geometry
libraries are native code, so a model that crashes them has to take down this
process and not the worker with every other job in it.

Exit code 0 means the version is ``reviewed``. Any other means it is not, and the
reason is already in the ledger unless the process died before it could say.
"""
from __future__ import annotations

import logging
import sys

from app.api.events import BUS
from app.api.redis_events import RedisEventPublisher
from app.config import get_settings
from app.db import session_scope
from app.models import ModelVersion
from app.pipeline import run_pipeline

log = logging.getLogger(__name__)


def run(model_version_id: str) -> int:
    settings = get_settings()
    publisher = RedisEventPublisher(settings.redis_url, settings.event_channel)
    BUS.forward_to(publisher.publish)
    try:
        with session_scope() as db:
            model_version = db.get(ModelVersion, model_version_id)
            if model_version is None:
                log.error("model version %s does not exist", model_version_id)
                return 1
            run_pipeline(db, model_version)
    except Exception:  # recorded on the version by run_pipeline; the traceback belongs in the log
        log.exception("ingest of model version %s failed", model_version_id)
        return 1
    finally:
        BUS.forward_to(None)
        publisher.close()
    return 0


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    raise SystemExit(run(sys.argv[1]))
