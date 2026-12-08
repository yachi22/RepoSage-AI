"""LangGraph node implementations and routing logic for repository investigation."""

import json
import re
from typing import TYPE_CHECKING, Any, Literal

from fastapi import status
from pydantic import ValidationError

from app.agents.prompts import (
    EVALUATOR_SYSTEM_PROMPT,
    PLANNER_SYSTEM_PROMPT,
    REPORT_SYSTEM_PROMPT,
)
from app.agents.state import InvestigationGraphState
from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.rag.context_builder import _truncate_code_on_line_boundary, build_rag_context
from app.rag.llm_provider import LLMMessage, LLMProviderProtocol
from app.rag.retrieval_service import RetrievalService
from app.schemas.code_intelligence import CallChainRequest
from app.schemas.investigation import (
    EvidenceEvaluation,
    InvestigationConfidence,
    InvestigationFinding,
    InvestigationPlan,
    InvestigationReportData,
    InvestigationStatus,
)
from app.schemas.rag import (
    CitationItem,
    IndexingStatus,
    SearchResultItem,
    SemanticSearchRequest,
)
from app.services.repository_store import RepositoryStoreProtocol

if TYPE_CHECKING:
    from app.code_intelligence.intelligence_service import CodeIntelligenceService

logger = get_logger(__name__)

_STRUCTURAL_QUERY_KEYWORDS = frozenset(
    {
        "architecture",
        "structure",
        "depend",
        "dependency",
        "dependencies",
        "circular",
        "cycle",
        "import",
        "imports",
        "call",
        "calls",
        "caller",
        "callee",
        "trace",
        "flow",
        "reach",
        "layer",
        "layers",
        "module",
        "modules",
        "entry",
        "entrypoint",
        "bottleneck",
    }
)

_INLINE_CITATION_RE = re.compile(r"\[(\d+)\]")
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)


def _strip_json_fences(raw: str) -> str:
    candidate = raw.strip()
    if candidate.startswith("```"):
        candidate = _CODE_FENCE_RE.sub("", candidate).strip()
    return candidate


def _accumulate_usage(
    existing: dict[str, int],
    new_usage: dict[str, int],
) -> dict[str, int]:
    merged = dict(existing)
    for key, val in new_usage.items():
        if isinstance(val, int):
            merged[key] = merged.get(key, 0) + val
    return merged


def _evidence_dicts_to_search_items(evidence: list[dict[str, Any]]) -> list[SearchResultItem]:
    return [
        SearchResultItem(
            chunk_id=str(item["chunk_id"]),
            relative_path=str(item["relative_path"]),
            symbol_name=str(item["symbol_name"]),
            symbol_type=str(item["symbol_type"]),
            language=str(item["language"]),
            start_line=int(item["start_line"]),
            end_line=int(item["end_line"]),
            parent_symbol=item.get("parent_symbol"),
            similarity_score=float(item.get("similarity_score", 0.0)),
            source_code=str(item["source_code"]),
        )
        for item in evidence
    ]


