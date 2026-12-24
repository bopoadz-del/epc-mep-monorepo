"""Speckle-backed model store.

Used when a host and token are configured. Every run gets a private Speckle
project of its own; each zone branch is a model in it and each accepted move is
a version carrying the element id and the displacement in millimetres. The
BoundaryMonitor reads branch heads back through :meth:`heads`, so a move
committed by a neighbouring zone is visible to the next check without any extra
plumbing.

Displacements are stored as data rather than as rewritten geometry. That is
deliberate: the service's central promise is that the model of record is never
written to, and a store that re-uploaded transformed meshes would make that
promise harder to audit. A change set of vectors, each citing the clause that
authorises it, is what an engineer applies in the authoring tool.

Nothing here is skipped when it cannot be read. A neighbour's move that went
missing would let the monitor verify against a building nobody is building any
more, so an unreadable branch stops the run instead.
"""
from __future__ import annotations

import hashlib
import json
import re
import warnings
from typing import Any
from urllib.parse import urlsplit

from app.store.base import BranchHead, StoreUnavailable, Vector

# The most a Speckle server returns in one page.
PAGE = 100

# The token needs these: see "Speckle" in HANDOFF.md.
SCOPES = ("profile:read", "streams:read", "streams:write")


def model_name(zone_key: str) -> str:
    """The Speckle model a zone's moves live in.

    Speckle lower-cases model names and refuses several characters a level name
    can hold, so two zone keys could collapse into one model. The digest keeps
    them apart; the readable part is for whoever browses the project.
    """
    readable = re.sub(r"[^a-z0-9._-]+", "_", zone_key.lower()).strip("_.")[:60]
    return f"zone/{readable}-{hashlib.sha256(zone_key.encode()).hexdigest()[:12]}"


