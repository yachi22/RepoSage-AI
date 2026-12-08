"""Persistent ChromaDB vector database service with strict repository isolation."""

import asyncio
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import threading
from typing import Any, Protocol

import chromadb
from chromadb.config import Settings as ChromaSettings
from fastapi import status

from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.schemas.ingestion import CodeChunk

logger = get_logger(__name__)

_SAFE_COLLECTION_RE = re.compile(r"[^a-zA-Z0-9_-]")


@dataclass(frozen=True, slots=True)
class VectorHit:
    """Single vector search result returned by ChromaDB."""

    chunk_id: str
    distance: float
    similarity_score: float
    metadata: dict[str, str | int]


@dataclass(frozen=True, slots=True)
class CollectionInfo:
    """Inspectable metadata about an existing repository vector collection."""

    exists: bool
    count: int
    embedding_model: str | None = None
    embedding_dimension: int | None = None


class VectorStoreProtocol(Protocol):
    """Repository-isolated vector database interface."""

    async def upsert_chunks(
        self,
        repository_id: str,
        chunks: list[CodeChunk],
        embeddings: list[list[float]],
        *,
        embedding_model: str,
        embedding_dimension: int,
        batch_size: int = 64,
    ) -> int: ...

    async def query_similar(
        self,
        repository_id: str,
        query_embedding: list[float],
        *,
        top_k: int,
        language: str | None = None,
    ) -> list[VectorHit]: ...

    async def delete_repository_index(self, repository_id: str) -> None: ...

    async def get_collection_info(self, repository_id: str) -> CollectionInfo: ...


def build_collection_name(repository_id: str) -> str:
    """Derive a deterministic, Chroma-safe collection name isolated per repository."""
    sanitized = _SAFE_COLLECTION_RE.sub("_", repository_id).strip("_-")
    candidate = f"repo_{sanitized}"
    if 3 <= len(candidate) <= 63 and candidate[0].isalnum() and candidate[-1].isalnum():
        return candidate
    digest = hashlib.sha256(repository_id.encode("utf-8")).hexdigest()[:32]
    return f"repo_{digest}"


def _cosine_distance_to_similarity(distance: float) -> float:
    """Convert Chroma cosine distance (1 - cos_sim) back to cosine similarity in [-1, 1]."""
    similarity = 1.0 - float(distance)
    return round(max(-1.0, min(1.0, similarity)), 6)


