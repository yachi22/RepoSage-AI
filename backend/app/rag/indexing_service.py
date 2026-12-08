"""Batch vector indexing service linking persisted CodeChunks to ChromaDB."""

from datetime import datetime, timezone
import time

from fastapi import status

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.rag.embedding_service import EmbeddingProviderProtocol, format_chunk_for_embedding
from app.rag.vector_store import VectorStoreProtocol
from app.schemas.ingestion import RepositoryMetadata
from app.schemas.rag import IndexingStatus, RepositoryIndexingStatusResponse
from app.services.repository_store import RepositoryStoreProtocol

logger = get_logger(__name__)


class IndexingService:
    """Coordinates idempotent, batch-streamed embedding generation and ChromaDB indexing."""

    def __init__(
        self,
        settings: Settings,
        repository_store: RepositoryStoreProtocol,
        embedding_service: EmbeddingProviderProtocol,
        vector_store: VectorStoreProtocol,
    ) -> None:
        self._settings = settings
        self._repository_store = repository_store
        self._embedding_service = embedding_service
        self._vector_store = vector_store

    async def index_repository(
        self,
        repository_id: str,
        *,
        force_reindex: bool = False,
    ) -> RepositoryMetadata:
        """Index all chunks of a persisted repository into ChromaDB in batches."""
        started = time.monotonic()
        metadata = await self._repository_store.get_repository_metadata(repository_id)
        if metadata is None:
            raise AppError(
                message=f"Repository '{repository_id}' was not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="repository_not_found",
            )

        if not force_reindex and metadata.indexing_status == IndexingStatus.INDEXED:
            info = await self._vector_store.get_collection_info(repository_id)
            if (
                metadata.indexed_chunks_count == 0 and not info.exists
            ) or (
                info.exists
                and info.count == metadata.indexed_chunks_count
                and info.embedding_model == self._embedding_service.model_name
            ):
                logger.info(
                    "Repository '%s' is already indexed (%d chunks); skipping duplicate run",
                    repository_id,
                    metadata.indexed_chunks_count,
                )
                return metadata

        await self._repository_store.update_indexing_status(
            repository_id,
            indexing_status=IndexingStatus.INDEXING,
            indexed_chunks_count=0,
            clear_error=True,
        )

        # Clean slate when forcing re-index or recovering from an earlier failure/model change
        if force_reindex or metadata.indexing_status == IndexingStatus.FAILED:
            await self._vector_store.delete_repository_index(repository_id)
        else:
            existing_info = await self._vector_store.get_collection_info(repository_id)
            if existing_info.exists and (
                existing_info.embedding_model != self._embedding_service.model_name
            ):
                raise AppError(
                    message=(
                        f"Repository '{repository_id}' is indexed with model "
                        f"'{existing_info.embedding_model}'. Trigger explicit re-index to switch to "
                        f"'{self._embedding_service.model_name}'."
                    ),
                    status_code=status.HTTP_409_CONFLICT,
                    error_code="embedding_model_mismatch",
                )

        try:
            total_chunks = await self._repository_store.count_chunks(repository_id)
            if total_chunks == 0:
                await self._vector_store.delete_repository_index(repository_id)
                updated = await self._repository_store.update_indexing_status(
                    repository_id,
                    indexing_status=IndexingStatus.INDEXED,
                    indexed_chunks_count=0,
                    embedding_model=self._embedding_service.model_name,
                    embedding_dimension=self._settings.embedding_expected_dimension,
                    clear_error=True,
                    indexed_at=datetime.now(timezone.utc),
                )
                assert updated is not None
                logger.info(
                    "Indexed empty repository '%s' (0 chunks) in %.3fs",
                    repository_id,
                    time.monotonic() - started,
                )
                return updated

            dimension = await self._embedding_service.get_dimension()
            batch_size = self._settings.embedding_batch_size
            insert_batch_size = self._settings.vector_insert_batch_size
            offset = 0
            total_indexed = 0

            while offset < total_chunks:
                chunk_batch = await self._repository_store.fetch_chunk_batch(
                    repository_id, offset=offset, limit=batch_size
                )
                if not chunk_batch:
                    break

                texts = [format_chunk_for_embedding(chunk) for chunk in chunk_batch]
                embeddings = await self._embedding_service.embed_documents(texts)

                await self._vector_store.upsert_chunks(
                    repository_id,
                    chunk_batch,
                    embeddings,
                    embedding_model=self._embedding_service.model_name,
                    embedding_dimension=dimension,
                    batch_size=insert_batch_size,
                )
                total_indexed += len(chunk_batch)
                offset += len(chunk_batch)

            updated = await self._repository_store.update_indexing_status(
                repository_id,
                indexing_status=IndexingStatus.INDEXED,
                indexed_chunks_count=total_indexed,
                embedding_model=self._embedding_service.model_name,
                embedding_dimension=dimension,
                clear_error=True,
                indexed_at=datetime.now(timezone.utc),
            )
            assert updated is not None
            duration = time.monotonic() - started
            logger.info(
                "Indexed repository '%s': %d chunks in %.3fs (model=%s, dim=%d)",
                repository_id,
                total_indexed,
                duration,
                self._embedding_service.model_name,
                dimension,
            )
            return updated
        except AppError as exc:
            # Remove partial vectors so we never advertise a partially indexed state as complete
            await self._vector_store.delete_repository_index(repository_id)
            await self._repository_store.update_indexing_status(
                repository_id,
                indexing_status=IndexingStatus.FAILED,
                indexed_chunks_count=0,
                indexing_error=exc.message,
            )
            logger.warning(
                "Indexing failed for repository '%s' [%s]: %s",
                repository_id,
                exc.error_code,
                exc.message,
            )
            raise
        except Exception as exc:
            await self._vector_store.delete_repository_index(repository_id)
            await self._repository_store.update_indexing_status(
                repository_id,
                indexing_status=IndexingStatus.FAILED,
                indexed_chunks_count=0,
                indexing_error="Unexpected error during repository vector indexing.",
            )
            logger.exception("Unexpected error indexing repository '%s'", repository_id)
            raise AppError(
                message="Unexpected error during repository vector indexing.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="indexing_failed",
            ) from exc

    async def get_indexing_status(self, repository_id: str) -> RepositoryIndexingStatusResponse:
        """Return current indexing status and chunk counts for a persisted repository."""
        metadata = await self._repository_store.get_repository_metadata(repository_id)
        if metadata is None:
            raise AppError(
                message=f"Repository '{repository_id}' was not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="repository_not_found",
            )
        total_chunks = await self._repository_store.count_chunks(repository_id)
        return RepositoryIndexingStatusResponse(
            repository_id=metadata.repository_id,
            indexing_status=metadata.indexing_status,
            indexed_chunks_count=metadata.indexed_chunks_count,
            total_chunks_count=total_chunks,
            embedding_model=metadata.embedding_model,
            embedding_dimension=metadata.embedding_dimension,
            indexing_error=metadata.indexing_error,
            indexed_at=metadata.indexed_at,
        )
