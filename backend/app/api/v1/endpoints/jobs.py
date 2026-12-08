"""API v1 endpoints for unified Milestone 8 durable background job orchestration."""

import asyncio
from fastapi import APIRouter, Depends, Query, Request, status

from app.core.exceptions import AppError
from app.ingestion.repository_validator import validate_github_repository_url
from app.schemas.auth import UserProfile
from app.schemas.jobs import (
    CreateDurableJobRequest,
    DurableJobListResponse,
    DurableJobResponse,
    DurableJobStatus,
    DurableJobType,
)
from app.services.auth_service import (
    get_current_user_optional,
    require_repository_ownership,
)
from app.services.durable_job_store import SQLAlchemyDurableJobStore
from app.worker import DurableJobWorker

router = APIRouter()


def get_durable_job_store(request: Request) -> SQLAlchemyDurableJobStore:
    """Resolve durable job store from application state."""
    return request.app.state.job_manager


@router.post(
    "",
    response_model=DurableJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Enqueue durable background job",
    description="Queues an idempotent, persisted job (ingest, index, analyze, investigate, review) with retries.",
)
async def enqueue_durable_job(
    payload: CreateDurableJobRequest,
    request: Request,
    current_user: UserProfile | None = Depends(get_current_user_optional),
    job_store: SQLAlchemyDurableJobStore = Depends(get_durable_job_store),
) -> DurableJobResponse:
    """Validate ownership/inputs and enqueue a durable background job."""
    owner_user_id = current_user.user_id if current_user is not None else None
    repo_url: str | None = None
    repo_id: str | None = payload.repository_id

    if payload.job_type == DurableJobType.INGEST:
        if not payload.repository_url:
            raise AppError(
                message="repository_url is required for ingest jobs.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="missing_repository_url",
            )
        validated = validate_github_repository_url(payload.repository_url)
        repo_url = validated.normalized_url
        job_payload = {"repository_url": repo_url, **payload.payload}
        idem = payload.idempotency_key or f"ingest:{owner_user_id or 'anon'}:{repo_url}"
    else:
        if not repo_id:
            raise AppError(
                message="repository_id is required for this job type.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="missing_repository_id",
            )
        await require_repository_ownership(
            repo_id,
            current_user=current_user,
            repository_store=request.app.state.repository_store,
        )
        job_payload = {"repository_id": repo_id, "request": payload.payload}
        idem = payload.idempotency_key

    job, created = await job_store.enqueue_job(
        job_type=payload.job_type,
        owner_user_id=owner_user_id,
        repository_id=repo_id,
        repository_url=repo_url,
        payload=job_payload,
        idempotency_key=idem,
        max_retries=payload.max_retries,
    )

    settings = request.app.state.settings
    if created and settings.job_execution_mode != "worker":
        # Run asynchronously inside tracked local worker executor in durable_inline dev/test mode
        worker: DurableJobWorker | None = getattr(request.app.state, "inline_worker", None)
        if worker is not None:
            task = asyncio.create_task(
                worker.process_once(),
                name=f"durable-job-{job.job_id}",
            )
            job_store.track_task(task)

    return job


@router.get(
    "",
    response_model=DurableJobListResponse,
    summary="List user durable background jobs",
    description="Returns persisted jobs scoped strictly to the caller's ownership context.",
)
async def list_durable_jobs(
    repository_id: str | None = Query(default=None),
    job_type: DurableJobType | None = Query(default=None),
    status_filter: DurableJobStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: UserProfile | None = Depends(get_current_user_optional),
    job_store: SQLAlchemyDurableJobStore = Depends(get_durable_job_store),
) -> DurableJobListResponse:
    """List persisted jobs belonging to the caller."""
    owner_user_id = current_user.user_id if current_user is not None else None
    items = await job_store.list_durable_jobs(
        owner_user_id=owner_user_id,
        repository_id=repository_id,
        job_type=job_type,
        status_filter=status_filter,
        limit=limit,
    )
    return DurableJobListResponse(total=len(items), items=items)


@router.get(
    "/{job_id}",
    response_model=DurableJobResponse,
    summary="Get durable job status",
    description="Retrieves persisted state, timestamps, retries, progress, and results for a job.",
)
async def get_durable_job_status(
    job_id: str,
    current_user: UserProfile | None = Depends(get_current_user_optional),
    job_store: SQLAlchemyDurableJobStore = Depends(get_durable_job_store),
) -> DurableJobResponse:
    """Fetch persisted job status enforcing ownership."""
    owner_user_id = current_user.user_id if current_user is not None else None
    job = await job_store.get_durable_job(
        job_id,
        owner_user_id=owner_user_id,
        enforce_owner=True,
    )
    if job is None:
        raise AppError(
            message=f"Job '{job_id}' was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="job_not_found",
        )
    return job


@router.post(
    "/{job_id}/cancel",
    response_model=DurableJobResponse,
    summary="Cancel a queued or running job",
    description="Marks a queued job cancelled immediately or signals a running job to cancel before completion.",
)
async def cancel_durable_job(
    job_id: str,
    current_user: UserProfile | None = Depends(get_current_user_optional),
    job_store: SQLAlchemyDurableJobStore = Depends(get_durable_job_store),
) -> DurableJobResponse:
    """Cancel a queued/running job enforcing ownership."""
    owner_user_id = current_user.user_id if current_user is not None else None
    job = await job_store.cancel_job(
        job_id,
        owner_user_id=owner_user_id,
        enforce_owner=True,
    )
    if job is None:
        raise AppError(
            message=f"Job '{job_id}' was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="job_not_found",
        )
    return job
