"""High-level coordinator service for Milestone 7 AI Code Review & Security Analysis."""

import asyncio
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import status

from app.code_intelligence.intelligence_service import CodeIntelligenceService
from app.code_review.fix_suggester import generate_fix_suggestion
from app.code_review.review_workflow import ReviewWorkflowNodes, build_review_workflow
from app.code_review.secret_redactor import redact_line_secrets
from app.code_review.security_rules import build_default_rule_registry
from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.rag.llm_provider import LLMProviderProtocol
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
    RuleDefinitionMetadata,
    StartReviewRequest,
)
from app.schemas.ingestion import RepositoryMetadata
from app.services.graph_store import GraphStoreProtocol
from app.services.repository_store import RepositoryStoreProtocol
from app.services.review_store import ReviewStoreProtocol

logger = get_logger(__name__)


class CodeReviewService:
    """Coordinating service for bounded LangGraph security/quality reviews, queries, and fix suggestions."""

    def __init__(
        self,
        *,
        settings: Settings,
        repository_store: RepositoryStoreProtocol,
        graph_store: GraphStoreProtocol,
        review_store: ReviewStoreProtocol,
        code_intelligence_service: CodeIntelligenceService,
        llm_provider: LLMProviderProtocol | None = None,
    ) -> None:
        self._settings = settings
        self._repository_store = repository_store
        self._graph_store = graph_store
        self._review_store = review_store
        self._code_intel = code_intelligence_service
        self._llm = llm_provider
        self._registry = build_default_rule_registry()
        self._nodes = ReviewWorkflowNodes(
            settings=settings,
            repository_store=repository_store,
            graph_store=graph_store,
            code_intelligence_service=code_intelligence_service,
            rule_registry=self._registry,
            llm_provider=llm_provider,
        )
        self._workflow = build_review_workflow(self._nodes)

    def list_rules(self) -> list[RuleDefinitionMetadata]:
        """Return metadata for all configured code quality and security rules."""
        return self._registry.list_metadata()

    async def _require_repository(self, repository_id: str) -> RepositoryMetadata:
        meta = await self._repository_store.get_repository_metadata(repository_id)
        if meta is None:
            raise AppError(
                message=f"Repository '{repository_id}' was not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="repository_not_found",
            )
        return meta

    async def start_review(
        self,
        repository_id: str,
        request: StartReviewRequest,
    ) -> ReviewRunResponse:
        """Execute a bounded code review & security analysis workflow and persist findings."""
        await self._require_repository(repository_id)
        review_id = uuid4().hex[:24]
        started_at = datetime.now(timezone.utc)
        max_files = min(
            request.max_files or self._settings.review_max_files,
            self._settings.review_max_files,
        )

        initial_state = {
            "repository_id": repository_id,
            "review_id": review_id,
            "scope": request.scope,
            "languages": request.languages,
            "categories": request.categories,
            "max_files": max_files,
            "ai_requested": request.ai_assisted,
            "started_at": started_at,
        }

        try:
            final_state = await asyncio.wait_for(
                self._workflow.ainvoke(initial_state),
                timeout=self._settings.review_timeout_seconds,
            )
        except TimeoutError as exc:
            logger.warning("Code review timed out for repository '%s'", repository_id)
            raise AppError(
                message="Code review exceeded maximum execution time.",
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                error_code="review_timeout",
            ) from exc

        run: ReviewRunResponse | None = final_state.get("review_run")
        findings: list[ReviewFinding] = final_state.get("final_findings", [])
        if run is None:
            raise AppError(
                message="Code review workflow failed to generate a report.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="review_failed",
            )

        await self._review_store.save_review_run(run, findings)
        logger.info(
            "Code review '%s' completed for '%s' (findings=%d, status=%s)",
            review_id,
            repository_id,
            len(findings),
            run.status.value,
        )
        return run

    async def get_review(
        self, repository_id: str, review_id: str
    ) -> ReviewRunResponse:
        """Fetch status and summary for a review run owned by repository_id."""
        await self._require_repository(repository_id)
        run = await self._review_store.get_review_run(repository_id, review_id)
        if run is None:
            raise AppError(
                message=f"Review '{review_id}' was not found for repository '{repository_id}'.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="review_not_found",
            )
        return run

    async def list_reviews(self, repository_id: str) -> ReviewHistoryResponse:
        """List historical review runs belonging to repository_id."""
        await self._require_repository(repository_id)
        runs = await self._review_store.list_review_runs(repository_id, limit=50)
        return ReviewHistoryResponse(
            repository_id=repository_id,
            total=len(runs),
            items=runs,
        )

    async def get_review_findings(
        self,
        repository_id: str,
        review_id: str,
        *,
        severity: FindingSeverity | None = None,
        category: FindingCategory | None = None,
        source_type: FindingSourceType | None = None,
        language: str | None = None,
        file_path: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> ReviewFindingsResponse:
        """Query filtered and paginated findings for a review run."""
        await self.get_review(repository_id, review_id)
        resolved_limit = limit if limit is not None else self._settings.review_default_page_size
        if resolved_limit < 1 or resolved_limit > self._settings.review_max_page_size:
            raise AppError(
                message=f"limit ({resolved_limit}) must be between 1 and {self._settings.review_max_page_size}.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_pagination_limit",
            )
        if offset < 0:
            raise AppError(
                message="offset must be >= 0.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_pagination_offset",
            )

        items, total = await self._review_store.query_review_findings(
            repository_id,
            review_id,
            severity=severity,
            category=category,
            source_type=source_type,
            language=language,
            file_path=file_path,
            limit=resolved_limit,
            offset=offset,
        )
        return ReviewFindingsResponse(
            review_id=review_id,
            repository_id=repository_id,
            total=total,
            limit=resolved_limit,
            offset=offset,
            items=items,
        )

    async def get_finding_detail(
        self, repository_id: str, finding_id: str
    ) -> ReviewFinding:
        """Fetch finding detail strictly enforcing repository ownership."""
        await self._require_repository(repository_id)
        finding = await self._review_store.get_finding(repository_id, finding_id)
        if finding is None:
            raise AppError(
                message=f"Finding '{finding_id}' was not found in repository '{repository_id}'.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="finding_not_found",
            )
        return finding

    async def suggest_fix(
        self,
        repository_id: str,
        finding_id: str,
        request: FixSuggestionRequest | None = None,
    ) -> FixSuggestionResponse:
        """Generate grounded, non-mutating remediation advice for a finding."""
        finding = await self.get_finding_detail(repository_id, finding_id)
        include_llm = request.include_llm_refinement if request is not None else True

        source_snippet = finding.evidence
        inventory = await self._repository_store.get_inventory(repository_id)
        if inventory is not None:
            matching_chunks = sorted(
                (
                    c
                    for c in inventory.chunks
                    if c.relative_path == finding.file_path
                    and not (c.end_line < finding.start_line or c.start_line > finding.end_line)
                ),
                key=lambda c: (c.end_line - c.start_line, c.start_line),
            )
            if matching_chunks:
                focused = matching_chunks[0]
                chunk_lines = focused.source_code.splitlines()
                if len(focused.source_code) > 2500 and len(chunk_lines) > 40:
                    rel_start = max(0, (finding.start_line - focused.start_line) - 15)
                    rel_end = min(len(chunk_lines), (finding.end_line - focused.start_line) + 16)
                    raw_code = "\n".join(chunk_lines[rel_start:rel_end])[:2500]
                else:
                    raw_code = focused.source_code[:2500]
                if raw_code.strip():
                    source_snippet = "\n".join(
                        redact_line_secrets(line) for line in raw_code.splitlines()
                    )

        return await generate_fix_suggestion(
            finding=finding,
            source_snippet=source_snippet,
            llm_provider=self._llm if include_llm else None,
            include_llm_refinement=include_llm,
        )
