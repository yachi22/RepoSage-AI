"""API endpoints for repository ingestion, indexing status, inventory, and semantic search."""

from fastapi import APIRouter, Depends, Query, Request, status

from app.agents.investigation_service import InvestigationService
from app.core.exceptions import AppError
from app.core.security import UsageQuotaService, verify_repository_access
from app.ingestion.ingestion_service import IngestionService
from app.rag.indexing_service import IndexingService
from app.rag.qa_service import QAService
from app.rag.retrieval_service import RetrievalService
from app.schemas.auth import UserProfile
from app.services.auth_service import get_current_user_optional
from app.services.durable_job_store import SQLAlchemyDurableJobStore
from app.schemas.ingestion import (
    IngestRepositoryRequest,
    IngestRepositoryResponse,
    JobStatusResponse,
    RepositoryInventoryResponse,
    RepositoryMetadata,
)
from app.schemas.investigation import (
    InvestigateRepositoryRequest,
    InvestigateRepositoryResponse,
)
from app.schemas.rag import (
    ReindexRepositoryResponse,
    RepositoryChatRequest,
    RepositoryChatResponse,
    RepositoryIndexingStatusResponse,
    SemanticSearchRequest,
    SemanticSearchResponse,
)

router = APIRouter()


def get_ingestion_service(request: Request) -> IngestionService:
    """Resolve the shared IngestionService instance from application state."""
    return request.app.state.ingestion_service


def get_indexing_service(request: Request) -> IndexingService:
    """Resolve the shared IndexingService instance from application state."""
    return request.app.state.indexing_service


def get_retrieval_service(request: Request) -> RetrievalService:
    """Resolve the shared RetrievalService instance from application state."""
    return request.app.state.retrieval_service


def get_qa_service(request: Request) -> QAService:
    """Resolve the shared QAService instance from application state."""
    return request.app.state.qa_service


def get_investigation_service(request: Request) -> InvestigationService:
    """Resolve the shared InvestigationService instance from application state."""
    return request.app.state.investigation_service


@router.get(
    "",
    response_model=list[RepositoryMetadata],
    summary="List persisted repositories",
    description="Returns metadata for all repositories stored in the persistent database.",
)
async def list_repositories(
    current_user: UserProfile | None = Depends(get_current_user_optional),
    service: IngestionService = Depends(get_ingestion_service),
) -> list[RepositoryMetadata]:
    """List persisted repositories scoped to the authenticated user (or unowned in dev mode)."""
    owner_user_id = current_user.user_id if current_user is not None else None
    return await service.list_repositories(owner_user_id=owner_user_id)


@router.post(
    "/ingest",
    response_model=IngestRepositoryResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue repository ingestion",
    description="Validates a public HTTPS GitHub URL and starts asynchronous cloning, scanning, parsing, persistence, and vector indexing.",
)
async def ingest_repository(
    payload: IngestRepositoryRequest,
    current_user: UserProfile | None = Depends(get_current_user_optional),
    service: IngestionService = Depends(get_ingestion_service),
) -> IngestRepositoryResponse:
    """Validate repository URL and enqueue background ingestion."""
    owner_user_id = current_user.user_id if current_user is not None else None
    return await service.enqueue_ingestion(
        payload.repository_url, owner_user_id=owner_user_id
    )


@router.get(
    "/jobs/{job_id}",
    response_model=JobStatusResponse,
    summary="Get ingestion job status",
    description="Returns current job status, progress, errors, and ingestion summary when completed.",
)
async def get_ingestion_job_status(
    job_id: str,
    request: Request,
    current_user: UserProfile | None = Depends(get_current_user_optional),
    service: IngestionService = Depends(get_ingestion_service),
) -> JobStatusResponse:
    """Poll status and summary for a repository ingestion job enforcing ownership."""
    job_mgr = getattr(request.app.state, "job_manager", None)
    if isinstance(job_mgr, SQLAlchemyDurableJobStore):
        owner_id = current_user.user_id if current_user is not None else None
        durable = await job_mgr.get_durable_job(
            job_id, owner_user_id=owner_id, enforce_owner=True
        )
        if durable is None:
            raise AppError(
                message=f"Ingestion job '{job_id}' was not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="job_not_found",
            )
    return await service.get_job_status(job_id)


