"""Pydantic schemas for vector indexing, indexing status, and semantic code search."""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field, field_validator


class IndexingStatus(str, Enum):
    """Lifecycle states for embedding generation and vector indexing."""

    PENDING = "pending"
    INDEXING = "indexing"
    INDEXED = "indexed"
    FAILED = "failed"


class SemanticSearchRequest(BaseModel):
    """Request payload for semantic code search within a repository."""

    query: str = Field(
        ...,
        min_length=1,
        max_length=5000,
        description="Natural-language or code search query.",
    )
    top_k: int = Field(
        default=5,
        ge=1,
        le=100,
        description="Maximum number of ranked code chunks to return.",
    )
    language: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Optional programming language filter (e.g. 'python', 'typescript').",
    )

    @field_validator("query")
    @classmethod
    def strip_and_validate_query(cls, value: str) -> str:
        """Ensure search query is non-blank after trimming whitespace."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Search query must not be blank.")
        return cleaned

    @field_validator("language")
    @classmethod
    def normalize_language(cls, value: str | None) -> str | None:
        """Normalize optional language filter to lowercase."""
        if value is None:
            return None
        cleaned = value.strip().lower()
        return cleaned or None


class SearchResultItem(BaseModel):
    """Single semantic search hit with source code and 1-based line references."""

    chunk_id: str
    relative_path: str
    symbol_name: str
    symbol_type: str
    language: str
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    parent_symbol: str | None = None
    similarity_score: float = Field(
        ...,
        ge=-1.0,
        le=1.0,
        description="Cosine similarity computed as (1.0 - cosine_distance); higher is more similar.",
    )
    source_code: str


class SemanticSearchResponse(BaseModel):
    """Response payload for repository-scoped semantic code search."""

    repository_id: str
    query: str
    language_filter: str | None = None
    top_k: int = Field(..., ge=1)
    score_metric: str = Field(
        default="cosine_similarity",
        description="Scoring formula used for similarity_score (1 - cosine_distance).",
    )
    total_results: int = Field(..., ge=0)
    results: list[SearchResultItem] = Field(default_factory=list)


class RepositoryIndexingStatusResponse(BaseModel):
    """Current vector indexing status and metadata for an ingested repository."""

    repository_id: str
    indexing_status: IndexingStatus
    indexed_chunks_count: int = Field(..., ge=0)
    total_chunks_count: int = Field(..., ge=0)
    embedding_model: str | None = None
    embedding_dimension: int | None = Field(default=None, ge=1)
    indexing_error: str | None = None
    indexed_at: datetime | None = None


class ReindexRepositoryResponse(BaseModel):
    """Response payload after triggering or completing repository re-indexing."""

    repository_id: str
    indexing_status: IndexingStatus
    indexed_chunks_count: int = Field(..., ge=0)
    embedding_model: str | None = None
    embedding_dimension: int | None = None
    message: str


class RepositoryChatRequest(BaseModel):
    """Request payload for grounded question answering over an indexed repository."""

    question: str = Field(
        ...,
        min_length=1,
        max_length=10000,
        description="Natural-language question about the repository codebase.",
    )
    top_k: int = Field(
        default=5,
        ge=1,
        le=50,
        description="Maximum number of retrieved code chunks to include in context.",
    )
    language: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Optional programming language filter (e.g. 'python', 'typescript').",
    )

    @field_validator("question")
    @classmethod
    def strip_and_validate_question(cls, value: str) -> str:
        """Ensure question is non-blank after trimming whitespace."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Question must not be blank.")
        return cleaned

    @field_validator("language")
    @classmethod
    def normalize_chat_language(cls, value: str | None) -> str | None:
        """Normalize optional language filter to lowercase."""
        if value is None:
            return None
        cleaned = value.strip().lower()
        return cleaned or None


class CitationItem(BaseModel):
    """Validated source citation mapped strictly to a retrieved CodeChunk."""

    citation_id: str
    chunk_id: str
    relative_path: str
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    symbol_name: str | None = None
    symbol_type: str | None = None
    language: str | None = None
    parent_symbol: str | None = None
    source_code: str | None = None


class RepositoryChatResponse(BaseModel):
    """Grounded RAG answer with validated citations and token usage metadata."""

    repository_id: str
    question: str
    answer: str
    citations: list[CitationItem] = Field(default_factory=list)
    insufficient_context: bool = False
    retrieved_chunks: int = Field(..., ge=0)
    model: str
    usage: dict[str, int] = Field(default_factory=dict)
