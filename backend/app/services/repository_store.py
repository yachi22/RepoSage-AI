"""Relational persistence store for repositories, scanned files, and code chunks."""

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Protocol

from sqlalchemy import create_engine, delete, event, func, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import get_logger
import app.models.auth  # noqa: F401  # Register M8 auth/quota ORM tables on Base.metadata
import app.models.code_intelligence  # noqa: F401  # Register M6 ORM tables on Base.metadata
import app.models.code_review  # noqa: F401  # Register M7 ORM tables on Base.metadata
import app.models.jobs  # noqa: F401  # Register M8 durable job ORM table on Base.metadata
from app.models.repository import (
    Base,
    CodeChunkRecord,
    ParsingErrorRecord,
    RepositoryFileRecord,
    RepositoryRecord,
)
from app.schemas.code_intelligence import AnalysisStatus
from app.schemas.ingestion import (
    CodeChunk,
    FileClassification,
    FileMetadata,
    ParsingErrorDetail,
    ParsingStatus,
    RepositoryInventoryResponse,
    RepositoryMetadata,
)
from app.schemas.rag import IndexingStatus

logger = get_logger(__name__)


class RepositoryStoreProtocol(Protocol):
    """Backend-agnostic repository and chunk persistence interface (SQLite/PostgreSQL-ready)."""

    def initialize(self) -> None: ...

    async def get_repository_id_by_url(
        self, repository_url: str, *, owner_user_id: str | None = None
    ) -> str | None: ...

    async def save_inventory(self, inventory: RepositoryInventoryResponse) -> None: ...

    async def get_inventory(self, repository_id: str) -> RepositoryInventoryResponse | None: ...

    async def get_repository_metadata(self, repository_id: str) -> RepositoryMetadata | None: ...

    async def list_repositories(
        self, *, owner_user_id: str | None = None
    ) -> list[RepositoryMetadata]: ...

    async def ping(self) -> bool: ...

    async def count_chunks(self, repository_id: str) -> int: ...

    async def fetch_chunk_batch(
        self, repository_id: str, *, offset: int, limit: int
    ) -> list[CodeChunk]: ...

    async def get_chunks_by_ids(
        self, repository_id: str, chunk_ids: list[str]
    ) -> dict[str, CodeChunk]: ...

    async def update_indexing_status(
        self,
        repository_id: str,
        *,
        indexing_status: IndexingStatus,
        indexed_chunks_count: int | None = None,
        embedding_model: str | None = None,
        embedding_dimension: int | None = None,
        indexing_error: str | None = None,
        clear_error: bool = False,
        indexed_at: datetime | None = None,
    ) -> RepositoryMetadata | None: ...

    async def delete_repository(self, repository_id: str) -> bool: ...

    def dispose(self) -> None: ...


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _record_to_metadata(record: RepositoryRecord) -> RepositoryMetadata:
    return RepositoryMetadata(
        repository_id=record.repository_id,
        owner_user_id=getattr(record, "owner_user_id", None),
        repository_name=record.repository_name,
        owner=record.owner,
        repository_url=record.repository_url,
        default_branch=record.default_branch,
        commit_sha=record.commit_sha,
        total_scanned_files=record.total_scanned_files,
        supported_source_files=record.supported_source_files,
        unsupported_files=record.unsupported_files,
        skipped_files=record.skipped_files,
        language_distribution=json.loads(record.language_distribution_json or "{}"),
        total_extracted_symbols=record.total_extracted_symbols,
        parsing_errors_count=record.parsing_errors_count,
        ingestion_status=record.ingestion_status,  # type: ignore[arg-type]
        ingested_at=_ensure_utc(record.ingested_at) or datetime.now(timezone.utc),
        indexing_status=IndexingStatus(record.indexing_status),
        indexed_chunks_count=record.indexed_chunks_count,
        embedding_model=record.embedding_model,
        embedding_dimension=record.embedding_dimension,
        indexing_error=record.indexing_error,
        indexed_at=_ensure_utc(record.indexed_at),
        analysis_status=AnalysisStatus(getattr(record, "analysis_status", "pending") or "pending"),
        analysis_error=getattr(record, "analysis_error", None),
        analyzed_at=_ensure_utc(getattr(record, "analyzed_at", None)),
    )