def _build_citation_context_block(
    evidence: list[dict[str, Any]],
    *,
    max_context_chars: int,
) -> tuple[str, dict[str, dict[str, Any]]]:
    """Format bounded <repository_context> preserving each item's exact citation_id."""
    if not evidence:
        return "", {}

    # Preserve exact evidence citation IDs while bounding total characters via build_rag_context
    search_items = _evidence_dicts_to_search_items(evidence)
    if len(search_items) > 4:
        per_chunk_cap = max(700, max_context_chars // min(len(search_items), 10))
        bounded_items: list[SearchResultItem] = []
        for item in search_items:
            if len(item.source_code) > per_chunk_cap:
                trimmed = _truncate_code_on_line_boundary(item.source_code, per_chunk_cap)
                if trimmed:
                    bounded_items.append(item.model_copy(update={"source_code": trimmed}))
                    continue
            bounded_items.append(item)
        search_items = bounded_items
    assembled = build_rag_context(
        search_items,
        max_context_chars=max_context_chars,
        max_chunks=len(search_items),
    )

    chunk_id_to_evidence = {str(item["chunk_id"]): item for item in evidence}
    blocks: list[str] = []
    included_by_cid: dict[str, dict[str, Any]] = {}

    for ctx_chunk in assembled.ordered_chunks:
        ev = chunk_id_to_evidence[ctx_chunk.chunk_id]
        cid = str(ev["citation_id"])
        symbol_desc = (
            f"{ev['symbol_type']} {ev['parent_symbol']}.{ev['symbol_name']}"
            if ev.get("parent_symbol")
            else f"{ev['symbol_type']} {ev['symbol_name']}"
        )
        blocks.append(
            f'[SOURCE_BLOCK citation_id="{cid}" path="{ev["relative_path"]}" '
            f'lines="{ev["start_line"]}-{ev["end_line"]}" language="{ev["language"]}" '
            f'symbol="{symbol_desc}"]\n'
            f"```{ev['language']}\n"
            f"{ctx_chunk.source_code}\n"
            f"```\n"
            f"[/SOURCE_BLOCK]"
        )
        included_by_cid[cid] = ev

    return "\n\n".join(blocks), included_by_cid


def _filter_citation_ids_and_strip_text(
    text: str,
    valid_cids: set[str],
    errors_out: list[str],
) -> tuple[str, list[str]]:
    """Return validated inline citation IDs and strip any unknown [N] markers from text."""
    found = _INLINE_CITATION_RE.findall(text)
    kept: list[str] = []
    unknown: set[str] = set()
    for cid in found:
        if cid in valid_cids:
            if cid not in kept:
                kept.append(cid)
        else:
            unknown.add(cid)

    cleaned = text
    if unknown:
        errors_out.append(f"Rejected unknown citation ID(s): {sorted(unknown)}")
        logger.warning("Rejected unknown investigation citation ID(s): %s", sorted(unknown))

        def _replace(match: re.Match[str]) -> str:
            return "" if match.group(1) in unknown else match.group(0)

        cleaned = _INLINE_CITATION_RE.sub(_replace, cleaned)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()

    return cleaned, kept


class InvestigationNodes:
    """Collection of bounded, read-only LangGraph nodes for repository investigation."""

    def __init__(
        self,
        settings: Settings,
        repository_store: RepositoryStoreProtocol,
        retrieval_service: RetrievalService,
        llm_provider: LLMProviderProtocol,
        code_intelligence_service: "CodeIntelligenceService | None" = None,
    ) -> None:
        self._settings = settings
        self._repository_store = repository_store
        self._retrieval_service = retrieval_service
        self._llm_provider = llm_provider
        self._code_intelligence_service = code_intelligence_service

    async def _collect_structural_evidence(
        self, repository_id: str, question: str
    ) -> str:
        """Collect bounded deterministic static architecture/call-chain context when relevant."""
        if self._code_intelligence_service is None:
            return ""
        tokens = set(re.findall(r"[a-zA-Z_]+", question.lower()))
        if not (tokens & _STRUCTURAL_QUERY_KEYWORDS):
            return ""
        try:
            overview = await self._code_intelligence_service.get_architecture_overview(
                repository_id, include_llm_summary=False
            )
            lines = [
                f"Static Summary: {overview.summary}",
                f"Modules ({len(overview.detected_modules)}): {', '.join(overview.detected_modules[:20])}",
                f"Important Files: {', '.join(overview.important_files[:8])}",
                f"Entry Points: {', '.join(e.name for e in overview.entry_points[:8]) or 'none'}",
                f"Circular Dependencies: {json.dumps(overview.circular_dependencies[:5])}",
                f"Isolated Modules: {', '.join(overview.isolated_modules[:10]) or 'none'}",
                "Inferred Layers: "
                + ", ".join(
                    f"{layer.layer_name}({len(layer.modules)})"
                    for layer in overview.inferred_layers
                ),
            ]
            if tokens & {"call", "calls", "caller", "callee", "trace", "flow", "reach"}:
                chains = await self._code_intelligence_service.trace_call_chains(
                    repository_id,
                    CallChainRequest(
                        question=question,
                        max_depth=min(3, self._settings.code_intel_max_call_depth),
                        max_paths=5,
                    ),
                )
                lines.append(f"Call Chain Analysis: {chains.explanation}")
                for path in chains.paths[:3]:
                    step_str = " -> ".join(
                        f"{s.symbol_name}({s.file_path}:{s.start_line})"
                        for s in path.steps
                    )
                    lines.append(
                        f"  Path ({'confirmed' if path.confirmed else 'uncertain'}): {step_str}"
                    )
            return "\n".join(lines)[:4000]
        except Exception as exc:
            logger.info("Skipping structural evidence enrichment (%s)", type(exc).__name__)
            return ""

    async def validate_request(
        self, state: InvestigationGraphState
    ) -> dict[str, Any]:
        """Node A: Validate question, limits, repository existence, and index readiness."""
        question = state["original_question"].strip()
        if not question:
            raise AppError(
                message="Investigation question must not be blank.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_investigation_question",
            )
        if len(question) > self._settings.agent_max_question_length:
            raise AppError(
                message=(
                    f"Investigation question exceeds maximum allowed length of "
                    f"{self._settings.agent_max_question_length} characters."
                ),
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="question_too_long",
            )

        max_iter = state["maximum_iterations"]
        if max_iter < 1 or max_iter > self._settings.agent_max_iterations_limit:
            raise AppError(
                message=(
                    f"max_iterations ({max_iter}) must be between 1 and "
                    f"{self._settings.agent_max_iterations_limit}."
                ),
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="max_iterations_exceeded",
            )

        top_k = state["top_k_per_query"]
        if top_k < 1 or top_k > self._settings.agent_max_top_k_per_query:
            raise AppError(
                message=(
                    f"top_k_per_query ({top_k}) must be between 1 and "
                    f"{self._settings.agent_max_top_k_per_query}."
                ),
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="top_k_exceeded",
            )

        repo_id = state["repository_id"]
        metadata = await self._repository_store.get_repository_metadata(repo_id)
        if metadata is None:
            raise AppError(
                message=f"Repository '{repo_id}' was not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="repository_not_found",
            )

        if metadata.indexing_status == IndexingStatus.FAILED:
            raise AppError(
                message=(
                    metadata.indexing_error
                    or "Repository indexing failed. Re-index the repository before investigating."
                ),
                status_code=status.HTTP_409_CONFLICT,
                error_code="repository_index_failed",
            )

        if metadata.indexing_status != IndexingStatus.INDEXED:
            raise AppError(
                message="Repository is not yet indexed for investigation.",
                status_code=status.HTTP_409_CONFLICT,
                error_code="repository_not_indexed",
            )

        return {
            "original_question": question,
            "investigation_status": "planning",
        }

    async def plan_investigation(
        self, state: InvestigationGraphState
    ) -> dict[str, Any]:
        """Node B: Generate a structured read-only investigation plan using Groq."""
        question = state["original_question"]
        user_msg = (
            f"Repository ID: {state['repository_id']}\n"
            f"Language Filter: {state.get('language_filter') or 'all'}\n"
            f"Question: {question}"
        )

        completion = await self._llm_provider.generate(
            messages=[
                LLMMessage(role="system", content=PLANNER_SYSTEM_PROMPT),
                LLMMessage(role="user", content=user_msg),
            ],
            json_mode=True,
        )
        usage = _accumulate_usage(state.get("token_usage", {}), completion.usage)
        errors = list(state.get("errors", []))

        plan: InvestigationPlan
        try:
            raw_obj = json.loads(_strip_json_fences(completion.content))
            plan = InvestigationPlan.model_validate(raw_obj)
        except (json.JSONDecodeError, ValidationError) as exc:
            logger.warning("Planner produced malformed output; using fallback plan: %s", type(exc).__name__)
            errors.append("Planner returned malformed structured output; fallback plan applied.")
            plan = InvestigationPlan(
                objective=question,
                subquestions=[question],
                suggested_areas=["repository source code"],
                search_queries=[question],
                strategy="Direct semantic search fallback",
                expected_evidence=["relevant functions and classes"],
            )

        subquestions = [q.strip() for q in plan.subquestions if q.strip()] or [question]
        deduped_queries: list[str] = []
        seen_q: set[str] = set()
        for q in plan.search_queries:
            cleaned_q = q.strip()
            if cleaned_q and cleaned_q.lower() not in seen_q:
                seen_q.add(cleaned_q.lower())
                deduped_queries.append(cleaned_q)
            if len(deduped_queries) >= self._settings.agent_max_queries_per_iteration:
                break

        if not deduped_queries:
            deduped_queries = [question]

        plan.subquestions = subquestions
        plan.search_queries = deduped_queries

        return {
            "investigation_plan": plan.model_dump(),
            "subquestions": subquestions,
            "search_queries": deduped_queries,
            "unanswered_subquestions": list(subquestions),
            "investigation_status": "retrieving",
            "token_usage": usage,
            "errors": errors,
        }

    async def retrieve_evidence(
        self, state: InvestigationGraphState
    ) -> dict[str, Any]:
        """Node C: Execute planned queries via RetrievalService and deduplicate evidence."""
        iteration = state["current_iteration"] + 1
        executed = list(state.get("executed_queries", []))
        executed_lower = {q.lower() for q in executed}

        queries_to_run = [
            q for q in state.get("search_queries", [])
            if q.strip() and q.strip().lower() not in executed_lower
        ][: self._settings.agent_max_queries_per_iteration]

        evidence_list = [dict(item) for item in state.get("retrieved_evidence", [])]
        by_chunk_id: dict[str, dict[str, Any]] = {
            str(item["chunk_id"]): item for item in evidence_list
        }
        max_total = self._settings.agent_max_total_evidence_chunks
        next_cid = len(evidence_list) + 1

        for query in queries_to_run:
            executed.append(query)
            executed_lower.add(query.lower())
            resp = await self._retrieval_service.search_repository(
                state["repository_id"],
                SemanticSearchRequest(
                    query=query,
                    top_k=state["top_k_per_query"],
                    language=state.get("language_filter"),
                ),
            )
            for hit in resp.results:
                existing = by_chunk_id.get(hit.chunk_id)
                if existing is not None:
                    matched = list(existing.get("matched_queries", []))
                    if query not in matched:
                        matched.append(query)
                        existing["matched_queries"] = matched
                    if hit.similarity_score > float(existing.get("similarity_score", 0.0)):
                        existing["similarity_score"] = hit.similarity_score
                    continue

                if len(evidence_list) >= max_total:
                    continue

                entry: dict[str, Any] = {
                    "citation_id": str(next_cid),
                    "chunk_id": hit.chunk_id,
                    "relative_path": hit.relative_path,
                    "start_line": hit.start_line,
                    "end_line": hit.end_line,
                    "symbol_name": hit.symbol_name,
                    "symbol_type": hit.symbol_type,
                    "language": hit.language,
                    "parent_symbol": hit.parent_symbol,
                    "similarity_score": hit.similarity_score,
                    "source_code": hit.source_code,
                    "matched_queries": [query],
                }
                next_cid += 1
                evidence_list.append(entry)
                by_chunk_id[hit.chunk_id] = entry

        structural_context = state.get("structural_context", "")
        if state["current_iteration"] == 0 and not structural_context:
            structural_context = await self._collect_structural_evidence(
                state["repository_id"], state["original_question"]
            )

        return {
            "current_iteration": iteration,
            "executed_queries": executed,
            "retrieved_evidence": evidence_list,
            "structural_context": structural_context,
            "investigation_status": "evaluating",
        }

    async def evaluate_evidence(
        self, state: InvestigationGraphState
    ) -> dict[str, Any]:
        """Node D: Evaluate subquestion coverage and decide if another retrieval cycle is needed."""
        evidence = state.get("retrieved_evidence", [])
        subquestions = state.get("subquestions", [state["original_question"]])

        if not evidence:
            return {
                "evidence_by_subquestion": {},
                "unanswered_subquestions": list(subquestions),
                "needs_more_retrieval": False,
                "search_queries": [],
                "evaluation_rationale": "No code evidence was retrieved for the planned queries.",
                "investigation_status": "reporting",
            }

        context_text, included_by_cid = _build_citation_context_block(
            evidence, max_context_chars=min(self._settings.agent_max_context_chars, 5500)
        )
        valid_cids = set(included_by_cid.keys())

        structural_block = (
            f"\n<static_code_intelligence>\n{state['structural_context']}\n</static_code_intelligence>\n"
            if state.get("structural_context")
            else ""
        )
        user_msg = (
            f"Investigation Question: {state['original_question']}\n"
            f"Subquestions: {json.dumps(subquestions)}\n"
            f"Iteration: {state['current_iteration']} of {state['maximum_iterations']}\n"
            f"Already Executed Queries: {json.dumps(state.get('executed_queries', []))}\n"
            f"{structural_block}\n"
            f"<repository_context>\n{context_text}\n</repository_context>"
        )

        completion = await self._llm_provider.generate(
            messages=[
                LLMMessage(role="system", content=EVALUATOR_SYSTEM_PROMPT),
                LLMMessage(role="user", content=user_msg),
            ],
            json_mode=True,
        )
        usage = _accumulate_usage(state.get("token_usage", {}), completion.usage)
        errors = list(state.get("errors", []))

        try:
            raw_obj = json.loads(_strip_json_fences(completion.content))
            evaluation = EvidenceEvaluation.model_validate(raw_obj)
        except (json.JSONDecodeError, ValidationError) as exc:
            logger.warning("Evaluator returned malformed output; proceeding to report: %s", type(exc).__name__)
            errors.append("Evaluator returned malformed structured output; stopped iterative loop.")
            return {
                "needs_more_retrieval": False,
                "search_queries": [],
                "evaluation_rationale": "Evaluation output was malformed; proceeding with collected evidence.",
                "token_usage": usage,
                "errors": errors,
            }

        evidence_by_subquestion: dict[str, list[str]] = {}
        for cov in evaluation.subquestion_coverage:
            filtered_cids = [
                str(cid).strip()
                for cid in cov.supporting_citation_ids
                if str(cid).strip() in valid_cids
            ]
            if filtered_cids:
                evidence_by_subquestion[cov.subquestion] = filtered_cids

        executed_lower = {q.lower() for q in state.get("executed_queries", [])}
        fresh_followups: list[str] = []
        seen_new: set[str] = set()
        for fq in evaluation.followup_queries:
            cleaned = fq.strip()
            if (
                cleaned
                and cleaned.lower() not in executed_lower
                and cleaned.lower() not in seen_new
            ):
                seen_new.add(cleaned.lower())
                fresh_followups.append(cleaned)
            if len(fresh_followups) >= self._settings.agent_max_queries_per_iteration:
                break

        can_iterate = (
            evaluation.needs_more_retrieval
            and bool(fresh_followups)
            and state["current_iteration"] < state["maximum_iterations"]
            and len(evidence) < self._settings.agent_max_total_evidence_chunks
        )

        return {
            "evidence_by_subquestion": evidence_by_subquestion,
            "unanswered_subquestions": evaluation.unanswered_subquestions,
            "needs_more_retrieval": can_iterate,
            "search_queries": fresh_followups if can_iterate else [],
            "evaluation_rationale": evaluation.rationale,
            "token_usage": usage,
            "errors": errors,
        }

    def route_after_evaluation(
        self, state: InvestigationGraphState
    ) -> Literal["iterate", "report"]:
        """Conditional edge enforcing strict iteration and evidence budget termination."""
        if (
            state.get("needs_more_retrieval")
            and state["current_iteration"] < state["maximum_iterations"]
            and len(state.get("retrieved_evidence", [])) < self._settings.agent_max_total_evidence_chunks
            and bool(state.get("search_queries"))
        ):
            return "iterate"
        return "report"

    async def prepare_iterative_retrieval(
        self, state: InvestigationGraphState
    ) -> dict[str, Any]:
        """Node E: Prepare bounded follow-up queries for the next retrieval iteration."""
        return {"investigation_status": "retrieving"}

    async def generate_report(
        self, state: InvestigationGraphState
    ) -> dict[str, Any]:
        """Node F: Synthesize structured investigation report grounded in retrieved chunks."""
        evidence = state.get("retrieved_evidence", [])
        plan = state.get("investigation_plan") or {}
        objective = str(plan.get("objective") or state["original_question"])

        if not evidence:
            empty_report = InvestigationReportData(
                objective=objective,
                executive_summary=(
                    "Insufficient evidence: no matching code chunks were retrieved from the "
                    "indexed repository to support an answer."
                ),
                findings=[],
                technical_explanation="",
                evidence_backed_reasoning="Zero matching code blocks were retrieved across planned search queries.",
                unanswered_questions=list(state.get("subquestions", [state["original_question"]])),
                limitations=["No matching repository chunks were retrieved for the query."],
                confidence=InvestigationConfidence.INSUFFICIENT,
                cited_ids=[],
            )
            return {
                "raw_report": empty_report.model_dump(),
                "investigation_status": "validating",
            }

        context_text, _ = _build_citation_context_block(
            evidence, max_context_chars=min(self._settings.agent_max_context_chars, 9500)
        )

        structural_block = (
            f"\n<static_code_intelligence>\n{state['structural_context']}\n</static_code_intelligence>\n"
            if state.get("structural_context")
            else ""
        )
        user_msg = (
            f"Objective: {objective}\n"
            f"Original Question: {state['original_question']}\n"
            f"Subquestions: {json.dumps(state.get('subquestions', []))}\n"
            f"Unanswered Subquestions Identified: {json.dumps(state.get('unanswered_subquestions', []))}\n"
            f"Evaluation Notes: {state.get('evaluation_rationale', '')}\n"
            f"{structural_block}\n"
            f"<repository_context>\n{context_text}\n</repository_context>"
        )

        completion = await self._llm_provider.generate(
            messages=[
                LLMMessage(role="system", content=REPORT_SYSTEM_PROMPT),
                LLMMessage(role="user", content=user_msg),
            ],
            json_mode=True,
        )
        usage = _accumulate_usage(state.get("token_usage", {}), completion.usage)
        errors = list(state.get("errors", []))

        try:
            raw_obj = json.loads(_strip_json_fences(completion.content))
            report = InvestigationReportData.model_validate(raw_obj)
        except (json.JSONDecodeError, ValidationError) as exc:
            logger.warning("Report generator returned malformed output; using safe fallback: %s", type(exc).__name__)
            errors.append("Report synthesizer returned malformed structured output; fallback summary applied.")
            report = InvestigationReportData(
                objective=objective,
                executive_summary=(
                    "Retrieved code evidence was found, though the LLM report response could not be "
                    "parsed cleanly as structured JSON. See attached source citations."
                ),
                findings=[],
                technical_explanation=completion.content.strip()[:2000],
                evidence_backed_reasoning="Grounded in the retrieved source blocks listed in citations.",
                unanswered_questions=list(state.get("unanswered_subquestions", [])),
                limitations=["Structured report parsing fell back due to malformed LLM JSON output."],
                confidence=InvestigationConfidence.LOW,
                cited_ids=[str(item["citation_id"]) for item in evidence[:3]],
            )

        return {
            "raw_report": report.model_dump(),
            "investigation_status": "validating",
            "token_usage": usage,
            "errors": errors,
        }

    async def validate_final_report(
        self, state: InvestigationGraphState
    ) -> dict[str, Any]:
        """Node G: Validate every citation against actual retrieved chunks and strip fabrications."""
        evidence = state.get("retrieved_evidence", [])
        evidence_by_cid: dict[str, dict[str, Any]] = {
            str(item["citation_id"]): item for item in evidence
        }
        valid_cids = set(evidence_by_cid.keys())
        errors = list(state.get("errors", []))

        raw_report_dict = state.get("raw_report") or {}
        report = InvestigationReportData.model_validate(raw_report_dict)

        used_cids: list[str] = []

        def _collect(cids: list[str]) -> None:
            for cid in cids:
                if cid in valid_cids and cid not in used_cids:
                    used_cids.append(cid)

        cleaned_summary, summary_cids = _filter_citation_ids_and_strip_text(
            report.executive_summary, valid_cids, errors
        )
        _collect(summary_cids)

        cleaned_tech, tech_cids = _filter_citation_ids_and_strip_text(
            report.technical_explanation, valid_cids, errors
        )
        _collect(tech_cids)

        cleaned_reasoning, reasoning_cids = _filter_citation_ids_and_strip_text(
            report.evidence_backed_reasoning, valid_cids, errors
        )
        _collect(reasoning_cids)

        validated_findings: list[InvestigationFinding] = []
        for finding in report.findings:
            exp, exp_cids = _filter_citation_ids_and_strip_text(
                finding.explanation, valid_cids, errors
            )
            reas, reas_cids = _filter_citation_ids_and_strip_text(
                finding.reasoning, valid_cids, errors
            )
            declared: list[str] = []
            for raw_cid in finding.citation_ids:
                norm_cid = str(raw_cid).strip().strip("[]")
                if norm_cid in valid_cids:
                    if norm_cid not in declared:
                        declared.append(norm_cid)
                elif norm_cid:
                    errors.append(f"Rejected unknown finding citation ID: {norm_cid}")
                    logger.warning("Rejected unknown finding citation ID '%s'", norm_cid)

            combined_finding_cids: list[str] = []
            for cid in [*exp_cids, *reas_cids, *declared]:
                if cid not in combined_finding_cids:
                    combined_finding_cids.append(cid)
            _collect(combined_finding_cids)

            validated_findings.append(
                InvestigationFinding(
                    title=finding.title,
                    explanation=exp,
                    reasoning=reas,
                    citation_ids=combined_finding_cids,
                )
            )

        for raw_cid in report.cited_ids:
            norm_cid = str(raw_cid).strip().strip("[]")
            if norm_cid in valid_cids:
                if norm_cid not in used_cids:
                    used_cids.append(norm_cid)
            elif norm_cid:
                errors.append(f"Rejected unknown report citation ID: {norm_cid}")
                logger.warning("Rejected unknown report citation ID '%s'", norm_cid)

        # Build CitationItem objects exclusively from verified retrieved chunk metadata
        validated_citations: list[dict[str, Any]] = []
        for cid in used_cids:
            ev = evidence_by_cid[cid]
            citation = CitationItem(
                citation_id=cid,
                chunk_id=str(ev["chunk_id"]),
                relative_path=str(ev["relative_path"]),
                start_line=int(ev["start_line"]),
                end_line=int(ev["end_line"]),
                symbol_name=str(ev["symbol_name"]),
                symbol_type=str(ev["symbol_type"]),
                language=str(ev["language"]),
                parent_symbol=ev.get("parent_symbol"),
                source_code=str(ev["source_code"]),
            )
            validated_citations.append(citation.model_dump())

        # Merge unanswered questions & limitations cleanly
        unanswered: list[str] = []
        for q in [*report.unanswered_questions, *state.get("unanswered_subquestions", [])]:
            cleaned_q = str(q).strip()
            if cleaned_q and cleaned_q not in unanswered:
                unanswered.append(cleaned_q)

        limitations = [str(item).strip() for item in report.limitations if str(item).strip()]
        if not evidence and "No relevant code chunks were retrieved." not in limitations:
            limitations.append("No relevant code chunks were retrieved.")

        if not evidence or report.confidence == InvestigationConfidence.INSUFFICIENT:
            final_status = InvestigationStatus.INSUFFICIENT_EVIDENCE
            confidence = InvestigationConfidence.INSUFFICIENT
        else:
            final_status = InvestigationStatus.COMPLETED
            confidence = report.confidence
            if not validated_citations and confidence == InvestigationConfidence.HIGH:
                confidence = InvestigationConfidence.LOW
                limitations.append(
                    "No valid source citations remained after citation validation."
                )

        final_report = {
            "repository_id": state["repository_id"],
            "question": state["original_question"],
            "status": final_status.value,
            "objective": report.objective or state["original_question"],
            "summary": cleaned_summary,
            "technical_explanation": cleaned_tech,
            "evidence_backed_reasoning": cleaned_reasoning,
            "findings": [f.model_dump() for f in validated_findings],
            "citations": validated_citations,
            "unanswered_questions": unanswered,
            "iterations": state["current_iteration"],
            "evidence_count": len(evidence),
            "confidence": confidence.value,
            "limitations": limitations,
            "model": self._llm_provider.model_name,
            "usage": state.get("token_usage", {}),
        }

        return {
            "final_report": final_report,
            "citations": validated_citations,
            "investigation_status": final_status.value,
            "errors": errors,
        }
