"""Model store selection.

Speckle is used when it is configured and reachable. When it is not, a new run
takes the local store and the choice is logged with the reason. The fallback is
never silent: an operator needs to know from the logs and from /health that the
branch heads live on this service's disk and not on the Speckle server.

A run that already exists is different. Its moves are in the store it started
with, and judging a reviewer's edit against the other one would find every
neighbour back where it was loaded, so :func:`store_holding` refuses instead.
"""
from __future__ import annotations

import logging

from app.config import Settings, get_settings
from app.store.base import BranchHead, ModelStore, StoreUnavailable, Vector
from app.store.local import STREAM_PREFIX, LocalModelStore

log = logging.getLogger(__name__)

__all__ = [
    "BranchHead",
    "LocalModelStore",
    "ModelStore",
    "StoreUnavailable",
    "Vector",
    "get_store",
    "store_holding",
    "store_status",
]


def _speckle(settings: Settings) -> ModelStore:
    from app.store.speckle import SpeckleModelStore

    return SpeckleModelStore(settings.speckle_host, settings.speckle_token or "")


def _local(settings: Settings) -> ModelStore:
    return LocalModelStore(f"{settings.artifacts_dir}/streams")


def get_store(settings: Settings | None = None) -> ModelStore:
    """The store a new run keeps its moves in."""
    settings = settings or get_settings()
    if settings.speckle_token:
        try:
            return _speckle(settings)
        except StoreUnavailable as exc:
            log.warning("falling back to local model store: %s", exc)
    return _local(settings)


def store_holding(stream: str | None, settings: Settings | None = None) -> ModelStore:
    """The store an existing run's moves are in; raises when it cannot be reached."""
    settings = settings or get_settings()
    if stream is None or stream.startswith(STREAM_PREFIX):
        return _local(settings)
    return _speckle(settings)


def store_status(settings: Settings | None = None) -> dict:
    """What the store is and, when it is not Speckle, why not."""
    settings = settings or get_settings()
    if not settings.speckle_token:
        return {"backend": "local", "reason": "no Speckle token configured"}
    try:
        _speckle(settings)
    except StoreUnavailable as exc:
        return {"backend": "local", "reason": str(exc)}
    return {"backend": "speckle", "host": settings.speckle_host, "reason": None}
