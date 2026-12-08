"""SQLAlchemy ORM models for Milestone 7 AI Code Review runs and findings."""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.repository import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ReviewRunRecord(Base):
    """Persisted code review & security analysis execution run scoped to a repository."""

    __tablename__ = "review_runs"
    __table_args__ = (
        Index("ix_review_runs_repo_started", "repository_id", "started_at"),
    )

    review_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    repository_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repositories.repository_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    scope: Mapped[str] = mapped_column(String(32), nullable=False)
    ai_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    ai_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ai_unavailable_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    files_scanned: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rules_executed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    counts_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    prioritization_explanation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    limitations_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    usage_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class ReviewFindingRecord(Base):
    """Persisted validated code quality or security finding belonging to a review run."""

    __tablename__ = "review_findings"
    __table_args__ = (
        UniqueConstraint("review_id", "finding_id", name="uq_review_finding_id"),
        Index("ix_review_findings_repo_rev", "repository_id", "review_id"),
        Index("ix_review_findings_rev_sev", "review_id", "severity"),
        Index("ix_review_findings_rev_cat", "review_id", "category"),
        Index("ix_review_findings_rev_src", "review_id", "source_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    finding_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    review_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("review_runs.review_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    repository_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repositories.repository_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence: Mapped[str] = mapped_column(String(32), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    recommendation: Mapped[str] = mapped_column(Text, nullable=False)
    rule_id: Mapped[str] = mapped_column(String(64), nullable=False)
    language: Mapped[str] = mapped_column(String(64), nullable=False)
    cwe_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    owasp_category: Mapped[str | None] = mapped_column(String(128), nullable=True)
    owasp_reference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    priority_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    priority_rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    related_symbols_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    reachability_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )
