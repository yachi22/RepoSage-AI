"""Pydantic schemas for LangGraph-powered repository investigation."""

from enum import Enum

from pydantic import BaseModel, Field, field_validator

from app.schemas.rag import CitationItem


class InvestigationConfidence(str, Enum):
    """Confidence levels assigned to an investigation report."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INSUFFICIENT = "insufficient"


class InvestigationStatus(str, Enum):
    """Final execution status of an agentic repository investigation."""

    COMPLETED = "completed"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    FAILED = "failed"


class InvestigateRepositoryRequest(BaseModel):
    """Request payload for running a bounded LangGraph repository investigation."""

    question: str = Field(
        ...,
        min_length=1,
        max_length=10000,
        description="Investigation question or objective about the repository.",
    )
    max_iterations: int = Field(
        default=2,
        ge=1,
        le=10,
        description="Maximum bounded retrieval-and-evaluation cycles.",
    )
    top_k_per_query: int = Field(
        default=5,
        ge=1,
        le=25,
        description="Maximum retrieved chunks per planned search query.",
    )
    language: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Optional programming language filter across retrieval steps.",
    )

    @field_validator("question")
    @classmethod
    def strip_and_validate_question(cls, value: str) -> str:
        """Ensure investigation question is non-blank after trimming whitespace."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Investigation question must not be blank.")
        return cleaned

    @field_validator("language")
    @classmethod
    def normalize_language(cls, value: str | None) -> str | None:
        """Normalize optional language filter to lowercase."""
        if value is None:
            return None
        cleaned = value.strip().lower()
        return cleaned or None


class InvestigationPlan(BaseModel):
    """Structured planner output produced by Node B."""

    objective: str = Field(..., min_length=1)
    subquestions: list[str] = Field(default_factory=list)
    suggested_areas: list[str] = Field(default_factory=list)
    search_queries: list[str] = Field(default_factory=list)
    strategy: str = Field(default="")
    expected_evidence: list[str] = Field(default_factory=list)


class SubquestionCoverage(BaseModel):
    """Evidence mapping for a single planned subquestion."""

    subquestion: str
    answered: bool
    supporting_citation_ids: list[str] = Field(default_factory=list)
    notes: str = ""


class EvidenceEvaluation(BaseModel):
    """Structured evaluator output produced by Node D."""

    answered_subquestions: list[str] = Field(default_factory=list)
    unanswered_subquestions: list[str] = Field(default_factory=list)
    needs_more_retrieval: bool = False
    followup_queries: list[str] = Field(default_factory=list)
    rationale: str = ""
    subquestion_coverage: list[SubquestionCoverage] = Field(default_factory=list)


class InvestigationFinding(BaseModel):
    """Single evidence-backed finding inside an investigation report."""

    title: str
    explanation: str
    reasoning: str = ""
    citation_ids: list[str] = Field(default_factory=list)


class InvestigationReportData(BaseModel):
    """Structured report payload produced by Node F before citation validation."""

    objective: str
    executive_summary: str
    findings: list[InvestigationFinding] = Field(default_factory=list)
    technical_explanation: str = ""
    evidence_backed_reasoning: str = ""
    unanswered_questions: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    confidence: InvestigationConfidence = InvestigationConfidence.MEDIUM
    cited_ids: list[str] = Field(default_factory=list)


class InvestigateRepositoryResponse(BaseModel):
    """Final validated investigation report returned by POST /investigate."""

    repository_id: str
    question: str
    status: InvestigationStatus
    objective: str
    summary: str
    technical_explanation: str = ""
    evidence_backed_reasoning: str = ""
    findings: list[InvestigationFinding] = Field(default_factory=list)
    citations: list[CitationItem] = Field(default_factory=list)
    unanswered_questions: list[str] = Field(default_factory=list)
    iterations: int = Field(..., ge=0)
    evidence_count: int = Field(..., ge=0)
    confidence: InvestigationConfidence
    limitations: list[str] = Field(default_factory=list)
    model: str
    usage: dict[str, int] = Field(default_factory=dict)
