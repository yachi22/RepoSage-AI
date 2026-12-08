"""Service layer executing bounded LangGraph repository investigations."""

import asyncio
import time

from typing import TYPE_CHECKING

from fastapi import status

from app.agents.nodes import InvestigationNodes
from app.agents.state import InvestigationGraphState
from app.agents.workflow import build_investigation_graph
from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.rag.llm_provider import LLMProviderProtocol
from app.rag.retrieval_service import RetrievalService
from app.schemas.investigation import (
    InvestigateRepositoryRequest,
    InvestigateRepositoryResponse,
)
from app.services.repository_store import RepositoryStoreProtocol

if TYPE_CHECKING:
    from app.code_intelligence.intelligence_service import CodeIntelligenceService

logger = get_logger(__name__)


class InvestigationService:
    """Runs bounded, read-only LangGraph repository investigations."""

    def __init__(
        self,
        settings: Settings,
        repository_store: RepositoryStoreProtocol,
        retrieval_service: RetrievalService,
        llm_provider: LLMProviderProtocol,
        code_intelligence_service: "CodeIntelligenceService | None" = None,
    ) -> None:
        self._settings = settings
        self._nodes = InvestigationNodes(
            settings=settings,
            repository_store=repository_store,
            retrieval_service=retrieval_service,
            llm_provider=llm_provider,
            code_intelligence_service=code_intelligence_service,
        )
        self._graph = build_investigation_graph(self._nodes)

    async def investigate_repository(
        self,
        repository_id: str,
        request: InvestigateRepositoryRequest,
    ) -> InvestigateRepositoryResponse:
        """Execute the compiled LangGraph investigation workflow within timeout and depth bounds."""
        started = time.monotonic()
        initial_state: InvestigationGraphState = {
            "repository_id": repository_id,
            "original_question": request.question,
            "language_filter": request.language,
            "top_k_per_query": request.top_k_per_query,
            "investigation_plan": None,
            "subquestions": [],
            "current_iteration": 0,
            "maximum_iterations": request.max_iterations,
            "search_queries": [],
            "executed_queries": [],
            "retrieved_evidence": [],
            "structural_context": "",
            "evidence_by_subquestion": {},
            "unanswered_subquestions": [],
            "needs_more_retrieval": False,
            "evaluation_rationale": "",
            "investigation_status": "pending",
            "raw_report": None,
            "final_report": None,
            "citations": [],
            "errors": [],
            "token_usage": {},
        }

        try:
            final_state = await asyncio.wait_for(
                self._graph.ainvoke(initial_state),
                timeout=self._settings.agent_timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            logger.warning(
                "Investigation for repository '%s' timed out after %.1fs",
                repository_id,
                self._settings.agent_timeout_seconds,
            )
            raise AppError(
                message=(
                    f"Repository investigation timed out after "
                    f"{self._settings.agent_timeout_seconds:.0f}s."
                ),
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                error_code="investigation_timeout",
            ) from exc

        report_dict = final_state.get("final_report")
        if not report_dict:
            raise AppError(
                message="Investigation workflow terminated without producing a report.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="investigation_failed",
            )

        response = InvestigateRepositoryResponse.model_validate(report_dict)
        logger.info(
            "Investigation for '%s' finished in %.3fs (status=%s, iterations=%d, evidence=%d, citations=%d)",
            repository_id,
            time.monotonic() - started,
            response.status.value,
            response.iterations,
            response.evidence_count,
            len(response.citations),
        )
        return response
