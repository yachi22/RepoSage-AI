"""Baseline M1-M7 schema plus M8 auth, durable jobs, and ownership migration.

Revision ID: 0001_m1_to_m8
Revises:
Create Date: 2026-12-05
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

import app.models.auth  # noqa: F401
import app.models.code_intelligence  # noqa: F401
import app.models.code_review  # noqa: F401
import app.models.jobs  # noqa: F401
from app.models.repository import Base

revision: str = "0001_m1_to_m8"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create missing M1-M8 tables and safely add new columns to existing DBs without data loss."""
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)

    inspector = inspect(bind)
    if inspector.has_table("repositories"):
        existing_cols = {col["name"] for col in inspector.get_columns("repositories")}
        with op.batch_alter_table("repositories") as batch_op:
            if "analysis_status" not in existing_cols:
                batch_op.add_column(
                    sa.Column(
                        "analysis_status",
                        sa.String(length=32),
                        nullable=False,
                        server_default="pending",
                    )
                )
            if "analysis_error" not in existing_cols:
                batch_op.add_column(sa.Column("analysis_error", sa.Text(), nullable=True))
            if "analyzed_at" not in existing_cols:
                batch_op.add_column(
                    sa.Column("analyzed_at", sa.DateTime(timezone=True), nullable=True)
                )
            if "owner_user_id" not in existing_cols:
                batch_op.add_column(
                    sa.Column("owner_user_id", sa.String(length=64), nullable=True)
                )


def downgrade() -> None:
    """Drop M8-specific tables and repository ownership column cleanly."""
    bind = op.get_bind()
    inspector = inspect(bind)
    if inspector.has_table("repositories"):
        existing_cols = {col["name"] for col in inspector.get_columns("repositories")}
        existing_indexes = {idx["name"] for idx in inspector.get_indexes("repositories")}
        existing_fks = [
            fk
            for fk in inspector.get_foreign_keys("repositories")
            if "owner_user_id" in (fk.get("constrained_columns") or [])
        ]
        if "owner_user_id" in existing_cols:
            with op.batch_alter_table("repositories") as batch_op:
                for fk in existing_fks:
                    if fk.get("name"):
                        batch_op.drop_constraint(fk["name"], type_="foreignkey")
                for index_name in ("ix_repositories_owner_url", "ix_repositories_owner_user_id"):
                    if index_name in existing_indexes:
                        batch_op.drop_index(index_name)
                batch_op.drop_column("owner_user_id")

    for table_name in ("durable_jobs", "user_usage_counters", "refresh_tokens", "users"):
        if inspector.has_table(table_name):
            op.drop_table(table_name)
