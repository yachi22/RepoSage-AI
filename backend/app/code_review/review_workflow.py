"""Bounded LangGraph workflow orchestrating deterministic rules, M6 context, LLM review, and validation."""

import asyncio
from datetime import datetime, timezone
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.code_intelligence.intelligence_service import (
    CodeIntelligenceService,
    _reconstruct_sources_from_persisted_chunks,
)
from app.code_review.context_analyzer import (
    enrich_findings_with_call_context,
    generate_static_cross_file_findings,
    load_m6_review_context,
)
from app.code_review.llm_reviewer import (
    SuspiciousRegion,
    run_llm_assisted_review,
    select_suspicious_regions,
)
from app.code_review.rule_registry import (
    ParsedReviewFile,
    RuleDefinition,
    RuleDetectionContext,
    RuleRegistry,
)
from app.code_review.validator import validate_and_prioritize_findings
from app.core.config import Settings
from app.core.logging import get_logger
from app.ingestion.code_parser import parse_source_bytes
from app.rag.llm_provider import LLMProviderProtocol
from app.schemas.code_intelligence import CodeSymbol, GraphNode
from app.schemas.code_review import (
    FindingCategory,
    FindingSeverity,
    FindingSourceType,
    ReviewFinding,
    ReviewRunResponse,
    ReviewScope,
    ReviewStatus,
    ReviewSummaryCounts,
)
from app.schemas.ingestion import CodeChunk
from app.services.graph_store import GraphStoreProtocol
from app.services.repository_store import RepositoryStoreProtocol

logger = get_logger(__name__)


class ReviewGraphState(TypedDict):
    """Typed state passed across bounded LangGraph review workflow nodes."""

    repository_id: str
    review_id: str
    scope: ReviewScope
    languages: list[str] | None
    categories: list[FindingCategory] | None
    max_files: int
    ai_requested: bool
    started_at: datetime

    selected_rules: list[RuleDefinition]
    parsed_files: dict[str, ParsedReviewFile]
    chunks: list[CodeChunk]
    symbols_by_file: dict[str, list[CodeSymbol]]
    nodes_by_id: dict[str, GraphNode]
    reverse_calls: dict[str, list[str]]
    circular_deps: list[list[str]]

    deterministic_findings: list[ReviewFinding]
    static_findings: list[ReviewFinding]
    suspicious_regions: list[SuspiciousRegion]
    llm_findings: list[ReviewFinding]
    final_findings: list[ReviewFinding]
    rejected_llm_count: int

    ai_used: bool
    ai_unavailable_reason: str | None
    model: str | None
    usage: dict[str, int]
    limitations: list[str]
    review_run: ReviewRunResponse | None


def _parse_files_sync(
    *,
    files,
    chunks: list[CodeChunk],
    languages: list[str] | None,
    max_files: int,
) -> dict[str, ParsedReviewFile]:
    """Reconstruct and Tree-sitter parse persisted repository files up to max_files."""
    lang_filter = {lang.lower() for lang in languages} if languages else None
    scanned = _reconstruct_sources_from_persisted_chunks(files, chunks)
    parsed_map: dict[str, ParsedReviewFile] = {}

    for item in scanned:
        if lang_filter is not None and item.language.lower() not in lang_filter:
            continue
        if len(parsed_map) >= max_files:
            break
        try:
            tree = parse_source_bytes(
                item.content_bytes,
                relative_path=item.relative_path,
                language=item.language,
                grammar_key=item.grammar_key,
            )
            source_text = item.content_bytes.decode("utf-8", errors="replace")
            parsed_map[item.relative_path] = ParsedReviewFile(
                file_path=item.relative_path,
                language=item.language,
                grammar_key=item.grammar_key,
                content_bytes=item.content_bytes,
                source_text=source_text,
                lines=source_text.splitlines(),
                parsed_tree=tree,
            )
        except Exception as exc:
            logger.warning("Skipping review parse for '%s': %s", item.relative_path, type(exc).__name__)
    return parsed_map


def _run_rules_sync(
    *,
    repository_id: str,
    review_id: str,
    parsed_files: dict[str, ParsedReviewFile],
    symbols_by_file: dict[str, list[CodeSymbol]],
    selected_rules: list[RuleDefinition],
    rule_registry: RuleRegistry,
) -> list[ReviewFinding]:
    """Execute deterministic quality & security rules across all parsed files."""
    out: list[ReviewFinding] = []
    for file_path, pf in sorted(parsed_files.items()):
        ctx = RuleDetectionContext(
            repository_id=repository_id,
            review_id=review_id,
            parsed_file=pf,
            file_symbols=symbols_by_file.get(file_path, []),
        )
        out.extend(rule_registry.run_on_file(ctx, selected_rules))
    return out


