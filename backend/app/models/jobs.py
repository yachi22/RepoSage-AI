"""SQLAlchemy ORM model for Milestone 8 durable background jobs."""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.repository import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class DurableJobRecord(Base):
    """Persistent job record supporting ingestion, indexing, analysis, investigation, and review."""

    __tablename__ = "durable_jobs"
    __table_args__ = (
        Index("ix_durable_jobs_status_next_run", "status", "next_run_at"),
        Index("ix_durable_jobs_owner_created", "owner_user_id", "created_at"),
        Index("ix_durable_jobs_repo_type", "repository_id", "job_type"),
    )

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    legacy_status: Mapped[str | None] = mapped_column(String(32), nullable=True)

    owner_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    repository_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    repository_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)

    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    progress_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_details: Mapped[str | None] = mapped_column(Text, nullable=True)

    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    next_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=_utc_now
    )
    locked_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )
