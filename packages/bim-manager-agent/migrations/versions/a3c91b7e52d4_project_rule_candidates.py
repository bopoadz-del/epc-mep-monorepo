"""project rule candidates, and the rule file each model version was judged with

``rule_candidate`` holds the clearance rules read out of a project's
specifications and the decision a person made about each. ``model_version``
remembers the file its approved rules were written to, the way it already
remembers its alias table; versions judged before this have none, which is
exactly the rule table they were judged with.

Revision ID: a3c91b7e52d4
Revises: f4cdcd98e62a
Create Date: 2026-12-24
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a3c91b7e52d4"
down_revision = "f4cdcd98e62a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rule_candidate",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("project_id", sa.String(length=32), nullable=False),
        sa.Column("source_doc", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.String(length=64), nullable=False),
        sa.Column("rule_id", sa.String(length=80), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("decided_by", sa.String(length=120), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status in ('pending_approval', 'approved', 'rejected')",
            name="ck_rule_candidate_status",
        ),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "rule_id", name="uq_rule_candidate_per_project"),
    )
    op.create_index("ix_rule_candidate_project_id", "rule_candidate", ["project_id"])
    with op.batch_alter_table("model_version", schema=None) as batch_op:
        batch_op.add_column(sa.Column("rules_path", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("model_version", schema=None) as batch_op:
        batch_op.drop_column("rules_path")
    op.drop_index("ix_rule_candidate_project_id", table_name="rule_candidate")
    op.drop_table("rule_candidate")