class ReviewWorkflowNodes:
    """Explicit bounded nodes backing the M7 LangGraph review StateGraph."""

    def __init__(
        self,
        *,
        settings: Settings,
        repository_store: RepositoryStoreProtocol,
        graph_store: GraphStoreProtocol,
        code_intelligence_service: CodeIntelligenceService,
        rule_registry: RuleRegistry,
        llm_provider: LLMProviderProtocol | None,
    ) -> None:
        self._settings = settings
        self._repository_store = repository_store
        self._graph_store = graph_store
        self._code_intel = code_intelligence_service
        self._registry = rule_registry
        self._llm = llm_provider

    async def validate_request(self, state: ReviewGraphState) -> dict[str, Any]:
        """Step 1: Select applicable rules from registry and record scope bounds."""
        selected = self._registry.select_rules(
            scope=state["scope"],
            languages=state["languages"],
            categories=state["categories"],
        )
        limitations = [
            "Static & AI-assisted review only: repository source code is never executed and tests are not run.",
            "Static call-graph reachability indicates structural paths and is not equivalent to proven runtime taint tracking.",
            "This review is an engineering aid, not a substitute for professional penetration testing or security auditing.",
        ]
        return {
            "selected_rules": selected,
            "limitations": limitations,
            "ai_used": False,
            "ai_unavailable_reason": None,
            "rejected_llm_count": 0,
            "usage": {},
        }

    async def load_context(self, state: ReviewGraphState) -> dict[str, Any]:
        """Step 2: Load persisted repository chunks, parse Tree-sitter ASTs, and load M6 context."""
        inventory = await self._repository_store.get_inventory(state["repository_id"])
        if inventory is None:
            raise ValueError(f"Repository '{state['repository_id']}' not found")

        parsed_files = await asyncio.to_thread(
            _parse_files_sync,
            files=inventory.files,
            chunks=inventory.chunks,
            languages=state["languages"],
            max_files=state["max_files"],
        )
        symbols_by_file, nodes_by_id, reverse_calls, circular_deps = await load_m6_review_context(
            repository_id=state["repository_id"],
            code_intelligence_service=self._code_intel,
            graph_store=self._graph_store,
        )
        return {
            "parsed_files": parsed_files,
            "chunks": inventory.chunks,
            "symbols_by_file": symbols_by_file,
            "nodes_by_id": nodes_by_id,
            "reverse_calls": reverse_calls,
            "circular_deps": circular_deps,
        }

    async def run_deterministic_rules(self, state: ReviewGraphState) -> dict[str, Any]:
        """Step 3: Execute rule-based AST quality & security detectors."""
        det_findings = await asyncio.to_thread(
            _run_rules_sync,
            repository_id=state["repository_id"],
            review_id=state["review_id"],
            parsed_files=state["parsed_files"],
            symbols_by_file=state["symbols_by_file"],
            selected_rules=state["selected_rules"],
            rule_registry=self._registry,
        )
        return {"deterministic_findings": det_findings}

    async def collect_static_evidence(self, state: ReviewGraphState) -> dict[str, Any]:
        """Step 4: Enrich deterministic findings with M6 call reachability & cross-file checks."""
        enriched_det = enrich_findings_with_call_context(
            findings=state["deterministic_findings"],
            symbols_by_file=state["symbols_by_file"],
            nodes_by_id=state["nodes_by_id"],
            reverse_calls=state["reverse_calls"],
        )
        cross_file = generate_static_cross_file_findings(
            repository_id=state["repository_id"],
            review_id=state["review_id"],
            scope=state["scope"],
            categories=state["categories"],
            parsed_files=state["parsed_files"],
            symbols_by_file=state["symbols_by_file"],
            circular_deps=state["circular_deps"],
        )
        return {
            "deterministic_findings": enriched_det,
            "static_findings": cross_file,
        }

    async def select_suspicious_regions(self, state: ReviewGraphState) -> dict[str, Any]:
        """Step 5: Select bounded, secret-redacted code regions for optional AI inspection."""
        if not state["ai_requested"]:
            return {"suspicious_regions": []}
        combined = [*state["deterministic_findings"], *state["static_findings"]]
        regions = select_suspicious_regions(
            parsed_files=state["parsed_files"],
            chunks=state["chunks"],
            deterministic_findings=combined,
            max_regions=self._settings.review_max_llm_chunks,
            max_context_chars=self._settings.review_max_context_chars,
            scope=state["scope"],
        )
        return {"suspicious_regions": regions}

    async def perform_llm_review(self, state: ReviewGraphState) -> dict[str, Any]:
        """Step 6: Run bounded Groq review over suspicious regions with deterministic fallback."""
        if not state["ai_requested"]:
            return {
                "llm_findings": [],
                "ai_used": False,
                "ai_unavailable_reason": "AI-assisted review disabled by request.",
                "model": None,
                "usage": {},
            }

        combined = [*state["deterministic_findings"], *state["static_findings"]]
        llm_findings, usage, model_used, reason = await run_llm_assisted_review(
            repository_id=state["repository_id"],
            review_id=state["review_id"],
            regions=state["suspicious_regions"],
            deterministic_findings=combined,
            parsed_files=state["parsed_files"],
            llm_provider=self._llm,
            scope=state["scope"],
            categories=state["categories"],
            max_llm_calls=self._settings.review_max_llm_calls,
        )
        return {
            "llm_findings": llm_findings,
            "ai_used": model_used is not None and reason is None,
            "ai_unavailable_reason": reason,
            "model": model_used,
            "usage": usage,
        }

    async def validate_and_deduplicate(self, state: ReviewGraphState) -> dict[str, Any]:
        """Step 7: Validate paths/lines/ownership, redact secrets, deduplicate, and score priority."""
        raw_all = [
            *state["deterministic_findings"],
            *state["static_findings"],
            *state["llm_findings"],
        ]
        validated, rejected = validate_and_prioritize_findings(
            repository_id=state["repository_id"],
            raw_findings=raw_all,
            parsed_files=state["parsed_files"],
            rule_registry=self._registry,
        )
        return {
            "final_findings": validated,
            "rejected_llm_count": rejected,
        }

    async def generate_report(self, state: ReviewGraphState) -> dict[str, Any]:
        """Step 8: Assemble structured ReviewRunResponse with counts and limitations."""
        findings = state["final_findings"]
        counts = ReviewSummaryCounts(
            total_findings=len(findings),
            critical=sum(1 for f in findings if f.severity == FindingSeverity.CRITICAL),
            high=sum(1 for f in findings if f.severity == FindingSeverity.HIGH),
            medium=sum(1 for f in findings if f.severity == FindingSeverity.MEDIUM),
            low=sum(1 for f in findings if f.severity == FindingSeverity.LOW),
            info=sum(1 for f in findings if f.severity == FindingSeverity.INFO),
            rule_based_count=sum(
                1 for f in findings if f.source_type == FindingSourceType.RULE_BASED
            ),
            static_analysis_count=sum(
                1 for f in findings if f.source_type == FindingSourceType.STATIC_ANALYSIS
            ),
            llm_assisted_count=sum(
                1 for f in findings if f.source_type == FindingSourceType.LLM_ASSISTED
            ),
        )
        status_val = (
            ReviewStatus.COMPLETED_WITH_FALLBACK
            if state["ai_requested"] and not state["ai_used"]
            else ReviewStatus.COMPLETED
        )
        limitations = list(state["limitations"])
        if state["rejected_llm_count"] > 0:
            limitations.append(
                f"Rejected {state['rejected_llm_count']} ungrounded candidate finding(s) lacking valid repository file/line evidence."
            )
        if state["ai_unavailable_reason"] and state["ai_requested"]:
            limitations.append(state["ai_unavailable_reason"])

        run = ReviewRunResponse(
            review_id=state["review_id"],
            repository_id=state["repository_id"],
            status=status_val,
            scope=state["scope"],
            ai_requested=state["ai_requested"],
            ai_used=state["ai_used"],
            ai_unavailable_reason=state["ai_unavailable_reason"],
            model=state["model"],
            files_scanned=len(state["parsed_files"]),
            rules_executed=len(state["selected_rules"]),
            counts=counts,
            prioritization_explanation=(
                "Findings are ordered by priority score combining Severity (potential impact, max 50), "
                "Confidence (evidence certainty, max 30), Origin reliability (Rule-Based 10 > Static Analysis 8 > LLM 3), "
                "and static entry-caller reachability (+10). Low-confidence issues remain marked needs_manual_review or hypothesis."
            ),
            limitations=limitations,
            usage=state["usage"],
            started_at=state["started_at"],
            completed_at=datetime.now(timezone.utc),
        )
        return {"review_run": run}


