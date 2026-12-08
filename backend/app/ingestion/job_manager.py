"""Concurrency-safe job and inventory state management for repository ingestion.

Note: InMemoryJobManager stores all job records and ingested repository inventories
in process memory. All stored jobs and inventories are lost when the backend
restarts. The JobStoreProtocol interface allows replacing this store with a
persistent queue or database in a future milestone without changing callers.
"""

import asyncio
from datetime import datetime, timezone
from typing import Protocol
from uuid import uuid4

from app.schemas.ingestion import (
    IngestionProgress,
    IngestionSummary,
    JobStatus,
    JobStatusResponse,
    RepositoryInventoryResponse,
)


class JobStoreProtocol(Protocol):
    """Replaceable interface for tracking ingestion jobs and repository inventories."""

    async def create_job(self, repository_url: str) -> JobStatusResponse: ...

    async def update_job(
        self,
        job_id: str,
        *,
        status: JobStatus | None = None,
        repository_id: str | None = None,
        progress: IngestionProgress | None = None,
        error_details: str | None = None,
        summary: IngestionSummary | None = None,
    ) -> JobStatusResponse: ...

    async def get_job(self, job_id: str) -> JobStatusResponse | None: ...

    async def save_inventory(self, inventory: RepositoryInventoryResponse) -> None: ...

    async def get_inventory(self, repository_id: str) -> RepositoryInventoryResponse | None: ...

    def track_task(self, task: asyncio.Task[None]) -> None: ...

    async def shutdown(self) -> None: ...


class InMemoryJobManager:
    """In-memory, asyncio-lock-protected job and inventory store.

    Ephemeral by design for Milestone 2: restarting the FastAPI process clears
    all active/completed jobs and stored repository inventories.
    """

    def __init__(self, max_jobs: int = 100) -> None:
        self._max_jobs = max(1, max_jobs)
        self._lock = asyncio.Lock()
        self._jobs: dict[str, JobStatusResponse] = {}
        self._job_order: list[str] = []
        self._inventories: dict[str, RepositoryInventoryResponse] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def track_task(self, task: asyncio.Task[None]) -> None:
        """Keep a strong reference to background tasks and clean up on completion."""
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def shutdown(self) -> None:
        """Cancel and await any remaining in-flight background ingestion tasks."""
        pending = [task for task in self._tasks if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def create_job(self, repository_url: str) -> JobStatusResponse:
        """Create and store a new pending ingestion job."""
        now = datetime.now(timezone.utc)
        job_id = uuid4().hex
        job = JobStatusResponse(
            job_id=job_id,
            status=JobStatus.PENDING,
            repository_url=repository_url,
            created_at=now,
            updated_at=now,
            progress=IngestionProgress(stage="queued"),
        )
        async with self._lock:
            self._evict_if_needed_locked()
            self._jobs[job_id] = job
            self._job_order.append(job_id)
        return job.model_copy(deep=True)

    async def update_job(
        self,
        job_id: str,
        *,
        status: JobStatus | None = None,
        repository_id: str | None = None,
        progress: IngestionProgress | None = None,
        error_details: str | None = None,
        summary: IngestionSummary | None = None,
    ) -> JobStatusResponse:
        """Update fields of an existing ingestion job."""
        async with self._lock:
            existing = self._jobs.get(job_id)
            if existing is None:
                raise KeyError(f"Unknown job_id: {job_id}")
            updates: dict[str, object] = {"updated_at": datetime.now(timezone.utc)}
            if status is not None:
                updates["status"] = status
            if repository_id is not None:
                updates["repository_id"] = repository_id
            if progress is not None:
                updates["progress"] = progress
            if error_details is not None:
                updates["error_details"] = error_details
            if summary is not None:
                updates["summary"] = summary

            updated = existing.model_copy(update=updates)
            self._jobs[job_id] = updated
            return updated.model_copy(deep=True)

    async def get_job(self, job_id: str) -> JobStatusResponse | None:
        """Fetch a copy of a job record by ID."""
        async with self._lock:
            job = self._jobs.get(job_id)
            return job.model_copy(deep=True) if job is not None else None

    async def save_inventory(self, inventory: RepositoryInventoryResponse) -> None:
        """Persist a completed repository inventory in memory."""
        async with self._lock:
            self._inventories[inventory.metadata.repository_id] = inventory.model_copy(deep=True)

    async def get_inventory(self, repository_id: str) -> RepositoryInventoryResponse | None:
        """Retrieve a stored repository inventory by repository ID."""
        async with self._lock:
            inventory = self._inventories.get(repository_id)
            return inventory.model_copy(deep=True) if inventory is not None else None

    def _evict_if_needed_locked(self) -> None:
        """Evict oldest finished jobs when job cache reaches capacity."""
        if len(self._jobs) < self._max_jobs:
            return
        for idx, candidate_id in enumerate(self._job_order):
            candidate = self._jobs.get(candidate_id)
            if candidate is not None and candidate.status in {
                JobStatus.COMPLETED,
                JobStatus.FAILED,
            }:
                self._job_order.pop(idx)
                self._jobs.pop(candidate_id, None)
                if candidate.repository_id:
                    self._inventories.pop(candidate.repository_id, None)
                return