@router.get(
    "/{repository_id}",
    response_model=RepositoryInventoryResponse,
    summary="Get ingested repository inventory",
    description="Returns repository metadata, scanned file metadata, extracted code chunks, and parsing errors.",
)
async def get_repository_inventory(
    repository_id: str,
    _access: UserProfile | None = Depends(verify_repository_access),
    service: IngestionService = Depends(get_ingestion_service),
) -> RepositoryInventoryResponse:
    """Retrieve stored inventory for an ingested repository."""
    return await service.get_repository_inventory(repository_id)


@router.get(
    "/{repository_id}/indexing-status",
    response_model=RepositoryIndexingStatusResponse,
    summary="Get repository vector indexing status",
    description="Returns current vector indexing state, indexed chunk counts, and embedding model metadata.",
)
async def get_repository_indexing_status(
    repository_id: str,
    _access: UserProfile | None = Depends(verify_repository_access),
    indexing_service: IndexingService = Depends(get_indexing_service),
) -> RepositoryIndexingStatusResponse:
    """Inspect vector indexing status for an ingested repository."""
    return await indexing_service.get_indexing_status(repository_id)


@router.post(
    "/{repository_id}/index",
    response_model=ReindexRepositoryResponse,
    summary="Index or re-index repository chunks",
    description="Generates embeddings and writes repository chunks to ChromaDB. Set force=true to rebuild from scratch.",
)
async def index_repository(
    repository_id: str,
    force: bool = Query(default=True, description="Rebuild collection cleanly from persisted chunks."),
    _access: UserProfile | None = Depends(verify_repository_access),
    indexing_service: IndexingService = Depends(get_indexing_service),
) -> ReindexRepositoryResponse:
    """Trigger idempotent indexing or forced re-indexing for a repository."""
    meta = await indexing_service.index_repository(repository_id, force_reindex=force)
    return ReindexRepositoryResponse(
        repository_id=meta.repository_id,
        indexing_status=meta.indexing_status,
        indexed_chunks_count=meta.indexed_chunks_count,
        embedding_model=meta.embedding_model,
        embedding_dimension=meta.embedding_dimension,
        message="Repository vector indexing completed successfully.",
    )


@router.post(
    "/{repository_id}/search",
    response_model=SemanticSearchResponse,
    summary="Semantic code search",
    description="Performs repository-isolated semantic code search using cosine similarity over indexed CodeChunks.",
)
async def search_repository_code(
    repository_id: str,
    payload: SemanticSearchRequest,
    _access: UserProfile | None = Depends(verify_repository_access),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
) -> SemanticSearchResponse:
    """Search indexed source code chunks inside a single repository."""
    return await retrieval_service.search_repository(repository_id, payload)


@router.post(
    "/{repository_id}/chat",
    response_model=RepositoryChatResponse,
    summary="Grounded repository Q&A",
    description="Retrieves relevant repository chunks and answers the question using Groq with validated source citations.",
)
async def chat_with_repository(
    repository_id: str,
    payload: RepositoryChatRequest,
    request: Request,
    current_user: UserProfile | None = Depends(verify_repository_access),
    qa_service: QAService = Depends(get_qa_service),
) -> RepositoryChatResponse:
    """Answer a natural-language question grounded in an indexed repository."""
    quota: UsageQuotaService | None = getattr(request.app.state, "quota_service", None)
    user_key = await quota.check_and_reserve_llm_request(current_user) if quota else None
    result = await qa_service.answer_question(repository_id, payload)
    if quota and user_key:
        await quota.record_llm_tokens(user_key, result.usage)
    return result


@router.post(
    "/{repository_id}/investigate",
    response_model=InvestigateRepositoryResponse,
    summary="LangGraph agentic repository investigation",
    description="Runs a bounded, read-only LangGraph planning, retrieval, evaluation, and synthesis workflow with validated citations.",
)
async def investigate_repository(
    repository_id: str,
    payload: InvestigateRepositoryRequest,
    request: Request,
    current_user: UserProfile | None = Depends(verify_repository_access),
    investigation_service: InvestigationService = Depends(get_investigation_service),
) -> InvestigateRepositoryResponse:
    """Investigate an indexed repository and return a structured report with citations."""
    quota: UsageQuotaService | None = getattr(request.app.state, "quota_service", None)
    if quota is not None:
        user_key = await quota.check_and_reserve_llm_request(current_user)
        async with quota.investigation_semaphore:
            result = await investigation_service.investigate_repository(repository_id, payload)
        await quota.record_llm_tokens(user_key, result.usage)
        return result
    return await investigation_service.investigate_repository(repository_id, payload)