def build_review_workflow(nodes: ReviewWorkflowNodes):
    """Compile the bounded LangGraph StateGraph for Milestone 7 review execution."""
    builder = StateGraph(ReviewGraphState)
    builder.add_node("validate_request", nodes.validate_request)
    builder.add_node("load_context", nodes.load_context)
    builder.add_node("run_deterministic_rules", nodes.run_deterministic_rules)
    builder.add_node("collect_static_evidence", nodes.collect_static_evidence)
    builder.add_node("select_suspicious_regions", nodes.select_suspicious_regions)
    builder.add_node("perform_llm_review", nodes.perform_llm_review)
    builder.add_node("validate_and_deduplicate", nodes.validate_and_deduplicate)
    builder.add_node("generate_report", nodes.generate_report)

    builder.add_edge(START, "validate_request")
    builder.add_edge("validate_request", "load_context")
    builder.add_edge("load_context", "run_deterministic_rules")
    builder.add_edge("run_deterministic_rules", "collect_static_evidence")
    builder.add_edge("collect_static_evidence", "select_suspicious_regions")
    builder.add_edge("select_suspicious_regions", "perform_llm_review")
    builder.add_edge("perform_llm_review", "validate_and_deduplicate")
    builder.add_edge("validate_and_deduplicate", "generate_report")
    builder.add_edge("generate_report", END)

    return builder.compile()
