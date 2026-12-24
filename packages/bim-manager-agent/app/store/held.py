"""A store whose commits wait until they are sent.

A ledger rolls back and a store does not. A review that wrote a move as it went
and then failed would leave the move on its branch and nothing in the ledger
that says so, and the next review would start from a building nobody accepted.
So a review writes to one of these: what it has written it reads back like any
other move, and the store itself gets all of it at the very end, or none.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from app.store.base import BranchHead, ModelStore, Vector

log = logging.getLogger(__name__)


class HeldStore:
    def __init__(self, store: ModelStore):
        self._store = store
        self._held: list[dict[str, Any]] = []
        self.backend = store.backend

    def ensure_stream(self, model_version_id: str, name: str) -> str:
        return self._store.ensure_stream(model_version_id, name)

    def ensure_branch(self, stream: str, zone_key: str) -> str:
        return self._store.ensure_branch(stream, zone_key)

    def commit(
        self,
        stream: str,
        zone_key: str,
        element_gid: str,
        vector_mm: Vector,
        message: str,
        meta: dict | None = None,
    ) -> str:
        self._held.append(
            {
                "stream": stream, "zone_key": zone_key, "element_gid": element_gid, "vector_mm": vector_mm,
                "message": message, "meta": meta,
            }
        )
        return f"held:{len(self._held)}"

    def branch_head(self, stream: str, zone_key: str) -> BranchHead:
        head = self._store.branch_head(stream, zone_key)
        offsets = dict(head.offsets)
        held = [c for c in self._held if (c["stream"], c["zone_key"]) == (stream, zone_key)]
        for c in held:
            (x, y, z), v = offsets.get(c["element_gid"], (0.0, 0.0, 0.0)), c["vector_mm"]
            offsets[c["element_gid"]] = (x + v[0], y + v[1], z + v[2])
        return BranchHead(zone_key=zone_key, offsets=offsets, commit_count=head.commit_count + len(held))

    def heads(self, stream: str, zone_keys: list[str]) -> dict[str, BranchHead]:
        return {z: self.branch_head(stream, z) for z in zone_keys}

    @contextmanager
    def sent(self) -> Iterator[None]:
        """Send what is held, and take it back if the sending or the block under it fails."""
        done: list[dict[str, Any]] = []
        try:
            for commit in self._held:
                self._store.commit(**commit)
                done.append(commit)
            yield
        except BaseException:
            for commit in reversed(done):
                x, y, z = commit["vector_mm"]
                try:
                    self._store.commit(
                        **{**commit, "vector_mm": (-x, -y, -z), "message": f"undo: {commit['message']}"}
                    )
                except Exception:  # the next review finds the branches out of step and says so
                    log.exception("a move of %s could not be undone", commit["element_gid"])
            raise
        self._held.clear()
