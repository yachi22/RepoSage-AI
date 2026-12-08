"""Orchestration service for safe repository ingestion, persistence, and vector indexing."""

import asyncio
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import uuid4

from fastapi import status

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.ingestion.chunk_extractor import extract_code_chunks
from app.ingestion.code_parser import parse_source_bytes
from app.ingestion.file_scanner import ScanResult, scan_repository
from app.ingestion.job_manager import JobStoreProtocol
from app.ingestion.repository_cloner import ClonedRepository, clone_repository
from app.ingestion.repository_validator import (
    ValidatedRepository,
    validate_github_repository_url,
)
from app.schemas.ingestion import (
    CodeChunk,
    IngestionProgress,
    IngestionSummary,
    IngestRepositoryResponse,
    JobStatus,
    JobStatusResponse,
    ParsingErrorDetail,
    ParsingStatus,
    RepositoryInventoryResponse,
    RepositoryMetadata,
)
from app.schemas.rag import IndexingStatus
from app.services.repository_store import RepositoryStoreProtocol

if TYPE_CHECKING:
    from app.code_intelligence.intelligence_service import CodeIntelligenceService
    from app.rag.indexing_service import IndexingService

logger = get_logger(__name__)


def _parse_scanned_sources(
    scan_result: ScanResult,
    *,
    repository_id: str,
) -> tuple[list[CodeChunk], list[ParsingErrorDetail]]:
    """Parse all supported source files with Tree-sitter (executed in a worker thread)."""
    chunks: list[CodeChunk] = []
    parsing_errors: list[ParsingErrorDetail] = []
    file_index = {file_meta.relative_path: file_meta for file_meta in scan_result.files}

    for source_file in scan_result.source_files:
        file_meta = file_index.get(source_file.relative_path)
        try:
            parsed = parse_source_bytes(
                source_file.content_bytes,
                relative_path=source_file.relative_path,
                language=source_file.language,
                grammar_key=source_file.grammar_key,
            )
            extracted = extract_code_chunks(
                parsed,
                source_file.content_bytes,
                repository_id=repository_id,
                relative_path=source_file.relative_path,
            )
            chunks.extend(extracted)

            if parsed.has_syntax_error:
                parsing_errors.extend(parsed.syntax_errors)
                if file_meta is not None:
                    file_meta.parsing_status = ParsingStatus.SYNTAX_ERROR
                    file_meta.error_message = (
                        parsed.syntax_errors[0].message
                        if parsed.syntax_errors
                        else "Syntax error detected during parsing."
                    )
            elif file_meta is not None:
                file_meta.parsing_status = ParsingStatus.PARSED
        except Exception as exc:
            logger.warning(
                "Failed to parse '%s' (%s): %s",
                source_file.relative_path,
                source_file.language,
                exc,
            )
            parsing_errors.append(
                ParsingErrorDetail(
                    relative_path=source_file.relative_path,
                    language=source_file.language,
                    error_type="parser_error",
                    message="Failed to parse source file with Tree-sitter.",
                )
            )
            if file_meta is not None:
                file_meta.parsing_status = ParsingStatus.ERROR
                file_meta.error_message = "Failed to parse source file with Tree-sitter."

    return chunks, parsing_errors


