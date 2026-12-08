"""Typed LangGraph state definition for repository investigation workflows."""

from typing import Any, TypedDict


class InvestigationGraphState(TypedDict):
    """Bounded shared state passed across LangGraph investigation nodes."""

    repository_id: str
    original_question: str
    language_filter: str | None
    top_k_per_query: int
    investigation_plan: dict[str, Any] | None
    subquestions: list[str]
    current_iteration: int
    maximum_iterations: int
    search_queries: list[str]
    executed_queries: list[str]
    retrieved_evidence: list[dict[str, Any]]
    structural_context: str
    evidence_by_subquestion: dict[str, list[str]]
    unanswered_subquestions: list[str]
    needs_more_retrieval: bool
    evaluation_rationale: str
    investigation_status: str
    raw_report: dict[str, Any] | None
    final_report: dict[str, Any] | None
    citations: list[dict[str, Any]]
    errors: list[str]
    token_usage: dict[str, int]
