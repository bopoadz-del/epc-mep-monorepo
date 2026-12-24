"""The shipped migrations, run for real rather than replaced by ``create_all``.

The rest of the suite builds its schema from the models. These tests run the
Alembic history itself, up, down and up again, and prove it keeps its revision in
its own version table, so a database another Alembic project already uses is
left alone.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app.paths import PACKAGE_ROOT

FOREIGN_REVISION = "0001_another_service"


def _config() -> Config:
    # Loaded from the package's own alembic.ini, from whatever directory pytest runs in.
    cfg = Config(str(PACKAGE_ROOT / "alembic.ini"))
    # Leave pytest's logging alone; the ini file would replace the root handlers.
    cfg.attributes["configure_logger"] = False
    return cfg


def _tables(url: str) -> set[str]:
    engine = sa.create_engine(url)
    try:
        return set(sa.inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_upgrade_downgrade_upgrade_uses_its_own_version_table(settings):
    url = settings.database_url
    cfg = _config()

    command.upgrade(cfg, "head")
    tables = _tables(url)
    assert "mepj_alembic_version" in tables
    assert "alembic_version" not in tables, "the default version table would collide"
    assert {"project", "model_version", "zone", "clash", "proposal", "ledger_event"} <= tables
    assert "rule_candidate" in tables

    command.downgrade(cfg, "base")
    assert _tables(url) <= {"mepj_alembic_version"}

    command.upgrade(cfg, "head")
    engine = sa.create_engine(url)
    try:
        with engine.connect() as conn:
            heads = conn.execute(sa.text("select version_num from mepj_alembic_version")).scalars().all()
    finally:
        engine.dispose()
    assert len(heads) == 1 and heads[0]


def test_the_migrated_schema_has_every_column_the_models_use(settings):
    """The rest of the suite builds its tables from the models, so a column left
    out of the migrations would pass everywhere and fail on the first deploy."""
    from app.models import Base

    command.upgrade(_config(), "head")
    engine = sa.create_engine(settings.database_url)
    try:
        inspector = sa.inspect(engine)
        migrated = {
            t: {c["name"] for c in inspector.get_columns(t)}
            for t in inspector.get_table_names()
            if t != "mepj_alembic_version"
        }
    finally:
        engine.dispose()
    assert migrated == {t.name: {c.name for c in t.columns} for t in Base.metadata.sorted_tables}


def test_another_alembic_history_in_the_same_database_is_left_alone(settings):
    url = settings.database_url
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("create table alembic_version (version_num varchar(32) not null)"))
            conn.execute(
                sa.text("insert into alembic_version (version_num) values (:v)"),
                {"v": FOREIGN_REVISION},
            )

        command.upgrade(_config(), "head")
        command.downgrade(_config(), "base")
        command.upgrade(_config(), "head")

        with engine.connect() as conn:
            foreign = conn.execute(sa.text("select version_num from alembic_version")).scalars().all()
    finally:
        engine.dispose()
    assert foreign == [FOREIGN_REVISION], "the other service's revision was touched"


def _rename_version_table(url: str, old: str, new: str) -> None:
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(sa.text(f"alter table {old} rename to {new}"))
    finally:
        engine.dispose()


def test_a_database_migrated_under_the_default_table_is_adopted(settings):
    """Deployments migrated before the rename keep working: the next upgrade
    moves the revision across instead of re-creating every table."""
    url = settings.database_url
    command.upgrade(_config(), "head")
    _rename_version_table(url, "mepj_alembic_version", "alembic_version")

    command.upgrade(_config(), "head")

    tables = _tables(url)
    assert "mepj_alembic_version" in tables
    assert "alembic_version" not in tables, "an emptied legacy table should be dropped"
    command.downgrade(_config(), "base")
    command.upgrade(_config(), "head")


def test_adoption_moves_only_this_historys_revision(settings):
    url = settings.database_url
    command.upgrade(_config(), "head")
    _rename_version_table(url, "mepj_alembic_version", "alembic_version")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            ours = conn.execute(sa.text("select version_num from alembic_version")).scalar_one()
            conn.execute(
                sa.text("insert into alembic_version (version_num) values (:v)"),
                {"v": FOREIGN_REVISION},
            )

        command.upgrade(_config(), "head")

        with engine.connect() as conn:
            legacy = conn.execute(sa.text("select version_num from alembic_version")).scalars().all()
            mine = conn.execute(sa.text("select version_num from mepj_alembic_version")).scalars().all()
    finally:
        engine.dispose()
    assert legacy == [FOREIGN_REVISION]
    assert mine == [ours]
