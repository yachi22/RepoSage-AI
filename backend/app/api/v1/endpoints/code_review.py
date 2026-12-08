"""API v1 endpoints for Milestone 7 AI Code Review & Security Analysis."""

from fastapi import APIRouter, Depends, Query, Request

from app.code_review.review_service import CodeReviewService
from app.core.security import UsageQuotaService, verify_repository_access
from app.schemas.auth import UserProfile
from app.schemas.code_review import (
    FindingCategory,
    FindingSeverity,
    FindingSourceType,
    FixSuggestionRequest,
    FixSuggestionResponse,
    ReviewFinding,
    ReviewFindingsResponse,
    ReviewHistoryResponse,
    ReviewRunResponse,
    StartReviewRequest,
)

router = APIRouter()


def get_code_review_service(request: Request) -> CodeReviewService:
    """Resolve the shared CodeReviewService instance from application state."""
    return request.app.state.code_review_service


@router.post(
    "/{repository_id}/review",
    response_model=ReviewRunResponse,
    summary="Run AI code review and security analysis",
    description="Executes bounded deterministic AST rules, M6 graph context enrichment, and optional Groq review.",
)
async def start_repository_review(
    repository_id: str,
    request: Request,
    payload: StartReviewRequest | None = None,
    current_user: UserProfile | None = Depends(verify_repository_access),
    service: CodeReviewService = Depends(get_code_review_service),
) -> ReviewRunResponse:
    """Start and persist a bounded code review & security analysis run."""
    req = payload or StartReviewRequest()
    quota: UsageQuotaService | None = getattr(request.app.state, "quota_service", None)
    if quota is not None:
        user_key = await quota.check_and_reserve_llm_request(current_user) if req.ai_assisted else None
        async with quota.review_semaphore:
            res = await service.start_review(repository_id, req)
        if user_key:
            await quota.record_llm_tokens(user_key, res.usage)
        return res
    return await service.start_review(repository_id, req)


@router.get(
    "/{repository_id}/reviews",
    response_model=ReviewHistoryResponse,
    summary="List repository review history",
    description="Returns historical code review & security analysis runs for a repository.",
)
async def list_repository_reviews(
    repository_id: str,
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeReviewService = Depends(get_code_review_service),
) -> ReviewHistoryResponse:
    """List past review runs scoped to repository_id."""
    return await service.list_reviews(repository_id)


@router.get(
    "/{repository_id}/reviews/{review_id}",
    response_model=ReviewRunResponse,
    summary="Get code review status and summary",
    description="Returns status, severity/source counts, and prioritization explanation for a review run.",
)
async def get_repository_review_status(
    repository_id: str,
    review_id: str,
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeReviewService = Depends(get_code_review_service),
) -> ReviewRunResponse:
    """Retrieve a single review run summary."""
    return await service.get_review(repository_id, review_id)


@router.get(
    "/{repository_id}/reviews/{review_id}/findings",
    response_model=ReviewFindingsResponse,
    summary="List filtered review findings",
    description="Returns paginated, prioritized findings filtered by severity, category, source type, language, or file path.",
)
async def list_review_findings(
    repository_id: str,
    review_id: str,
    severity: FindingSeverity | None = Query(default=None),
    category: FindingCategory | None = Query(default=None),
    source_type: FindingSourceType | None = Query(default=None),
    language: str | None = Query(default=None, max_length=64),
    file_path: str | None = Query(default=None, max_length=256),
    limit: int | None = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeReviewService = Depends(get_code_review_service),
) -> ReviewFindingsResponse:
    """Retrieve filtered findings for a review run."""
    return await service.get_review_findings(
        repository_id,
        review_id,
        severity=severity,
        category=category,
        source_type=source_type,
        language=language,
        file_path=file_path,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{repository_id}/findings/{finding_id}",
    response_model=ReviewFinding,
    summary="Get code review finding detail",
    description="Returns full validated metadata, redacted evidence, CWE/OWASP mapping, and remediation guidance.",
)
async def get_review_finding_detail(
    repository_id: str,
    finding_id: str,
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeReviewService = Depends(get_code_review_service),
) -> ReviewFinding:
    """Retrieve detailed metadata for a single finding."""
    return await service.get_finding_detail(repository_id, finding_id)


@router.post(
    "/{repository_id}/findings/{finding_id}/suggest-fix",
    response_model=FixSuggestionResponse,
    summary="Generate non-mutating fix suggestion",
    description="Returns advisory explanation, before/after snippets, and validation checklist without modifying repository files.",
)
async def suggest_fix_for_finding(
    repository_id: str,
    finding_id: str,
    payload: FixSuggestionRequest | None = None,
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeReviewService = Depends(get_code_review_service),
) -> FixSuggestionResponse:
    """Generate a grounded, non-mutating remediation recommendation."""
    return await service.suggest_fix(repository_id, finding_id, payload)
