"""Alembic environment.

The URL comes from the application settings rather than alembic.ini, so there is
one place that decides which database this service talks to. A migration run
against a different database than the app is a migration that appears to have
worked.
"""
from __future__ import annotations

from logging.config import fileConfig

import sqlalchemy as sa
from alembic import context
from alembic.script import ScriptDirectory
from sqlalchemy import engine_from_config, pool

from app.config import get_settings
from app.models import Base

#: This service's own Alembic version table. The default ``alembic_version`` is
#: shared by every Alembic project; two histories in one database would each read
#: the other's revision as their own. A distinct name keeps them apart.
VERSION_TABLE = "mepj_alembic_version"

#: Where databases migrated before the rename keep this history's revision.
LEGACY_VERSION_TABLE = "alembic_version"

config = context.config
# A caller embedding Alembic (the test suite) owns logging and says so; the CLI
# and the container's boot command get the ini file's logging set-up.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

# The config is an ini file: a literal % (a percent-encoded password) must be doubled.
config.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        version_table=VERSION_TABLE,
    )
    with context.begin_transaction():
        context.run_migrations()


def adopt_legacy_version_table(connection: sa.Connection) -> list[str]:
    """Move this history's revision out of the shared default table, once.

    A database migrated before ``VERSION_TABLE`` existed records its revision in
    ``alembic_version``. Without this, the first upgrade after the rename would
    find no version, try to create every table again, and fail. Only revisions
    this script directory defines are moved; anything else in the legacy table
    belongs to another history and stays where it is. Returns what was moved.
    """
    inspector = sa.inspect(connection)
    tables = set(inspector.get_table_names())
    if VERSION_TABLE in tables or LEGACY_VERSION_TABLE not in tables:
        return []
    ours = {script.revision for script in ScriptDirectory.from_config(config).walk_revisions()}
    legacy = sa.table(LEGACY_VERSION_TABLE, sa.column("version_num", sa.String(32)))
    present = connection.execute(sa.select(legacy.c.version_num)).scalars().all()
    moved = sorted(rev for rev in present if rev in ours)
    if not moved:
        return []
    version = sa.Table(
        VERSION_TABLE,
        sa.MetaData(),
        sa.Column("version_num", sa.String(32), nullable=False),
        sa.PrimaryKeyConstraint("version_num", name=f"{VERSION_TABLE}_pkc"),
    )
    version.create(connection)
    connection.execute(version.insert(), [{"version_num": rev} for rev in moved])
    connection.execute(legacy.delete().where(legacy.c.version_num.in_(moved)))
    if len(moved) == len(present):
        sa.Table(LEGACY_VERSION_TABLE, sa.MetaData()).drop(connection)
    return moved


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        with connection.begin():
            adopt_legacy_version_table(connection)
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            # Batch mode keeps the down path expressible on SQLite, which has no
            # ALTER for constraints. Postgres ignores it.
            render_as_batch=connection.dialect.name == "sqlite",
            compare_type=True,
            version_table=VERSION_TABLE,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
