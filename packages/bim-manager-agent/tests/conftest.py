"""Shared fixtures.

Every test gets its own SQLite file, its own artifacts directory and its own
model store. Nothing is shared between tests, so a test that leaves state behind
cannot make the next one pass. The mesh cache is the one deliberate exception:
it is keyed on model content hash, so sharing it across a session is safe and
turns a 50-second Schependomlaan mesh into a one-off cost.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import uuid
import warnings
from pathlib import Path
from urllib.parse import urlsplit

import pytest

warnings.filterwarnings("ignore", category=RuntimeWarning, module="trimesh")

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures"
GENERATED = FIXTURE_DIR / "generated"
ALIASES = FIXTURE_DIR / "system_aliases.json"

# The 47 MB public model. Fetched by scripts/fetch_fixtures.sh, never committed.
SCHEPENDOMLAAN = FIXTURE_DIR / "models" / "schependomlaan_design.ifc"
INFRA_PLUMBING = FIXTURE_DIR / "models" / "Infra-Plumbing.ifc"


@pytest.fixture(scope="session", autouse=True)
def _generated_fixtures():
    """Build the trap models once per session if they are not already there."""
    from tests.fixtures.build_fixtures import build_all

    # Built aside and moved into place: parallel test processes all get here first.
    if not GENERATED.exists():
        building = GENERATED.with_name(f".generated-{os.getpid()}")
        build_all(building)
        try:
            building.rename(GENERATED)
        except OSError:
            shutil.rmtree(building)
            assert GENERATED.exists()
    return GENERATED


@pytest.fixture(scope="session")
def mesh_cache(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("mesh_cache")


@pytest.fixture
def settings(tmp_path, mesh_cache, monkeypatch):
    from app.config import Settings, get_settings

    db_path = tmp_path / "test.db"
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    # Share the session mesh cache so repeated loads of the same model are free.
    (artifacts / "mesh_cache").mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MEPJ_DATABASE_URL", f"sqlite+pysqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("MEPJ_ARTIFACTS_DIR", str(artifacts))
    monkeypatch.setenv("MEPJ_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("MEPJ_BOOTSTRAP_API_KEY", "test-bootstrap-key")
    monkeypatch.setenv("MEPJ_BUILD_SHA", "test-sha")
    # A queue and an event channel of its own, on whatever Redis is configured.
    monkeypatch.setenv("MEPJ_REDIS_PREFIX", f"mepj-test-{uuid.uuid4().hex}")
    monkeypatch.delenv("MEPJ_SPECKLE_TOKEN", raising=False)
    # Empty, not unset: an empty variable also wins over a developer's .env file,
    # so no test can reach a paid model by accident.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")

    get_settings.cache_clear()
    s = Settings()
    yield s
    get_settings.cache_clear()


@pytest.fixture
def db(settings):
    from app.db import get_session_factory, reset_engine
    from app.models import Base

    reset_engine()
    from app.db import get_engine

    Base.metadata.create_all(get_engine())
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        reset_engine()


@pytest.fixture
def store(settings):
    from app.store.local import LocalModelStore

    return LocalModelStore(Path(settings.artifacts_dir) / "streams")


@pytest.fixture
def project(db):
    from app.models import Project

    p = Project(name="acceptance project")
    db.add(p)
    db.commit()
    return p


@pytest.fixture
def client(settings, db):
    """A TestClient wired to the same session the test holds."""
    from fastapi.testclient import TestClient

    from app.db import get_db
    from app.main import app

    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as c:
        c.headers.update({"X-API-Key": "test-bootstrap-key"})
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def live_redis(settings) -> str:
    """The URL of a Redis that answers, or a skip saying which one did not."""
    import redis

    probe = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
    try:
        probe.ping()
    except redis.RedisError as exc:
        pytest.skip(f"no Redis answers at MEPJ_REDIS_URL ({settings.redis_url}): {exc}")
    finally:
        probe.close()
    return settings.redis_url


@pytest.fixture(scope="session")
def speckle_account() -> tuple[str, str]:
    """The address of a real Speckle server and a token on it, or a skip naming how to start one."""
    host = os.environ.get("MEPJ_TEST_SPECKLE_HOST")
    if not host:
        pytest.skip("MEPJ_TEST_SPECKLE_HOST is not set; docker-compose.speckle.yml starts a server")
    from scripts.speckle_dev_token import make_token

    return host, make_token(host)


@pytest.fixture
def on_speckle(settings, speckle_account, monkeypatch) -> tuple[str, str]:
    """The service, configured to keep its moves on that server."""
    from app.config import get_settings

    host, token = speckle_account
    monkeypatch.setenv("MEPJ_SPECKLE_HOST", host)
    monkeypatch.setenv("MEPJ_SPECKLE_TOKEN", token)
    get_settings.cache_clear()
    return host, token


@pytest.fixture
def no_redis(monkeypatch, settings) -> str:
    """Point the service at a port nothing listens on."""
    import socket

    from app.config import get_settings

    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        url = f"redis://127.0.0.1:{reserved.getsockname()[1]}"
        monkeypatch.setenv("MEPJ_REDIS_URL", url)
        get_settings.cache_clear()
        yield url


class RedisProxy:
    """A TCP relay in front of a real Redis, so a test can cut the line without touching it."""

    def __init__(self, upstream: str):
        parts = urlsplit(upstream)
        self._upstream = (parts.hostname or "localhost", parts.port or 6379)
        self._path = parts.path
        self._port = 0
        self._server: asyncio.Server | None = None
        self._writers: list[asyncio.StreamWriter] = []

    @property
    def url(self) -> str:
        return f"redis://127.0.0.1:{self._port}{self._path}"

    async def _pump(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        except ConnectionError:
            pass  # the line was cut, which is what this class is for
        finally:
            writer.close()

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_reader, up_writer = await asyncio.open_connection(*self._upstream)
        self._writers += [writer, up_writer]
        await asyncio.gather(self._pump(reader, up_writer), self._pump(up_reader, writer))

    async def open(self) -> None:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", self._port)
        self._port = self._server.sockets[0].getsockname()[1]

    async def cut(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        for writer in self._writers:
            writer.transport.abort()
        self._writers = []

    async def interrupt(self, seconds: float) -> None:
        """Cut every connection, and accept new ones again only after ``seconds``."""
        await self.cut()
        asyncio.get_running_loop().call_later(seconds, lambda: asyncio.ensure_future(self.open()))


@pytest.fixture
def redis_proxy():
    @contextlib.asynccontextmanager
    async def opened(upstream: str):
        proxy = RedisProxy(upstream)
        await proxy.open()
        try:
            yield proxy
        finally:
            await proxy.cut()

    return opened


@pytest.fixture
def model_api(settings, monkeypatch):
    """The real SDK, configured to talk to a stub server on this machine."""
    from app.config import get_settings
    from tests.spec_models import StubModelApi

    with StubModelApi() as api:
        monkeypatch.setenv("ANTHROPIC_BASE_URL", api.url)
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        monkeypatch.setenv("no_proxy", "127.0.0.1")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
        get_settings.cache_clear()
        yield api


@pytest.fixture
def rules():
    from app.agents.coordinator import load_project_rules

    return load_project_rules()


def make_model_version(db, project, ifc_path: Path, aliases: Path | None = ALIASES):
    from app.blocks.ifc_loader import model_sha256

    from app.models import ModelVersion

    mv = ModelVersion(
        project_id=project.id,
        ifc_sha256=model_sha256(ifc_path),
        ifc_path=str(ifc_path),
        aliases_path=str(aliases) if aliases else None,
        status="ingesting",
    )
    db.add(mv)
    db.commit()
    return mv


def requires(path: Path):
    """Skip when a large downloaded fixture is absent, and say how to get it."""
    return pytest.mark.skipif(
        not path.exists(),
        reason=f"{path.name} not present; run scripts/fetch_fixtures.sh",
    )


os.environ.setdefault("PYTHONHASHSEED", "0")
