"""ASGI application."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from app.api.errors import ApiError, api_error_handler, http_error_handler
from app.api.events import BUS
from app.api.redis_events import RedisEventRelay
from app.api.routes import router
from app.api.rules import router as rules_router
from app.config import get_settings
from app.paths import UI_DIR

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

DESCRIPTION = """
Judges MEP coordination on an IFC model, proposes moves that cite a clause, and
verifies every one of them through three independent monitors before a reviewer
ever sees it.

The model of record is never written to. Proposals are vectors and clause
references, applied by an engineer in the authoring tool; the original file's
sha256 is reported before and after every run so the promise is evidence rather
than a claim.
"""


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Listen for the worker's events while the API serves.

    The relay starts in the background and is never waited for, so an API whose
    Redis is down serves everything that does not need Redis.
    """
    settings = get_settings()
    relay = RedisEventRelay(BUS, settings.redis_url, settings.event_channel)
    app.state.event_relay = relay
    listening = asyncio.create_task(relay.run())
    try:
        yield
    finally:
        listening.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listening


app = FastAPI(
    title="mep-judge",
    version="0.1.0",
    description=DESCRIPTION,
    lifespan=lifespan,
    openapi_tags=[
        {"name": "projects", "description": "Projects and per-project API keys."},
        {"name": "models", "description": "Model versions, ingest and version diff."},
        {
            "name": "rules",
            "description": "Clearance rules read from a project specification, and their approval.",
        },
        {"name": "zones", "description": "Zones, their clashes and proposals."},
        {"name": "review", "description": "Reviewer decisions, change sets and BCF."},
        {"name": "events", "description": "Server-sent progress events."},
        {"name": "ops", "description": "Health and build identity."},
    ],
)

# Starlette types its handler registry against bare Exception; the handler is
# narrower on purpose, and only ever receives what it is registered for.
app.add_exception_handler(ApiError, api_error_handler)  # type: ignore[arg-type]
app.add_exception_handler(HTTPException, http_error_handler)  # type: ignore[arg-type]
app.include_router(router)
app.include_router(rules_router)

if UI_DIR.is_dir():
    app.mount("/ui", StaticFiles(directory=str(UI_DIR), html=True), name="ui")
