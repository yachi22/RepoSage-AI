"""Semantic code retrieval service combining ChromaDB vectors and SQLite chunk storage."""

import time

from fastapi import status

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.rag.embedding_service import EmbeddingProviderProtocol
from app.rag.vector_store import VectorStoreProtocol
from app.schemas.rag import (
    IndexingStatus,
    SearchResultItem,
    SemanticSearchRequest,
    SemanticSearchResponse,
)
from app.services.repository_store import RepositoryStoreProtocol

logger = get_logger(__name__)


class RetrievalService:
    """Executes repository-isolated semantic code search with accurate source hydration."""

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

    async def search_repository(
        self,
        repository_id: str,
        request: SemanticSearchRequest,
    ) -> SemanticSearchResponse:
        """Search indexed code chunks within a single repository."""
        if len(request.query) > self._settings.search_max_query_length:
            raise AppError(
                message=(
                    f"Search query exceeds maximum allowed length of "
                    f"{self._settings.search_max_query_length} characters."
                ),
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="query_too_long",
            )

        if request.top_k > self._settings.search_max_top_k:
            raise AppError(
                message=(
                    f"top_k ({request.top_k}) exceeds maximum allowed limit of "
                    f"{self._settings.search_max_top_k}."
                ),
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="top_k_exceeded",
            )

        metadata = await self._repository_store.get_repository_metadata(repository_id)
        if metadata is None:
            raise AppError(
                message=f"Repository '{repository_id}' was not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="repository_not_found",
            )

        if metadata.indexing_status == IndexingStatus.FAILED:
            raise AppError(
                message=(
                    metadata.indexing_error
                    or "Repository indexing failed. Re-index the repository before searching."
                ),
                status_code=status.HTTP_409_CONFLICT,
                error_code="repository_index_failed",
            )

        if metadata.indexing_status != IndexingStatus.INDEXED:
            raise AppError(
                message="Repository is not yet indexed for semantic search.",
                status_code=status.HTTP_409_CONFLICT,
                error_code="repository_not_indexed",
            )

        if metadata.indexed_chunks_count == 0:
            return SemanticSearchResponse(
                repository_id=repository_id,
                query=request.query,
                language_filter=request.language,
                top_k=request.top_k,
                total_results=0,
                results=[],
            )

        if (
            metadata.embedding_model is not None
            and metadata.embedding_model != self._embedding_service.model_name
        ):
            raise AppError(
                message=(
                    f"Repository index was built with '{metadata.embedding_model}', which does not "
                    f"match active model '{self._embedding_service.model_name}'. Re-index first."
                ),
                status_code=status.HTTP_409_CONFLICT,
                error_code="embedding_model_mismatch",
            )

        started = time.monotonic()
        query_vector = await self._embedding_service.embed_query(request.query)
        hits = await self._vector_store.query_similar(
            repository_id,
            query_vector,
            top_k=request.top_k,
            language=request.language,
        )

        chunk_ids = [hit.chunk_id for hit in hits]
        chunks_by_id = await self._repository_store.get_chunks_by_ids(repository_id, chunk_ids)

        results: list[SearchResultItem] = []
        for hit in hits:
            chunk = chunks_by_id.get(hit.chunk_id)
            if chunk is None:
                continue
            results.append(
                SearchResultItem(
                    chunk_id=chunk.chunk_id,
                    relative_path=chunk.relative_path,
                    symbol_name=chunk.symbol_name,
                    symbol_type=chunk.symbol_type,
                    language=chunk.language,
                    start_line=chunk.start_line,
                    end_line=chunk.end_line,
                    parent_symbol=chunk.parent_symbol,
                    similarity_score=hit.similarity_score,
                    source_code=chunk.source_code,
                )
            )

        logger.info(
            "Semantic search in repository '%s' returned %d results in %.3fs (language=%s)",
            repository_id,
            len(results),
            time.monotonic() - started,
            request.language,
        )
        return SemanticSearchResponse(
            repository_id=repository_id,
            query=request.query,
            language_filter=request.language,
            top_k=request.top_k,
            total_results=len(results),
            results=results,
        )
