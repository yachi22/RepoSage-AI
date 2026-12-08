"""SQLAlchemy ORM models for Milestone 6 static symbols, dependencies, and relationship graph."""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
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


class CodeSymbolRecord(Base):
    """Persisted statically extracted symbol belonging to a single repository."""

    __tablename__ = "code_symbols"
    __table_args__ = (
        UniqueConstraint("repository_id", "symbol_id", name="uq_repo_symbol_id"),
        Index("ix_code_symbols_repo_type", "repository_id", "symbol_type"),
        Index("ix_code_symbols_repo_lang", "repository_id", "language"),
        Index("ix_code_symbols_repo_name", "repository_id", "name"),
        Index("ix_code_symbols_repo_file", "repository_id", "file_path"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repositories.repository_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    symbol_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    name: Mapped[str] = mapped_column(String(512), nullable=False)
    qualified_name: Mapped[str] = mapped_column(String(1024), nullable=False)
    symbol_type: Mapped[str] = mapped_column(String(64), nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    language: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_symbol_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    docstring: Mapped[str | None] = mapped_column(Text, nullable=True)
    parameters_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    return_annotation: Mapped[str | None] = mapped_column(String(512), nullable=True)
    bases_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    decorators_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class CodeDependencyRecord(Base):
    """Persisted import / module dependency edge with resolution status."""

    __tablename__ = "code_dependencies"
    __table_args__ = (
        UniqueConstraint("repository_id", "dependency_id", name="uq_repo_dependency_id"),
        Index("ix_code_deps_repo_source", "repository_id", "source_file"),
        Index("ix_code_deps_repo_lang", "repository_id", "language"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repositories.repository_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    dependency_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    source_file: Mapped[str] = mapped_column(String(1024), nullable=False)
    source_module: Mapped[str] = mapped_column(String(512), nullable=False)
    target_module: Mapped[str] = mapped_column(String(512), nullable=False)
    target_file: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    imported_symbols_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    language: Mapped[str] = mapped_column(String(64), nullable=False)
    is_relative: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_internal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    resolution_status: Mapped[str] = mapped_column(String(32), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_statement: Mapped[str] = mapped_column(Text, nullable=False)


class GraphNodeRecord(Base):
    """Persisted node in the repository relationship graph."""

    __tablename__ = "graph_nodes"
    __table_args__ = (
        UniqueConstraint("repository_id", "node_id", name="uq_repo_graph_node_id"),
        Index("ix_graph_nodes_repo_type", "repository_id", "node_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repositories.repository_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    node_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(512), nullable=False)
    node_type: Mapped[str] = mapped_column(String(32), nullable=False)
    file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    language: Mapped[str | None] = mapped_column(String(64), nullable=True)
    start_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class GraphEdgeRecord(Base):
    """Persisted directed edge in the repository relationship graph."""

    __tablename__ = "graph_edges"
    __table_args__ = (
        UniqueConstraint("repository_id", "edge_id", name="uq_repo_graph_edge_id"),
        Index("ix_graph_edges_repo_type", "repository_id", "edge_type"),
        Index("ix_graph_edges_repo_source", "repository_id", "source_id"),
        Index("ix_graph_edges_repo_target", "repository_id", "target_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repositories.repository_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    edge_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(64), nullable=False)
    edge_type: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence: Mapped[str] = mapped_column(String(32), nullable=False, default="resolved")
    file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    start_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class ArchitectureSnapshotRecord(Base):
    """Cached deterministic architecture summary payload for fast retrieval."""

    __tablename__ = "architecture_snapshots"

    repository_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("repositories.repository_id", ondelete="CASCADE"),
        primary_key=True,
    )
    snapshot_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )
