"""Pydantic schemas for Milestone 7 AI Code Review & Security Analysis."""

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


class FindingSeverity(str, Enum):
    """Potential technical/security impact severity (distinct from confidence)."""

    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFO = "INFO"


class FindingConfidence(str, Enum):
    """Certainty level of the static/heuristic/AI observation."""

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class FindingSourceType(str, Enum):
    """Origin mechanism that produced the finding."""

    RULE_BASED = "RULE_BASED"
    STATIC_ANALYSIS = "STATIC_ANALYSIS"
    LLM_ASSISTED = "LLM_ASSISTED"


class FindingCategory(str, Enum):
    """Code quality and application security categories."""

    CODE_QUALITY = "code_quality"
    BUG_RISK = "bug_risk"
    INJECTION = "injection"
    AUTH_AND_ACCESS = "auth_and_access"
    SECRETS = "secrets"
    INSECURE_CONFIG = "insecure_config"
    CRYPTOGRAPHY = "cryptography"
    RESOURCE_MANAGEMENT = "resource_management"
    VALIDATION = "validation"
    ARCHITECTURE_RISK = "architecture_risk"


class FindingStatus(str, Enum):
    """Verification status distinguishing proven facts from hypotheses."""

    CONFIRMED_PATTERN = "confirmed_pattern"
    LIKELY_ISSUE = "likely_issue"
    NEEDS_MANUAL_REVIEW = "needs_manual_review"
    HYPOTHESIS = "hypothesis"


class ReviewScope(str, Enum):
    """Selectable scope for a repository review run."""

    FULL = "full"
    SECURITY_ONLY = "security_only"
    QUALITY_ONLY = "quality_only"


class ReviewStatus(str, Enum):
    """Lifecycle status of a repository review run."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    COMPLETED_WITH_FALLBACK = "completed_with_fallback"
    FAILED = "failed"


class RuleDefinitionMetadata(BaseModel):
    """Public metadata describing a deterministic rule in the rule registry."""

    rule_id: str
    name: str
    description: str
    category: FindingCategory
    supported_languages: list[str] = Field(default_factory=list)
    default_severity: FindingSeverity
    default_confidence: FindingConfidence
    source_type: FindingSourceType = FindingSourceType.RULE_BASED
    cwe_id: str | None = None
    owasp_category: str | None = None
    owasp_reference: str | None = None
    remediation_guidance: str
    enabled: bool = True


class ReviewFinding(BaseModel):
    """Validated, deduplicated, repository-scoped code review or security finding."""

    finding_id: str
    review_id: str
    repository_id: str
    title: str
    description: str
    category: FindingCategory
    severity: FindingSeverity
    confidence: FindingConfidence
    source_type: FindingSourceType
    status: FindingStatus = FindingStatus.LIKELY_ISSUE
    file_path: str
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    evidence: str
    recommendation: str
    rule_id: str
    language: str
    cwe_id: str | None = None
    owasp_category: str | None = None
    owasp_reference: str | None = None
    priority_score: float = Field(default=0.0, ge=0.0, le=100.0)
    priority_rationale: str | None = None
    related_symbols: list[str] = Field(default_factory=list)
    reachability_notes: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class StartReviewRequest(BaseModel):
    """Configuration payload for starting a bounded repository review."""

    scope: ReviewScope = ReviewScope.FULL
    languages: list[str] | None = Field(
        default=None,
        description="Optional subset of languages to analyze (e.g. ['python', 'typescript']).",
    )
    categories: list[FindingCategory] | None = Field(
        default=None,
        description="Optional subset of finding categories to include.",
    )
    max_files: int | None = Field(default=None, ge=1, le=500)
    ai_assisted: bool = Field(
        default=True,
        description="Enable bounded Groq LLM-assisted review over selected suspicious regions.",
    )

    @field_validator("languages")
    @classmethod
    def normalize_languages(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [item.strip().lower() for item in value if item and item.strip()]
        return cleaned or None


class ReviewSummaryCounts(BaseModel):
    """Severity and source breakdowns for a review run."""

    total_findings: int = 0
    critical: int = 0
    high: int = 0
    medium: int = 0
    low: int = 0
    info: int = 0
    rule_based_count: int = 0
    static_analysis_count: int = 0
    llm_assisted_count: int = 0


class ReviewRunResponse(BaseModel):
    """Full status and summary response for a code review & security analysis run."""

    review_id: str
    repository_id: str
    status: ReviewStatus
    scope: ReviewScope
    ai_requested: bool
    ai_used: bool
    ai_unavailable_reason: str | None = None
    model: str | None = None
    files_scanned: int = Field(default=0, ge=0)
    rules_executed: int = Field(default=0, ge=0)
    counts: ReviewSummaryCounts = Field(default_factory=ReviewSummaryCounts)
    prioritization_explanation: str
    limitations: list[str] = Field(default_factory=list)
    usage: dict[str, int] = Field(default_factory=dict)
    started_at: datetime
    completed_at: datetime | None = None
    error_message: str | None = None


class ReviewFindingsResponse(BaseModel):
    """Filtered, paginated findings belonging to a specific review run."""

    review_id: str
    repository_id: str
    total: int = Field(..., ge=0)
    limit: int = Field(..., ge=1)
    offset: int = Field(..., ge=0)
    items: list[ReviewFinding] = Field(default_factory=list)


class ReviewHistoryResponse(BaseModel):
    """Historical list of review runs for a repository."""

    repository_id: str
    total: int = Field(..., ge=0)
    items: list[ReviewRunResponse] = Field(default_factory=list)


class FixSuggestionRequest(BaseModel):
    """Optional parameters when requesting a non-mutating fix suggestion."""

    include_llm_refinement: bool = True


class FixSuggestionResponse(BaseModel):
    """Grounded, non-mutating remediation recommendation for a specific finding."""

    finding_id: str
    review_id: str
    repository_id: str
    rule_id: str
    file_path: str
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    applied: bool = Field(
        default=False,
        description="Always false: RepoSage AI never automatically modifies repository files.",
    )
    disclaimer: str = (
        "Advisory suggestion only. Repository files are never automatically modified; "
        "review and test changes before applying."
    )
    explanation: str
    why_it_matters: str
    suggested_correction: str
    before_snippet: str
    after_snippet: str | None = None
    potential_side_effects: list[str] = Field(default_factory=list)
    validation_steps: list[str] = Field(default_factory=list)
    llm_generated: bool = False
    model: str | None = None