class IngestionService:
    """Coordinates repository validation, async ingestion, persistence, and vector indexing."""

    def __init__(
        self,
        settings: Settings,
        job_manager: JobStoreProtocol,
        repository_store: RepositoryStoreProtocol | None = None,
        indexing_service: "IndexingService | None" = None,
        code_intelligence_service: "CodeIntelligenceService | None" = None,
    ) -> None:
        self._settings = settings
        self._job_manager = job_manager
        self._repository_store = repository_store
        self._indexing_service = indexing_service
        self._code_intelligence_service = code_intelligence_service

    async def enqueue_ingestion(
        self,
        raw_url: str,
        *,
        owner_user_id: str | None = None,
    ) -> IngestRepositoryResponse:
        """Validate repository URL, queue background ingestion job, and return HTTP 202 payload."""
        validated = validate_github_repository_url(raw_url)
        create_kwargs: dict[str, object] = {}
        if hasattr(self._job_manager, "enqueue_job"):
            create_kwargs["owner_user_id"] = owner_user_id
            create_kwargs["idempotency_key"] = f"ingest:{owner_user_id or 'anon'}:{validated.normalized_url}"
        job = await self._job_manager.create_job(validated.normalized_url, **create_kwargs)

        if self._settings.job_execution_mode != "worker":
            task = asyncio.create_task(
                self._run_pipeline(job.job_id, validated, owner_user_id=owner_user_id),
                name=f"ingest-{job.job_id}",
            )
            self._job_manager.track_task(task)

        return IngestRepositoryResponse(
            job_id=job.job_id,
            status=job.status,
            repository_url=validated.normalized_url,
            message="Repository ingestion job accepted and queued.",
        )

    async def get_job_status(self, job_id: str) -> JobStatusResponse:
        """Retrieve job status or raise 404 AppError."""
        job = await self._job_manager.get_job(job_id)
        if job is None:
            raise AppError(
                message=f"Ingestion job '{job_id}' was not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="job_not_found",
            )
        return job

    async def get_repository_inventory(self, repository_id: str) -> RepositoryInventoryResponse:
        """Retrieve stored repository inventory from persistent store or memory fallback."""
        inventory: RepositoryInventoryResponse | None = None
        if self._repository_store is not None:
            inventory = await self._repository_store.get_inventory(repository_id)
        if inventory is None:
            inventory = await self._job_manager.get_inventory(repository_id)
        if inventory is None:
            raise AppError(
                message=f"Repository inventory '{repository_id}' was not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="repository_not_found",
            )
        return inventory

    async def list_repositories(
        self, *, owner_user_id: str | None = None
    ) -> list[RepositoryMetadata]:
        """List persisted repositories scoped to owner_user_id."""
        if self._repository_store is not None:
            return await self._repository_store.list_repositories(owner_user_id=owner_user_id)
        return []

    async def _run_pipeline(
        self,
        job_id: str,
        validated: ValidatedRepository,
        *,
        owner_user_id: str | None = None,
    ) -> None:
        """Execute clone -> scan -> parse -> persist -> index pipeline."""
        repository_id: str | None = None
        if self._repository_store is not None:
            repository_id = await self._repository_store.get_repository_id_by_url(
                validated.normalized_url,
                owner_user_id=owner_user_id,
            )
        if repository_id is None:
            repository_id = uuid4().hex

        cloned: ClonedRepository | None = None

        try:
            await self._job_manager.update_job(
                job_id,
                status=JobStatus.CLONING,
                repository_id=repository_id,
                progress=IngestionProgress(stage="cloning"),
            )
            cloned = await clone_repository(
                validated.clone_url,
                timeout_seconds=self._settings.ingestion_clone_timeout_seconds,
                max_repo_size_mb=self._settings.ingestion_max_repo_size_mb,
                temp_dir=self._settings.ingestion_temp_dir,
            )

            await self._job_manager.update_job(
                job_id,
                status=JobStatus.SCANNING,
                progress=IngestionProgress(stage="scanning"),
            )
            scan_result = await asyncio.to_thread(
                scan_repository,
                cloned.repo_dir,
                max_file_count=self._settings.ingestion_max_file_count,
                max_file_size_kb=self._settings.ingestion_max_file_size_kb,
                max_repo_size_mb=self._settings.ingestion_max_repo_size_mb,
            )

            await self._job_manager.update_job(
                job_id,
                status=JobStatus.PARSING,
                progress=IngestionProgress(
                    stage="parsing",
                    processed_files=0,
                    total_files=scan_result.supported_source_files,
                ),
            )
            chunks, parsing_errors = await asyncio.to_thread(
                _parse_scanned_sources,
                scan_result,
                repository_id=repository_id,
            )

            ingested_at = datetime.now(timezone.utc)
            metadata = RepositoryMetadata(
                repository_id=repository_id,
                owner_user_id=owner_user_id,
                repository_name=validated.name,
                owner=validated.owner,
                repository_url=validated.normalized_url,
                default_branch=cloned.default_branch,
                commit_sha=cloned.commit_sha,
                total_scanned_files=scan_result.total_scanned_files,
                supported_source_files=scan_result.supported_source_files,
                unsupported_files=scan_result.unsupported_files,
                skipped_files=scan_result.skipped_files,
                language_distribution=scan_result.language_distribution,
                total_extracted_symbols=len(chunks),
                parsing_errors_count=len(parsing_errors),
                ingestion_status="completed",
                ingested_at=ingested_at,
                indexing_status=IndexingStatus.PENDING,
            )
            inventory = RepositoryInventoryResponse(
                metadata=metadata,
                files=scan_result.files,
                chunks=chunks,
                parsing_errors=parsing_errors,
            )

            if self._repository_store is not None:
                await self._repository_store.save_inventory(inventory)
            await self._job_manager.save_inventory(inventory)

            if self._code_intelligence_service is not None:
                try:
                    await self._code_intelligence_service.analyze_scanned_sources(
                        metadata=metadata,
                        files=scan_result.files,
                        source_files=scan_result.source_files,
                    )
                except AppError as intel_exc:
                    logger.warning(
                        "Post-ingestion static analysis failed for '%s': %s",
                        repository_id,
                        intel_exc.message,
                    )

            indexing_status = IndexingStatus.PENDING
            indexed_chunks_count = 0
            embedding_model: str | None = None
            embedding_dimension: int | None = None
            indexing_error: str | None = None

            if self._indexing_service is not None:
                await self._job_manager.update_job(
                    job_id,
                    status=JobStatus.INDEXING,
                    progress=IngestionProgress(
                        stage="indexing",
                        processed_files=scan_result.supported_source_files,
                        total_files=scan_result.supported_source_files,
                        extracted_symbols=len(chunks),
                    ),
                )
                try:
                    indexed_meta = await self._indexing_service.index_repository(
                        repository_id, force_reindex=True
                    )
                    indexing_status = indexed_meta.indexing_status
                    indexed_chunks_count = indexed_meta.indexed_chunks_count
                    embedding_model = indexed_meta.embedding_model
                    embedding_dimension = indexed_meta.embedding_dimension
                    indexing_error = indexed_meta.indexing_error
                except AppError as idx_exc:
                    indexing_status = IndexingStatus.FAILED
                    indexing_error = idx_exc.message
                    logger.warning(
                        "Post-ingestion indexing failed for '%s': %s",
                        repository_id,
                        idx_exc.message,
                    )

            summary = IngestionSummary(
                repository_id=repository_id,
                owner=validated.owner,
                repository_name=validated.name,
                repository_url=validated.normalized_url,
                default_branch=cloned.default_branch,
                commit_sha=cloned.commit_sha,
                total_scanned_files=scan_result.total_scanned_files,
                supported_source_files=scan_result.supported_source_files,
                unsupported_files=scan_result.unsupported_files,
                skipped_files=scan_result.skipped_files,
                total_extracted_symbols=len(chunks),
                parsing_errors_count=len(parsing_errors),
                language_distribution=scan_result.language_distribution,
                indexing_status=indexing_status,
                indexed_chunks_count=indexed_chunks_count,
                embedding_model=embedding_model,
                embedding_dimension=embedding_dimension,
                indexing_error=indexing_error,
            )
            await self._job_manager.update_job(
                job_id,
                status=JobStatus.COMPLETED,
                repository_id=repository_id,
                progress=IngestionProgress(
                    stage="completed",
                    processed_files=scan_result.supported_source_files,
                    total_files=scan_result.supported_source_files,
                    extracted_symbols=len(chunks),
                ),
                summary=summary,
            )
            logger.info(
                "Ingestion job %s completed for %s (%d files, %d symbols, indexing=%s)",
                job_id,
                validated.normalized_url,
                scan_result.total_scanned_files,
                len(chunks),
                indexing_status.value,
            )
        except asyncio.CancelledError:
            logger.info("Ingestion job %s cancelled during shutdown", job_id)
            raise
        except AppError as exc:
            logger.warning("Ingestion job %s failed [%s]: %s", job_id, exc.error_code, exc.message)
            await self._job_manager.update_job(
                job_id,
                status=JobStatus.FAILED,
                error_details=exc.message,
                progress=IngestionProgress(stage="failed"),
            )
        except Exception:
            logger.exception("Unexpected failure in ingestion job %s", job_id)
            await self._job_manager.update_job(
                job_id,
                status=JobStatus.FAILED,
                error_details="Unexpected error during repository ingestion.",
                progress=IngestionProgress(stage="failed"),
            )
        finally:
            if cloned is not None:
                await asyncio.to_thread(cloned.cleanup)
