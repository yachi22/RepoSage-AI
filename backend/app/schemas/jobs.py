"""Pydantic schemas for Milestone 8 durable background job orchestration."""

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class DurableJobType(str, Enum):
    """Supported durable background workload categories."""

    INGEST = "ingest"
    INDEX = "index"
    ANALYZE = "analyze"
    INVESTIGATE = "investigate"
    REVIEW = "review"


class DurableJobStatus(str, Enum):
    """Canonical lifecycle states for persisted background jobs."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class CreateDurableJobRequest(BaseModel):
    """Payload to enqueue a durable background job (index, analyze, investigate, review, or ingest)."""

    job_type: DurableJobType
    repository_url: str | None = Field(default=None, max_length=512)
    repository_id: str | None = Field(default=None, max_length=64)
    payload: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, max_length=128)
    max_retries: int | None = Field(default=None, ge=0, le=10)


class DurableJobProgress(BaseModel):
    """Incremental progress details stored alongside a durable job."""

    stage: str = "queued"
    processed_files: int = Field(default=0, ge=0)
    total_files: int = Field(default=0, ge=0)
    extracted_symbols: int = Field(default=0, ge=0)


class DurableJobResponse(BaseModel):
    """Persisted job state, timestamps, retry metadata, progress, and outcome."""

    job_id: str
    job_type: DurableJobType
    status: DurableJobStatus
    owner_user_id: str | None = None
    repository_id: str | None = None
    repository_url: str | None = None
    idempotency_key: str | None = None
    progress: DurableJobProgress = Field(default_factory=DurableJobProgress)
    result: dict[str, Any] | None = None
    error_details: str | None = None
    attempt: int = Field(default=0, ge=0)
    max_retries: int = Field(default=2, ge=0)
    cancel_requested: bool = False
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    updated_at: datetime


class DurableJobListResponse(BaseModel):
    """Paginated/filtered list of persisted background jobs."""

    total: int = Field(..., ge=0)
    items: list[DurableJobResponse] = Field(default_factory=list)