class SpeckleModelStore:
    backend = "speckle"

    def __init__(self, host: str, token: str, timeout_s: int = 10):
        if not token:
            raise StoreUnavailable("no Speckle token configured")
        url = urlsplit(host)
        if url.scheme not in ("http", "https") or not url.netloc:
            raise StoreUnavailable(f"MEPJ_SPECKLE_HOST must be an http(s) address, not {host!r}")

        with warnings.catch_warnings():
            # specklepy announces its next object format on import.
            warnings.simplefilter("ignore")
            from specklepy.api.client import SpeckleClient
            from specklepy.logging import metrics
            from specklepy.transports.memory import MemoryTransport

        metrics.disable()  # usage reports to the vendor, on by default
        self.host = host
        # Objects are addressed by their content, so a copy never goes stale.
        self._objects = MemoryTransport()
        self._models: dict[tuple[str, str], str] = {}
        self._client = SpeckleClient(
            host=url.netloc + url.path,
            use_ssl=url.scheme == "https",
            connection_retries=0,
            connection_timeout=timeout_s,
        )
        try:
            self._client.authenticate_with_token(token)
            known = self._client.account.userInfo.id is not None
            writable = known and self._may_write()
        except Exception as exc:
            raise StoreUnavailable(f"Speckle at {host} refused or did not answer: {exc}") from exc
        if not writable:
            raise StoreUnavailable(f"the Speckle token does not carry the scopes {', '.join(SCOPES)}")

    def _may_write(self) -> bool:
        """Ask for a change to a project no server has: only the scope decides how it is refused."""
        from specklepy.api.inputs.project_inputs import ProjectUpdateInput
        from specklepy.logging.exceptions import GraphQLException

        try:
            self._client.project.update(ProjectUpdateInput(id="0" * 10))
        except GraphQLException as exc:
            return all((e.get("extensions") or {}).get("code") != "FORBIDDEN" for e in exc.errors or [])
        return True

    def ensure_stream(self, model_version_id: str, name: str) -> str:
        from specklepy.api.enums import ProjectVisibility
        from specklepy.api.inputs.project_inputs import ProjectCreateInput
        from specklepy.api.inputs.user_inputs import UserProjectsFilter

        cursor = None
        while True:
            page = self._client.active_user.get_projects(
                limit=PAGE, cursor=cursor, filter=UserProjectsFilter(search=name)
            )
            for project in page.items:
                if project.name == name:
                    return project.id
            cursor = page.cursor
            if not page.items or cursor is None:
                break
        return self._client.project.create(
            ProjectCreateInput(
                name=name, description=f"mep-judge {model_version_id}", visibility=ProjectVisibility.PRIVATE
            )
        ).id

    def _find_model(self, stream: str, zone_key: str) -> str | None:
        from specklepy.api.inputs.project_inputs import ProjectModelsFilter

        name = model_name(zone_key)
        if (stream, name) not in self._models:
            # The digest in the name leaves at most this one match.
            page = self._client.model.get_models(
                stream, models_limit=PAGE, models_filter=ProjectModelsFilter(search=name)
            )
            for model in page.items:
                if model.name == name:
                    self._models[stream, name] = model.id
        return self._models.get((stream, name))

    def _ensure_model(self, stream: str, zone_key: str) -> str:
        from specklepy.api.inputs.model_inputs import CreateModelInput

        existing = self._find_model(stream, zone_key)
        if existing is not None:
            return existing
        name = model_name(zone_key)
        created = self._client.model.create(
            CreateModelInput(name=name, description=f"zone {zone_key}", project_id=stream)
        )
        self._models[stream, name] = created.id
        return created.id

    def ensure_branch(self, stream: str, zone_key: str) -> str:
        self._ensure_model(stream, zone_key)
        return model_name(zone_key)

    def _transport(self, stream: str) -> Any:
        from specklepy.transports.server import ServerTransport

        return ServerTransport(client=self._client, stream_id=stream)

    def commit(
        self,
        stream: str,
        zone_key: str,
        element_gid: str,
        vector_mm: Vector,
        message: str,
        meta: dict | None = None,
    ) -> str:
        from specklepy.api import operations
        from specklepy.api.inputs.version_inputs import CreateVersionInput
        from specklepy.objects.base import Base

        model_id = self._ensure_model(stream, zone_key)
        payload = Base()
        payload["element_gid"] = element_gid
        payload["vector_mm"] = [float(v) for v in vector_mm]
        payload["meta"] = json.dumps(meta or {}, sort_keys=True)
        object_id = operations.send(payload, [self._transport(stream)], use_default_cache=False)
        return self._client.version.create(
            CreateVersionInput(
                object_id=object_id,
                model_id=model_id,
                project_id=stream,
                message=message,
                source_application="mep-judge",
            )
        ).id

    def _versions(self, stream: str, model_id: str) -> list[Any]:
        """Every version of one model, oldest first."""
        found: list[Any] = []
        cursor = None
        while True:
            page = self._client.version.get_versions(model_id, stream, limit=PAGE, cursor=cursor)
            found.extend(page.items)
            if len(found) >= page.total_count:
                return found[::-1]
            if not page.items:
                raise RuntimeError(
                    f"Speckle returned {len(found)} of {page.total_count} moves of model {model_id}"
                )
            cursor = page.cursor

    def branch_head(self, stream: str, zone_key: str) -> BranchHead:
        from specklepy.api import operations

        model_id = self._find_model(stream, zone_key)
        if model_id is None:
            return BranchHead(zone_key=zone_key)
        versions = self._versions(stream, model_id)
        transport = self._transport(stream)
        offsets: dict[str, Vector] = {}
        for version in versions:
            move = operations.receive(version.referenced_object, transport, self._objects)
            gid, vector = move["element_gid"], move["vector_mm"]
            # A second move on one element adds to the first; it does not replace it.
            prev = offsets.get(gid, (0.0, 0.0, 0.0))
            offsets[gid] = (prev[0] + vector[0], prev[1] + vector[1], prev[2] + vector[2])
        return BranchHead(zone_key=zone_key, offsets=offsets, commit_count=len(versions))

    def heads(self, stream: str, zone_keys: list[str]) -> dict[str, BranchHead]:
        return {z: self.branch_head(stream, z) for z in zone_keys}
