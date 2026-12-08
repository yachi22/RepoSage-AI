"""Bounded RAG context assembly with deduplication and safe line-level truncation."""

from collections.abc import Sequence
from dataclasses import dataclass

from app.schemas.rag import SearchResultItem


@dataclass(frozen=True, slots=True)
class PromptContextChunk:
    """Retrieved code chunk bound to a stable prompt citation identifier."""

    citation_id: str
    chunk_id: str
    relative_path: str
    start_line: int
    end_line: int
    symbol_name: str
    symbol_type: str
    language: str
    parent_symbol: str | None
    similarity_score: float
    source_code: str


@dataclass(frozen=True, slots=True)
class AssembledContext:
    """Bounded prompt context string and citation lookup index."""

    context_text: str
    citations_by_id: dict[str, PromptContextChunk]
    ordered_chunks: list[PromptContextChunk]
    truncated: bool


def _is_contained_by_existing(
    candidate: SearchResultItem,
    accepted: Sequence[SearchResultItem],
) -> bool:
    """Return True when a lower-ranked chunk falls fully inside an already-included span."""
    for existing in accepted:
        if existing.relative_path != candidate.relative_path:
            continue
        if (
            existing.start_line <= candidate.start_line
            and existing.end_line >= candidate.end_line
        ):
            return True
    return False


def _format_source_block(
    citation_id: str,
    item: SearchResultItem,
    code_body: str,
) -> str:
    symbol_desc = (
        f"{item.symbol_type} {item.parent_symbol}.{item.symbol_name}"
        if item.parent_symbol
        else f"{item.symbol_type} {item.symbol_name}"
    )
    return (
        f'[SOURCE_BLOCK citation_id="{citation_id}" path="{item.relative_path}" '
        f'lines="{item.start_line}-{item.end_line}" language="{item.language}" '
        f'symbol="{symbol_desc}"]\n'
        f"```{item.language}\n"
        f"{code_body}\n"
        f"```\n"
        f"[/SOURCE_BLOCK]"
    )


def _truncate_code_on_line_boundary(source_code: str, max_body_chars: int) -> str | None:
    """Truncate code cleanly at a newline boundary without cutting mid-line."""
    if max_body_chars <= 40:
        return None
    marker = "\n# [TRUNCATED_TO_FIT_CONTEXT_BUDGET]"
    budget = max_body_chars - len(marker)
    if budget <= 0:
        return None
    lines = source_code.splitlines()
    kept: list[str] = []
    used = 0
    for line in lines:
        addition = len(line) + (1 if kept else 0)
        if used + addition > budget:
            break
        kept.append(line)
        used += addition
    if not kept:
        return None
    return "\n".join(kept) + marker


def build_rag_context(
    items: Sequence[SearchResultItem],
    *,
    max_context_chars: int,
    max_chunks: int,
) -> AssembledContext:
    """Deduplicate retrieved chunks and pack bounded, citation-indexed prompt context."""
    deduped: list[SearchResultItem] = []
    seen_ids: set[str] = set()

    for item in items:
        if item.chunk_id in seen_ids:
            continue
        if _is_contained_by_existing(item, deduped):
            continue
        seen_ids.add(item.chunk_id)
        deduped.append(item)
        if len(deduped) >= max_chunks:
            break

    blocks: list[str] = []
    ordered_chunks: list[PromptContextChunk] = []
    citations_by_id: dict[str, PromptContextChunk] = {}
    used_chars = 0
    truncated = len(items) > len(deduped)

    for idx, item in enumerate(deduped, start=1):
        citation_id = str(idx)
        separator_len = 2 if blocks else 0
        block = _format_source_block(citation_id, item, item.source_code)

        if used_chars + separator_len + len(block) <= max_context_chars:
            blocks.append(block)
            used_chars += separator_len + len(block)
            ctx_chunk = PromptContextChunk(
                citation_id=citation_id,
                chunk_id=item.chunk_id,
                relative_path=item.relative_path,
                start_line=item.start_line,
                end_line=item.end_line,
                symbol_name=item.symbol_name,
                symbol_type=item.symbol_type,
                language=item.language,
                parent_symbol=item.parent_symbol,
                similarity_score=item.similarity_score,
                source_code=item.source_code,
            )
            ordered_chunks.append(ctx_chunk)
            citations_by_id[citation_id] = ctx_chunk
            continue

        truncated = True
        if blocks:
            # Stop cleanly at chunk boundary once at least one complete chunk fits
            break

        # First chunk exceeds budget on its own: fit complete lines safely
        overhead = len(_format_source_block(citation_id, item, ""))
        fitted_code = _truncate_code_on_line_boundary(
            item.source_code, max_context_chars - overhead
        )
        if fitted_code is not None:
            fitted_block = _format_source_block(citation_id, item, fitted_code)
            blocks.append(fitted_block)
            ctx_chunk = PromptContextChunk(
                citation_id=citation_id,
                chunk_id=item.chunk_id,
                relative_path=item.relative_path,
                start_line=item.start_line,
                end_line=item.end_line,
                symbol_name=item.symbol_name,
                symbol_type=item.symbol_type,
                language=item.language,
                parent_symbol=item.parent_symbol,
                similarity_score=item.similarity_score,
                source_code=fitted_code,
            )
            ordered_chunks.append(ctx_chunk)
            citations_by_id[citation_id] = ctx_chunk
        break

    return AssembledContext(
        context_text="\n\n".join(blocks),
        citations_by_id=citations_by_id,
        ordered_chunks=ordered_chunks,
        truncated=truncated,
    )
