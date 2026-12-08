"""Pydantic schemas for repository ingestion, job tracking, and code inventory."""

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.code_intelligence import AnalysisStatus
from app.schemas.rag import IndexingStatus


class JobStatus(str, Enum):
    """Lifecycle states for an asynchronous repository ingestion job."""

    PENDING = "pending"
    CLONING = "cloning"
    SCANNING = "scanning"
    PARSING = "parsing"
    INDEXING = "indexing"
    COMPLETED = "completed"
    FAILED = "failed"


class FileClassification(str, Enum):
    """Classification of a scanned repository file."""

    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    SKIPPED = "skipped"


class ParsingStatus(str, Enum):
    """AST parsing outcome for an individual scanned file."""

    PARSED = "parsed"
    SYNTAX_ERROR = "syntax_error"
    NOT_APPLICABLE = "not_applicable"
    ERROR = "error"


class IngestRepositoryRequest(BaseModel):
    """Request payload to start ingesting a public GitHub repository."""

    repository_url: str = Field(
        ...,
        min_length=1,
        max_length=512,
        description="Public HTTPS GitHub repository URL (e.g. https://github.com/psf/requests).",
    )


class IngestRepositoryResponse(BaseModel):
    """Accepted response payload returned when an ingestion job is queued."""

    job_id: str = Field(..., description="Unique ingestion job identifier.")
    status: JobStatus = Field(..., description="Initial job status.")
    repository_url: str = Field(..., description="Normalized public GitHub repository URL.")
    message: str = Field(..., description="Human-readable status message.")


class IngestionProgress(BaseModel):
    """Incremental progress details for an in-flight ingestion job."""

    stage: str = Field(..., description="Current pipeline stage description.")
    processed_files: int = Field(default=0, ge=0)
    total_files: int = Field(default=0, ge=0)
    extracted_symbols: int = Field(default=0, ge=0)


class IngestionSummary(BaseModel):
    """High-level summary attached to a completed ingestion job."""

    repository_id: str
    owner: str
    repository_name: str
    repository_url: str
    default_branch: str | None = None
    commit_sha: str | None = None
    total_scanned_files: int = Field(..., ge=0)
    supported_source_files: int = Field(..., ge=0)
    unsupported_files: int = Field(..., ge=0)
    skipped_files: int = Field(..., ge=0)
    total_extracted_symbols: int = Field(..., ge=0)
    parsing_errors_count: int = Field(..., ge=0)
    language_distribution: dict[str, int] = Field(default_factory=dict)
    indexing_status: IndexingStatus = IndexingStatus.PENDING
    indexed_chunks_count: int = Field(default=0, ge=0)
    embedding_model: str | None = None
    embedding_dimension: int | None = None
    indexing_error: str | None = None


class JobStatusResponse(BaseModel):
    """Response payload for polling an ingestion job."""

    job_id: str
    status: JobStatus
    repository_url: str
    repository_id: str | None = None
    created_at: datetime
    updated_at: datetime
    progress: IngestionProgress | None = None
    error_details: str | None = None
    summary: IngestionSummary | None = None


class FileMetadata(BaseModel):
    """Metadata for a single file encountered during repository scanning."""

    relative_path: str = Field(..., description="POSIX-style path relative to repository root.")
    size_bytes: int = Field(..., ge=0)
    language: str | None = None
    classification: FileClassification
    skip_reason: str | None = None
    parsing_status: ParsingStatus
    error_message: str | None = None
    line_count: int | None = Field(default=None, ge=0)


class CodeChunk(BaseModel):
    """Extracted AST code unit with 1-based inclusive line references."""

    chunk_id: str
    repository_id: str
    relative_path: str
    language: str
    symbol_name: str
    symbol_type: str
    start_line: int = Field(..., ge=1, description="1-based inclusive start line number.")
    end_line: int = Field(..., ge=1, description="1-based inclusive end line number.")
    source_code: str
    parent_symbol: str | None = None


class ParsingErrorDetail(BaseModel):
    """Structured error record when a source file has syntax or parser issues."""

    relative_path: str
    language: str | None = None
    error_type: str
    message: str
    line: int | None = Field(default=None, ge=1)


class RepositoryMetadata(BaseModel):
    """Repository-level inventory metadata."""

    repository_id: str
    owner_user_id: str | None = None
    repository_name: str
    owner: str
    repository_url: str
    default_branch: str | None = None
    commit_sha: str | None = None
    total_scanned_files: int = Field(..., ge=0)
    supported_source_files: int = Field(..., ge=0)
    unsupported_files: int = Field(..., ge=0)
    skipped_files: int = Field(..., ge=0)
    language_distribution: dict[str, int] = Field(default_factory=dict)
    total_extracted_symbols: int = Field(..., ge=0)
    parsing_errors_count: int = Field(..., ge=0)
    ingestion_status: Literal["completed", "failed"]
    ingested_at: datetime
    indexing_status: IndexingStatus = IndexingStatus.PENDING
    indexed_chunks_count: int = Field(default=0, ge=0)
    embedding_model: str | None = None
    embedding_dimension: int | None = None
    indexing_error: str | None = None
    indexed_at: datetime | None = None
    analysis_status: AnalysisStatus = AnalysisStatus.PENDING
    analysis_error: str | None = None
    analyzed_at: datetime | None = None


class RepositoryInventoryResponse(BaseModel):
    """Complete stored inventory separating repository metadata, files, and code chunks."""

    metadata: RepositoryMetadata
    files: list[FileMetadata]
    chunks: list[CodeChunk]
    parsing_errors: list[ParsingErrorDetail]