class ChromaVectorStore:
    """Persistent ChromaDB store maintaining one isolated cosine collection per repository."""

    def __init__(self, persist_directory: str = "./data/chroma_db") -> None:
        self._persist_directory = Path(persist_directory)
        self._client: Any = None
        self._client_lock = threading.Lock()

    def _get_client_sync(self) -> Any:
        if self._client is not None:
            return self._client
        with self._client_lock:
            if self._client is not None:
                return self._client
            self._persist_directory.mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(
                path=str(self._persist_directory),
                settings=ChromaSettings(anonymized_telemetry=False),
            )
            return self._client

    def _get_or_create_collection_sync(
        self,
        repository_id: str,
        *,
        embedding_model: str,
        embedding_dimension: int,
    ) -> Any:
        client = self._get_client_sync()
        name = build_collection_name(repository_id)
        collection = client.get_or_create_collection(
            name=name,
            metadata={
                "hnsw:space": "cosine",
                "repository_id": repository_id,
                "embedding_model": embedding_model,
                "embedding_dimension": int(embedding_dimension),
            },
        )
        existing_meta = collection.metadata or {}
        existing_model = existing_meta.get("embedding_model")
        existing_dim = existing_meta.get("embedding_dimension")
        if (existing_model is not None and existing_model != embedding_model) or (
            existing_dim is not None and int(existing_dim) != int(embedding_dimension)
        ):
            raise AppError(
                message=(
                    f"Existing index for repository '{repository_id}' uses model "
                    f"'{existing_model}' (dim={existing_dim}), which conflicts with "
                    f"'{embedding_model}' (dim={embedding_dimension}). Re-index the repository first."
                ),
                status_code=status.HTTP_409_CONFLICT,
                error_code="embedding_model_mismatch",
            )
        return collection

    def _upsert_chunks_sync(
        self,
        repository_id: str,
        chunks: list[CodeChunk],
        embeddings: list[list[float]],
        *,
        embedding_model: str,
        embedding_dimension: int,
        batch_size: int,
    ) -> int:
        if len(chunks) != len(embeddings):
            raise AppError(
                message="Chunk count and embedding count must match.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="vector_index_error",
            )
        if not chunks:
            return 0

        for vec in embeddings:
            if len(vec) != embedding_dimension:
                raise AppError(
                    message=(
                        f"Vector dimension ({len(vec)}) does not match collection "
                        f"dimension ({embedding_dimension})."
                    ),
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    error_code="embedding_dimension_mismatch",
                )

        try:
            collection = self._get_or_create_collection_sync(
                repository_id,
                embedding_model=embedding_model,
                embedding_dimension=embedding_dimension,
            )
            step = max(1, batch_size)
            for start in range(0, len(chunks), step):
                chunk_slice = chunks[start : start + step]
                emb_slice = embeddings[start : start + step]

                ids = [c.chunk_id for c in chunk_slice]
                metadatas = [
                    {
                        "repository_id": c.repository_id,
                        "chunk_id": c.chunk_id,
                        "relative_path": c.relative_path,
                        "language": c.language,
                        "symbol_name": c.symbol_name,
                        "symbol_type": c.symbol_type,
                        "start_line": int(c.start_line),
                        "end_line": int(c.end_line),
                        "parent_symbol": c.parent_symbol or "",
                    }
                    for c in chunk_slice
                ]
                # Store compact symbol descriptor in document field rather than duplicating full source_code
                documents = [
                    f"{c.language} {c.symbol_type} {c.symbol_name} ({c.relative_path}:{c.start_line}-{c.end_line})"
                    for c in chunk_slice
                ]
                collection.upsert(
                    ids=ids,
                    embeddings=emb_slice,
                    metadatas=metadatas,
                    documents=documents,
                )
            return len(chunks)
        except AppError:
            raise
        except Exception as exc:
            logger.exception("ChromaDB upsert failed for repository '%s'", repository_id)
            raise AppError(
                message="Failed to write vectors to persistent ChromaDB index.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="vector_store_error",
            ) from exc

    async def upsert_chunks(
        self,
        repository_id: str,
        chunks: list[CodeChunk],
        embeddings: list[list[float]],
        *,
        embedding_model: str,
        embedding_dimension: int,
        batch_size: int = 64,
    ) -> int:
        """Upsert chunk vectors and metadata in batches (idempotent by chunk_id)."""
        return await asyncio.to_thread(
            self._upsert_chunks_sync,
            repository_id,
            chunks,
            embeddings,
            embedding_model=embedding_model,
            embedding_dimension=embedding_dimension,
            batch_size=batch_size,
        )

    def _query_similar_sync(
        self,
        repository_id: str,
        query_embedding: list[float],
        *,
        top_k: int,
        language: str | None,
    ) -> list[VectorHit]:
        client = self._get_client_sync()
        name = build_collection_name(repository_id)
        try:
            collection = client.get_collection(name=name)
        except Exception:
            return []

        try:
            total_items = int(collection.count())
            if total_items == 0:
                return []

            existing_meta = collection.metadata or {}
            expected_dim = existing_meta.get("embedding_dimension")
            if expected_dim is not None and len(query_embedding) != int(expected_dim):
                raise AppError(
                    message=(
                        f"Query embedding dimension ({len(query_embedding)}) does not match "
                        f"indexed dimension ({expected_dim})."
                    ),
                    status_code=status.HTTP_409_CONFLICT,
                    error_code="embedding_dimension_mismatch",
                )

            query_kwargs: dict[str, Any] = {
                "query_embeddings": [query_embedding],
                "n_results": min(max(1, top_k), total_items),
                "include": ["metadatas", "distances"],
            }
            if language:
                query_kwargs["where"] = {"language": language}

            result = collection.query(**query_kwargs)
            ids_row = (result.get("ids") or [[]])[0]
            distances_row = (result.get("distances") or [[]])[0]
            metadatas_row = (result.get("metadatas") or [[]])[0]

            hits: list[VectorHit] = []
            for chunk_id, distance, metadata in zip(
                ids_row, distances_row, metadatas_row, strict=False
            ):
                dist_val = float(distance)
                hits.append(
                    VectorHit(
                        chunk_id=str(chunk_id),
                        distance=dist_val,
                        similarity_score=_cosine_distance_to_similarity(dist_val),
                        metadata=dict(metadata or {}),
                    )
                )
            return hits
        except AppError:
            raise
        except Exception as exc:
            logger.exception("ChromaDB query failed for repository '%s'", repository_id)
            raise AppError(
                message="Failed to execute semantic vector search.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="vector_store_error",
            ) from exc

    async def query_similar(
        self,
        repository_id: str,
        query_embedding: list[float],
        *,
        top_k: int,
        language: str | None = None,
    ) -> list[VectorHit]:
        """Query the repository-isolated collection and return cosine-similarity-ranked hits."""
        return await asyncio.to_thread(
            self._query_similar_sync,
            repository_id,
            query_embedding,
            top_k=top_k,
            language=language,
        )

    def _delete_repository_index_sync(self, repository_id: str) -> None:
        client = self._get_client_sync()
        name = build_collection_name(repository_id)
        try:
            client.delete_collection(name=name)
        except Exception:
            # Collection does not exist or was already deleted; deletion is idempotent.
            return

    async def delete_repository_index(self, repository_id: str) -> None:
        """Delete a repository's ChromaDB collection if present."""
        await asyncio.to_thread(self._delete_repository_index_sync, repository_id)

    def _get_collection_info_sync(self, repository_id: str) -> CollectionInfo:
        client = self._get_client_sync()
        name = build_collection_name(repository_id)
        try:
            collection = client.get_collection(name=name)
        except Exception:
            return CollectionInfo(exists=False, count=0)

        meta = collection.metadata or {}
        dim = meta.get("embedding_dimension")
        return CollectionInfo(
            exists=True,
            count=int(collection.count()),
            embedding_model=meta.get("embedding_model"),
            embedding_dimension=int(dim) if dim is not None else None,
        )

    async def get_collection_info(self, repository_id: str) -> CollectionInfo:
        """Inspect a repository's vector collection status."""
        return await asyncio.to_thread(self._get_collection_info_sync, repository_id)
