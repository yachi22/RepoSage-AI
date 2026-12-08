"""Modular local embedding service using Sentence Transformers."""

import asyncio
from collections.abc import Sequence
import threading
from typing import Any, Protocol

from fastapi import status

from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.schemas.ingestion import CodeChunk

logger = get_logger(__name__)


class EmbeddingProviderProtocol(Protocol):
    """Modular interface for document and query embedding generation."""

    @property
    def model_name(self) -> str: ...

    @property
    def batch_size(self) -> int: ...

    async def get_dimension(self) -> int: ...

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, query: str) -> list[float]: ...


def format_chunk_for_embedding(chunk: CodeChunk) -> str:
    """Build a structured text representation of a CodeChunk for semantic indexing."""
    header_parts = [
        f"Language: {chunk.language}",
        f"File: {chunk.relative_path}",
        f"Symbol: {chunk.symbol_type} {chunk.symbol_name}",
    ]
    if chunk.parent_symbol:
        header_parts.append(f"Parent: {chunk.parent_symbol}")
    header_parts.append(f"Lines: {chunk.start_line}-{chunk.end_line}")
    return "\n".join(header_parts) + "\n\n" + chunk.source_code


class SentenceTransformerEmbeddingService:
    """Lazy-loading, thread-safe Sentence Transformers embedding provider."""

    def __init__(
        self,
        model_name: str = "sentence-transformers/all-MiniLM-L6-v2",
        *,
        batch_size: int = 32,
        normalize_embeddings: bool = True,
        expected_dimension: int | None = 384,
    ) -> None:
        self._model_name = model_name
        self._batch_size = max(1, batch_size)
        self._normalize = normalize_embeddings
        self._expected_dimension = expected_dimension
        self._model: Any = None
        self._dimension: int | None = None
        self._load_lock = threading.Lock()

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def batch_size(self) -> int:
        return self._batch_size

    @property
    def is_loaded(self) -> bool:
        """Return True when the underlying SentenceTransformer model is loaded in memory."""
        return self._model is not None

    def _get_or_load_model_sync(self) -> Any:
        if self._model is not None:
            return self._model

        with self._load_lock:
            if self._model is not None:
                return self._model

            logger.info("Lazily loading embedding model '%s'...", self._model_name)
            try:
                from sentence_transformers import SentenceTransformer

                model = SentenceTransformer(self._model_name)
                dim_fn = getattr(model, "get_embedding_dimension", None) or getattr(
                    model, "get_sentence_embedding_dimension"
                )
                dim = dim_fn()
                if dim is None or int(dim) <= 0:
                    raise AppError(
                        message=f"Embedding model '{self._model_name}' reported invalid dimension.",
                        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        error_code="embedding_dimension_invalid",
                    )
                dim_int = int(dim)
                if (
                    self._expected_dimension is not None
                    and dim_int != self._expected_dimension
                ):
                    raise AppError(
                        message=(
                            f"Embedding model '{self._model_name}' dimension ({dim_int}) does not "
                            f"match expected dimension ({self._expected_dimension})."
                        ),
                        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        error_code="embedding_dimension_mismatch",
                    )
                self._model = model
                self._dimension = dim_int
                logger.info(
                    "Loaded embedding model '%s' (dimension=%d)",
                    self._model_name,
                    dim_int,
                )
                return self._model
            except AppError:
                raise
            except Exception as exc:
                logger.exception("Failed to load embedding model '%s'", self._model_name)
                raise AppError(
                    message=f"Failed to initialize embedding model '{self._model_name}'.",
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    error_code="embedding_model_load_failed",
                ) from exc

    def _get_dimension_sync(self) -> int:
        if self._dimension is not None:
            return self._dimension
        self._get_or_load_model_sync()
        assert self._dimension is not None
        return self._dimension

    async def get_dimension(self) -> int:
        """Return the model's embedding vector dimension, loading lazily if needed."""
        return await asyncio.to_thread(self._get_dimension_sync)

    def _validate_vectors(self, vectors: list[list[float]], expected_count: int) -> list[list[float]]:
        expected_dim = self._get_dimension_sync()
        if len(vectors) != expected_count:
            raise AppError(
                message="Embedding count mismatch returned by embedding model.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="embedding_generation_failed",
            )
        for vec in vectors:
            if len(vec) != expected_dim:
                raise AppError(
                    message=(
                        f"Embedding vector dimension ({len(vec)}) does not match "
                        f"expected dimension ({expected_dim})."
                    ),
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    error_code="embedding_dimension_mismatch",
                )
        return vectors

    def _encode_documents_sync(self, texts: Sequence[str]) -> list[list[float]]:
        if not isinstance(texts, Sequence) or isinstance(texts, (str, bytes)):
            raise AppError(
                message="Documents for embedding must be a sequence of strings.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_embedding_input",
            )
        if len(texts) == 0:
            return []

        cleaned: list[str] = []
        for item in texts:
            if not isinstance(item, str) or not item.strip():
                raise AppError(
                    message="All documents passed for embedding must be non-empty strings.",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    error_code="invalid_embedding_input",
                )
            cleaned.append(item)

        model = self._get_or_load_model_sync()
        try:
            encode_fn = getattr(model, "encode_document", None) or model.encode
            raw = encode_fn(
                cleaned,
                batch_size=self._batch_size,
                normalize_embeddings=self._normalize,
                show_progress_bar=False,
            )
            vectors = [
                [float(x) for x in row]
                for row in (raw.tolist() if hasattr(raw, "tolist") else raw)
            ]
        except AppError:
            raise
        except Exception as exc:
            logger.exception("Document embedding generation failed")
            raise AppError(
                message="Failed to generate document embeddings.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="embedding_generation_failed",
            ) from exc

        return self._validate_vectors(vectors, expected_count=len(cleaned))

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Generate normalized batch embeddings for source code documents in a worker thread."""
        return await asyncio.to_thread(self._encode_documents_sync, texts)

    def _encode_query_sync(self, query: str) -> list[float]:
        if not isinstance(query, str) or not query.strip():
            raise AppError(
                message="Search query for embedding must be a non-empty string.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_embedding_input",
            )

        model = self._get_or_load_model_sync()
        try:
            encode_fn = getattr(model, "encode_query", None) or model.encode
            raw = encode_fn(
                [query.strip()],
                batch_size=1,
                normalize_embeddings=self._normalize,
                show_progress_bar=False,
            )
            vectors = [
                [float(x) for x in row]
                for row in (raw.tolist() if hasattr(raw, "tolist") else raw)
            ]
        except AppError:
            raise
        except Exception as exc:
            logger.exception("Query embedding generation failed")
            raise AppError(
                message="Failed to generate query embedding.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="embedding_generation_failed",
            ) from exc

        validated = self._validate_vectors(vectors, expected_count=1)
        return validated[0]

    async def embed_query(self, query: str) -> list[float]:
        """Generate a normalized embedding vector for a search query in a worker thread."""
        return await asyncio.to_thread(self._encode_query_sync, query)
