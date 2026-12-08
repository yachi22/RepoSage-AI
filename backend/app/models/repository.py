"""SQLAlchemy ORM models for persistent repository, file, chunk, and error storage."""

from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Declarative base for all RepoSage AI relational models."""


class RepositoryRecord(Base):
    """Persistent metadata and ingestion/indexing state for an ingested repository."""

    __tablename__ = "repositories"
    __table_args__ = (
        Index("ix_repositories_owner_url", "owner_user_id", "repository_url"),
    )

    repository_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_user_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("users.user_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    repository_name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    owner: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    repository_url: Mapped[str] = mapped_column(String(512), nullable=False, index=True)
    default_branch: Mapped[str | None] = mapped_column(String(200), nullable=True)
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)

    total_scanned_files: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    supported_source_files: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unsupported_files: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_files: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    language_distribution_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    total_extracted_symbols: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    parsing_errors_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ingestion_status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed")
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    indexing_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    indexed_chunks_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    embedding_model: Mapped[str | None] = mapped_column(String(256), nullable=True)
    embedding_dimension: Mapped[int | None] = mapped_column(Integer, nullable=True)
    indexing_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    analysis_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    analysis_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    files: Mapped[list["RepositoryFileRecord"]] = relationship(
        back_populates="repository",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    chunks: Mapped[list["CodeChunkRecord"]] = relationship(
        back_populates="repository",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    parsing_errors: Mapped[list["ParsingErrorRecord"]] = relationship(
        back_populates="repository",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class RepositoryFileRecord(Base):
    """Persistent scanned file metadata belonging to an ingested repository."""

    __tablename__ = "repository_files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repositories.repository_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    relative_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    language: Mapped[str | None] = mapped_column(String(64), nullable=True)
    classification: Mapped[str] = mapped_column(String(32), nullable=False)
    skip_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    parsing_status: Mapped[str] = mapped_column(String(32), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    line_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    repository: Mapped[RepositoryRecord] = relationship(back_populates="files")


class CodeChunkRecord(Base):
    """Persistent AST-extracted code chunk with source text and 1-based line span."""

    __tablename__ = "code_chunks"
    __table_args__ = (
        UniqueConstraint("repository_id", "chunk_id", name="uq_repo_chunk_id"),
        Index("ix_code_chunks_repo_lang", "repository_id", "language"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repositories.repository_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    chunk_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    relative_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    language: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol_name: Mapped[str] = mapped_column(String(512), nullable=False)
    symbol_type: Mapped[str] = mapped_column(String(64), nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    source_code: Mapped[str] = mapped_column(Text, nullable=False)
    parent_symbol: Mapped[str | None] = mapped_column(String(512), nullable=True)

    repository: Mapped[RepositoryRecord] = relationship(back_populates="chunks")


class ParsingErrorRecord(Base):
    """Persistent AST syntax or parser error detail for an ingested repository."""

    __tablename__ = "parsing_errors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repositories.repository_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    relative_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    language: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_type: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    line: Mapped[int | None] = mapped_column(Integer, nullable=True)

    repository: Mapped[RepositoryRecord] = relationship(back_populates="parsing_errors")