def _chunk_record_to_schema(record: CodeChunkRecord) -> CodeChunk:
    return CodeChunk(
        chunk_id=record.chunk_id,
        repository_id=record.repository_id,
        relative_path=record.relative_path,
        language=record.language,
        symbol_name=record.symbol_name,
        symbol_type=record.symbol_type,
        start_line=record.start_line,
        end_line=record.end_line,
        source_code=record.source_code,
        parent_symbol=record.parent_symbol,
    )


class SQLAlchemyRepositoryStore:
    """SQLAlchemy-backed repository store supporting SQLite and PostgreSQL."""

    def __init__(
        self,
        database_url: str,
        *,
        pool_size: int = 10,
        max_overflow: int = 20,
        pool_timeout: int = 30,
        pool_recycle: int = 1800,
    ) -> None:
        self._database_url = database_url
        connect_args: dict[str, object] = {}
        engine_kwargs: dict[str, object] = {"pool_pre_ping": True}

        if database_url.startswith("sqlite"):
            connect_args["check_same_thread"] = False
            db_path = database_url.removeprefix("sqlite:///")
            if db_path and db_path != ":memory:":
                Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        else:
            engine_kwargs["pool_size"] = pool_size
            engine_kwargs["max_overflow"] = max_overflow
            engine_kwargs["pool_timeout"] = pool_timeout
            engine_kwargs["pool_recycle"] = pool_recycle

        self._engine: Engine = create_engine(
            database_url,
            connect_args=connect_args,
            **engine_kwargs,
        )

        if database_url.startswith("sqlite"):
            @event.listens_for(self._engine, "connect")
            def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

        self._session_factory = sessionmaker(
            bind=self._engine,
            class_=Session,
            expire_on_commit=False,
        )

    def initialize(self) -> None:
        """Create missing database tables and safely migrate existing repository columns."""
        Base.metadata.create_all(self._engine)
        self._ensure_repository_columns()

    def _ensure_repository_columns(self) -> None:
        """Idempotently add M6 analysis columns to pre-existing repositories tables."""
        inspector = inspect(self._engine)
        if not inspector.has_table("repositories"):
            return
        existing_cols = {col["name"] for col in inspector.get_columns("repositories")}
        migrations: list[str] = []
        if "analysis_status" not in existing_cols:
            migrations.append(
                "ALTER TABLE repositories ADD COLUMN analysis_status VARCHAR(32) NOT NULL DEFAULT 'pending'"
            )
        if "analysis_error" not in existing_cols:
            migrations.append("ALTER TABLE repositories ADD COLUMN analysis_error TEXT")
        if "analyzed_at" not in existing_cols:
            migrations.append("ALTER TABLE repositories ADD COLUMN analyzed_at DATETIME")
        if "owner_user_id" not in existing_cols:
            migrations.append("ALTER TABLE repositories ADD COLUMN owner_user_id VARCHAR(64)")
        if migrations:
            with self._engine.begin() as conn:
                for ddl in migrations:
                    conn.execute(text(ddl))

    @property
    def session_factory(self) -> sessionmaker[Session]:
        """Expose SQLAlchemy session factory for sibling persistence stores."""
        return self._session_factory

    def dispose(self) -> None:
        """Dispose connection pool and release file handles."""
        self._engine.dispose()

    def _ping_sync(self) -> bool:
        with self._engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True

    async def ping(self) -> bool:
        """Verify relational database connectivity."""
        return await asyncio.to_thread(self._ping_sync)

    def _get_repository_id_by_url_sync(
        self, repository_url: str, owner_user_id: str | None = None
    ) -> str | None:
        with self._session_factory() as session:
            stmt = select(RepositoryRecord.repository_id).where(
                RepositoryRecord.repository_url == repository_url
            )
            if owner_user_id is None:
                stmt = stmt.where(RepositoryRecord.owner_user_id.is_(None))
            else:
                stmt = stmt.where(RepositoryRecord.owner_user_id == owner_user_id)
            return session.execute(stmt).scalar_one_or_none()

    async def get_repository_id_by_url(
        self, repository_url: str, *, owner_user_id: str | None = None
    ) -> str | None:
        """Look up an existing repository_id by canonical GitHub URL scoped to owner."""
        return await asyncio.to_thread(
            self._get_repository_id_by_url_sync, repository_url, owner_user_id
        )

    def _save_inventory_sync(self, inventory: RepositoryInventoryResponse) -> None:
        meta = inventory.metadata
        with self._session_factory() as session:
            existing = session.get(RepositoryRecord, meta.repository_id)
            if existing is None:
                stmt = select(RepositoryRecord).where(
                    RepositoryRecord.repository_url == meta.repository_url
                )
                if meta.owner_user_id is None:
                    stmt = stmt.where(RepositoryRecord.owner_user_id.is_(None))
                else:
                    stmt = stmt.where(RepositoryRecord.owner_user_id == meta.owner_user_id)
                existing = session.execute(stmt).scalar_one_or_none()

            if existing is not None:
                # Replace child rows cleanly inside the same transaction
                session.execute(
                    delete(RepositoryFileRecord).where(
                        RepositoryFileRecord.repository_id == existing.repository_id
                    )
                )
                session.execute(
                    delete(CodeChunkRecord).where(
                        CodeChunkRecord.repository_id == existing.repository_id
                    )
                )
                session.execute(
                    delete(ParsingErrorRecord).where(
                        ParsingErrorRecord.repository_id == existing.repository_id
                    )
                )
                repo_record = existing
                repo_record.repository_name = meta.repository_name
                repo_record.owner = meta.owner
                repo_record.repository_url = meta.repository_url
                repo_record.default_branch = meta.default_branch
                repo_record.commit_sha = meta.commit_sha
                repo_record.total_scanned_files = meta.total_scanned_files
                repo_record.supported_source_files = meta.supported_source_files
                repo_record.unsupported_files = meta.unsupported_files
                repo_record.skipped_files = meta.skipped_files
                repo_record.language_distribution_json = json.dumps(meta.language_distribution)
                repo_record.total_extracted_symbols = meta.total_extracted_symbols
                repo_record.parsing_errors_count = meta.parsing_errors_count
                repo_record.ingestion_status = meta.ingestion_status
                repo_record.ingested_at = meta.ingested_at
                repo_record.indexing_status = meta.indexing_status.value
                repo_record.indexed_chunks_count = meta.indexed_chunks_count
                repo_record.embedding_model = meta.embedding_model
                repo_record.embedding_dimension = meta.embedding_dimension
                repo_record.indexing_error = meta.indexing_error
                repo_record.indexed_at = meta.indexed_at
                repo_record.updated_at = datetime.now(timezone.utc)
                target_repo_id = existing.repository_id
            else:
                target_repo_id = meta.repository_id
                repo_record = RepositoryRecord(
                    repository_id=target_repo_id,
                    owner_user_id=meta.owner_user_id,
                    repository_name=meta.repository_name,
                    owner=meta.owner,
                    repository_url=meta.repository_url,
                    default_branch=meta.default_branch,
                    commit_sha=meta.commit_sha,
                    total_scanned_files=meta.total_scanned_files,
                    supported_source_files=meta.supported_source_files,
                    unsupported_files=meta.unsupported_files,
                    skipped_files=meta.skipped_files,
                    language_distribution_json=json.dumps(meta.language_distribution),
                    total_extracted_symbols=meta.total_extracted_symbols,
                    parsing_errors_count=meta.parsing_errors_count,
                    ingestion_status=meta.ingestion_status,
                    ingested_at=meta.ingested_at,
                    indexing_status=meta.indexing_status.value,
                    indexed_chunks_count=meta.indexed_chunks_count,
                    embedding_model=meta.embedding_model,
                    embedding_dimension=meta.embedding_dimension,
                    indexing_error=meta.indexing_error,
                    indexed_at=meta.indexed_at,
                )
                session.add(repo_record)
                session.flush()

            if inventory.files:
                session.add_all(
                    [
                        RepositoryFileRecord(
                            repository_id=target_repo_id,
                            relative_path=f.relative_path,
                            size_bytes=f.size_bytes,
                            language=f.language,
                            classification=f.classification.value,
                            skip_reason=f.skip_reason,
                            parsing_status=f.parsing_status.value,
                            error_message=f.error_message,
                            line_count=f.line_count,
                        )
                        for f in inventory.files
                    ]
                )

            if inventory.chunks:
                session.add_all(
                    [
                        CodeChunkRecord(
                            repository_id=target_repo_id,
                            chunk_id=c.chunk_id,
                            relative_path=c.relative_path,
                            language=c.language,
                            symbol_name=c.symbol_name,
                            symbol_type=c.symbol_type,
                            start_line=c.start_line,
                            end_line=c.end_line,
                            source_code=c.source_code,
                            parent_symbol=c.parent_symbol,
                        )
                        for c in inventory.chunks
                    ]
                )

            if inventory.parsing_errors:
                session.add_all(
                    [
                        ParsingErrorRecord(
                            repository_id=target_repo_id,
                            relative_path=err.relative_path,
                            language=err.language,
                            error_type=err.error_type,
                            message=err.message,
                            line=err.line,
                        )
                        for err in inventory.parsing_errors
                    ]
                )

            session.commit()

    async def save_inventory(self, inventory: RepositoryInventoryResponse) -> None:
        """Persist repository metadata, files, chunks, and parsing errors atomically."""
        await asyncio.to_thread(self._save_inventory_sync, inventory)

    def _get_inventory_sync(self, repository_id: str) -> RepositoryInventoryResponse | None:
        with self._session_factory() as session:
            repo_record = session.get(RepositoryRecord, repository_id)
            if repo_record is None:
                return None

            file_rows = session.execute(
                select(RepositoryFileRecord)
                .where(RepositoryFileRecord.repository_id == repository_id)
                .order_by(RepositoryFileRecord.id)
            ).scalars()
            chunk_rows = session.execute(
                select(CodeChunkRecord)
                .where(CodeChunkRecord.repository_id == repository_id)
                .order_by(CodeChunkRecord.id)
            ).scalars()
            error_rows = session.execute(
                select(ParsingErrorRecord)
                .where(ParsingErrorRecord.repository_id == repository_id)
                .order_by(ParsingErrorRecord.id)
            ).scalars()

            return RepositoryInventoryResponse(
                metadata=_record_to_metadata(repo_record),
                files=[
                    FileMetadata(
                        relative_path=f.relative_path,
                        size_bytes=f.size_bytes,
                        language=f.language,
                        classification=FileClassification(f.classification),
                        skip_reason=f.skip_reason,
                        parsing_status=ParsingStatus(f.parsing_status),
                        error_message=f.error_message,
                        line_count=f.line_count,
                    )
                    for f in file_rows
                ],
                chunks=[_chunk_record_to_schema(c) for c in chunk_rows],
                parsing_errors=[
                    ParsingErrorDetail(
                        relative_path=err.relative_path,
                        language=err.language,
                        error_type=err.error_type,
                        message=err.message,
                        line=err.line,
                    )
                    for err in error_rows
                ],
            )

    async def get_inventory(self, repository_id: str) -> RepositoryInventoryResponse | None:
        """Load full stored repository inventory by repository_id."""
        return await asyncio.to_thread(self._get_inventory_sync, repository_id)

    def _get_repository_metadata_sync(self, repository_id: str) -> RepositoryMetadata | None:
        with self._session_factory() as session:
            record = session.get(RepositoryRecord, repository_id)
            return _record_to_metadata(record) if record is not None else None

    async def get_repository_metadata(self, repository_id: str) -> RepositoryMetadata | None:
        """Load repository metadata without loading file or chunk lists."""
        return await asyncio.to_thread(self._get_repository_metadata_sync, repository_id)

    def _list_repositories_sync(
        self, owner_user_id: str | None = None
    ) -> list[RepositoryMetadata]:
        with self._session_factory() as session:
            stmt = select(RepositoryRecord)
            if owner_user_id is None:
                stmt = stmt.where(RepositoryRecord.owner_user_id.is_(None))
            else:
                stmt = stmt.where(RepositoryRecord.owner_user_id == owner_user_id)
            records = session.execute(
                stmt.order_by(RepositoryRecord.updated_at.desc())
            ).scalars()
            return [_record_to_metadata(r) for r in records]

    async def list_repositories(
        self, *, owner_user_id: str | None = None
    ) -> list[RepositoryMetadata]:
        """List persisted repositories belonging to owner_user_id (or unowned in dev mode)."""
        return await asyncio.to_thread(self._list_repositories_sync, owner_user_id)

    def _count_chunks_sync(self, repository_id: str) -> int:
        with self._session_factory() as session:
            stmt = select(func.count(CodeChunkRecord.id)).where(
                CodeChunkRecord.repository_id == repository_id
            )
            return int(session.execute(stmt).scalar_one())

    async def count_chunks(self, repository_id: str) -> int:
        """Return total number of persisted code chunks for a repository."""
        return await asyncio.to_thread(self._count_chunks_sync, repository_id)

    def _fetch_chunk_batch_sync(
        self, repository_id: str, *, offset: int, limit: int
    ) -> list[CodeChunk]:
        with self._session_factory() as session:
            stmt = (
                select(CodeChunkRecord)
                .where(CodeChunkRecord.repository_id == repository_id)
                .order_by(CodeChunkRecord.id)
                .offset(offset)
                .limit(limit)
            )
            return [_chunk_record_to_schema(row) for row in session.execute(stmt).scalars()]

    async def fetch_chunk_batch(
        self, repository_id: str, *, offset: int, limit: int
    ) -> list[CodeChunk]:
        """Stream a bounded slice of CodeChunk rows for batch embedding/indexing."""
        return await asyncio.to_thread(
            self._fetch_chunk_batch_sync, repository_id, offset=offset, limit=limit
        )

    def _get_chunks_by_ids_sync(
        self, repository_id: str, chunk_ids: list[str]
    ) -> dict[str, CodeChunk]:
        if not chunk_ids:
            return {}
        with self._session_factory() as session:
            stmt = select(CodeChunkRecord).where(
                CodeChunkRecord.repository_id == repository_id,
                CodeChunkRecord.chunk_id.in_(chunk_ids),
            )
            return {
                row.chunk_id: _chunk_record_to_schema(row)
                for row in session.execute(stmt).scalars()
            }

    async def get_chunks_by_ids(
        self, repository_id: str, chunk_ids: list[str]
    ) -> dict[str, CodeChunk]:
        """Fetch source code and chunk metadata for specific chunk IDs."""
        return await asyncio.to_thread(self._get_chunks_by_ids_sync, repository_id, chunk_ids)

    def _update_indexing_status_sync(
        self,
        repository_id: str,
        *,
        indexing_status: IndexingStatus,
        indexed_chunks_count: int | None,
        embedding_model: str | None,
        embedding_dimension: int | None,
        indexing_error: str | None,
        clear_error: bool,
        indexed_at: datetime | None,
    ) -> RepositoryMetadata | None:
        with self._session_factory() as session:
            record = session.get(RepositoryRecord, repository_id)
            if record is None:
                return None

            record.indexing_status = indexing_status.value
            if indexed_chunks_count is not None:
                record.indexed_chunks_count = indexed_chunks_count
            if embedding_model is not None:
                record.embedding_model = embedding_model
            if embedding_dimension is not None:
                record.embedding_dimension = embedding_dimension
            if clear_error:
                record.indexing_error = None
            elif indexing_error is not None:
                record.indexing_error = indexing_error
            if indexed_at is not None:
                record.indexed_at = indexed_at
            record.updated_at = datetime.now(timezone.utc)
            session.commit()
            session.refresh(record)
            return _record_to_metadata(record)

    async def update_indexing_status(
        self,
        repository_id: str,
        *,
        indexing_status: IndexingStatus,
        indexed_chunks_count: int | None = None,
        embedding_model: str | None = None,
        embedding_dimension: int | None = None,
        indexing_error: str | None = None,
        clear_error: bool = False,
        indexed_at: datetime | None = None,
    ) -> RepositoryMetadata | None:
        """Update repository vector indexing status and metrics."""
        return await asyncio.to_thread(
            self._update_indexing_status_sync,
            repository_id,
            indexing_status=indexing_status,
            indexed_chunks_count=indexed_chunks_count,
            embedding_model=embedding_model,
            embedding_dimension=embedding_dimension,
            indexing_error=indexing_error,
            clear_error=clear_error,
            indexed_at=indexed_at,
        )

    def _delete_repository_sync(self, repository_id: str) -> bool:
        with self._session_factory() as session:
            record = session.get(RepositoryRecord, repository_id)
            if record is None:
                return False
            session.delete(record)
            session.commit()
            return True

    async def delete_repository(self, repository_id: str) -> bool:
        """Delete a repository and cascade-delete its files, chunks, and errors."""
        return await asyncio.to_thread(self._delete_repository_sync, repository_id)
