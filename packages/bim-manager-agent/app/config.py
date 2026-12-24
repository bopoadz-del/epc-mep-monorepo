"""Runtime configuration. Every knob the acceptance criteria name is settable."""
from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MEPJ_", env_file=".env", extra="ignore")

    database_url: str = "sqlite+pysqlite:///./mep_judge.db"
    redis_url: str = "redis://localhost:6379"
    # Names this installation's job queue and event channel. Two installations
    # sharing one Redis need different prefixes: pub/sub ignores the database
    # number, so a separate database alone would mix their events.
    redis_prefix: str = "mepj"

    # Zoning. MAX_ELEMENTS is the merge ceiling; a zone bigger than this is a
    # zone a reviewer cannot hold in their head.
    max_elements_per_zone: int = 800
    grid_fallback_m: float = 6.0
    zone_buffer_m: float = 2.0

    # Resolver
    max_attempts_per_clash: int = 3
    worker_concurrency: int = 4

    # Speckle. Absent credentials degrade the store to the local backend and
    # say so; they never silently disable the read-only guarantee.
    speckle_host: str = "http://localhost:3000"
    speckle_token: str | None = None

    artifacts_dir: str = "./artifacts/mep-judge"
    upload_dir: str = "./var/uploads"
    build_sha: str = "dev"

    # Auth
    bootstrap_api_key: str | None = None

    # Reading clearance rules out of a specification, the one place a language
    # model is called. The key keeps the name the SDK's own documentation uses,
    # so it carries no MEPJ_ prefix. The two limits bound what one upload can
    # cost: bytes for the file, characters for the text sent to the model.
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    llm_model: str = "claude-sonnet-5"
    max_spec_bytes: int = 20 * 1024 * 1024
    max_spec_chars: int = 400_000

    @property
    def ingest_queue(self) -> str:
        """The arq queue background uploads go through."""
        return f"{self.redis_prefix}:ingest"

    @property
    def event_channel(self) -> str:
        """The Redis pub/sub channel a worker's progress events travel on."""
        return f"{self.redis_prefix}:events"

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
