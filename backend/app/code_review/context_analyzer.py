"""Context-aware static enrichment reusing M6 CodeIntelligenceService and graph store."""

from collections import deque
import hashlib

from app.code_review.rule_registry import (
    ParsedReviewFile,
    make_finding_id,
)
from app.code_review.secret_redactor import redact_line_secrets
from app.code_intelligence.intelligence_service import CodeIntelligenceService
from app.schemas.code_intelligence import (
    CodeSymbol,
    GraphEdgeType,
    GraphNode,
)
from app.schemas.code_review import (
    FindingCategory,
    FindingConfidence,
    FindingSeverity,
    FindingSourceType,
    FindingStatus,
    ReviewFinding,
    ReviewScope,
)
from app.services.graph_store import GraphStoreProtocol

_ENTRY_HINT_TOKENS = ("route", "endpoint", "handler", "controller", "view", "login", "auth", "api", "post", "delete")


async def load_m6_review_context(
    *,
    repository_id: str,
    code_intelligence_service: CodeIntelligenceService,
    graph_store: GraphStoreProtocol,
) -> tuple[dict[str, list[CodeSymbol]], dict[str, GraphNode], dict[str, list[str]], list[list[str]]]:
    """Ensure M6 artifacts exist and load symbols, graph nodes, reverse call adjacency, and cycles."""
    await code_intelligence_service.ensure_analyzed(repository_id)
    symbols, _total = await graph_store.query_symbols(repository_id, limit=2000, offset=0)
    nodes = await graph_store.get_graph_nodes(repository_id)
    call_edges = await graph_store.get_graph_edges(
        repository_id, edge_types=[GraphEdgeType.CALLS]
    )
    overview = await graph_store.get_architecture_snapshot(repository_id)

    symbols_by_file: dict[str, list[CodeSymbol]] = {}
    for sym in symbols:
        symbols_by_file.setdefault(sym.file_path, []).append(sym)

    nodes_by_id = {n.id: n for n in nodes}
    reverse_calls: dict[str, list[str]] = {}
    for edge in call_edges:
        reverse_calls.setdefault(edge.target, []).append(edge.source)

    circular_deps = overview.circular_dependencies if overview is not None else []
    return symbols_by_file, nodes_by_id, reverse_calls, circular_deps


def _collect_upstream_callers(
    start_symbol_ids: list[str],
    reverse_calls: dict[str, list[str]],
    nodes_by_id: dict[str, GraphNode],
    *,
    max_depth: int = 3,
    max_callers: int = 6,
) -> tuple[list[str], bool]:
    """Bounded reverse BFS finding upstream static callers and whether any look like entry handlers."""
    visited: set[str] = set(start_symbol_ids)
    queue: deque[tuple[str, int]] = deque((sid, 0) for sid in start_symbol_ids)
    callers: list[str] = []
    entry_reached = False

    while queue and len(callers) < max_callers:
        current, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for caller_id in reverse_calls.get(current, []):
            if caller_id in visited:
                continue
            visited.add(caller_id)
            node = nodes_by_id.get(caller_id)
            label = node.label if node is not None else caller_id
            callers.append(label)
            if any(tok in label.lower() for tok in _ENTRY_HINT_TOKENS):
                entry_reached = True
            queue.append((caller_id, depth + 1))
            if len(callers) >= max_callers:
                break
    return callers, entry_reached


def enrich_findings_with_call_context(
    *,
    findings: list[ReviewFinding],
    symbols_by_file: dict[str, list[CodeSymbol]],
    nodes_by_id: dict[str, GraphNode],
    reverse_calls: dict[str, list[str]],
) -> list[ReviewFinding]:
    """Attach M6 static caller and entry-point reachability notes without claiming runtime taint proof."""
    enriched: list[ReviewFinding] = []
    for finding in findings:
        file_syms = symbols_by_file.get(finding.file_path, [])
        enclosing_ids = [
            s.symbol_id
            for s in file_syms
            if s.symbol_type in {"function", "method", "constructor"}
            and s.start_line <= finding.start_line <= s.end_line
        ]
        if not enclosing_ids:
            enriched.append(finding)
            continue

        callers, entry_reached = _collect_upstream_callers(
            enclosing_ids,
            reverse_calls,
            nodes_by_id,
        )
        if not callers:
            enriched.append(finding)
            continue

        caller_preview = ", ".join(callers[:4])
        if entry_reached:
            note = (
                f"Static call graph indicates upstream callers including `{caller_preview}` "
                "(entry/handler-like symbol). Note: static call reachability is not equivalent to proven runtime taint flow."
            )
        else:
            note = (
                f"Static call graph shows upstream caller(s): `{caller_preview}`. "
                "Static reachability does not prove runtime taint propagation."
            )
        merged_syms = list(dict.fromkeys([*finding.related_symbols, *callers[:4]]))
        enriched.append(
            finding.model_copy(
                update={
                    "reachability_notes": note,
                    "related_symbols": merged_syms,
                }
            )
        )
    return enriched


def generate_static_cross_file_findings(
    *,
    repository_id: str,
    review_id: str,
    scope: ReviewScope,
    categories: list[FindingCategory] | None,
    parsed_files: dict[str, ParsedReviewFile],
    symbols_by_file: dict[str, list[CodeSymbol]],
    circular_deps: list[list[str]],
) -> list[ReviewFinding]:
    """Emit cross-file M6 static findings (duplicate logic & circular dependency cycles)."""
    if scope == ReviewScope.SECURITY_ONLY:
        return []
    cat_set = set(categories) if categories else None
    results: list[ReviewFinding] = []

    # 1. Cross-file / multi-function duplicate logic bodies (strict >= 5 non-empty lines)
    if cat_set is None or FindingCategory.CODE_QUALITY in cat_set:
        body_hashes: dict[str, list[tuple[CodeSymbol, str]]] = {}
        for file_path, pf in parsed_files.items():
            for sym in symbols_by_file.get(file_path, []):
                if sym.symbol_type not in {"function", "method"}:
                    continue
                if (sym.end_line - sym.start_line + 1) < 5:
                    continue
                raw_lines = pf.lines[sym.start_line - 1 : sym.end_line]
                # Skip signature line; normalize whitespace inside body
                body_norm = "\n".join(
                    " ".join(ln.split())
                    for ln in raw_lines[1:]
                    if ln.strip() and not ln.strip().startswith(("#", "//"))
                )
                if len(body_norm.splitlines()) < 4:
                    continue
                digest = hashlib.sha256(body_norm.encode("utf-8")).hexdigest()[:16]
                body_hashes.setdefault(digest, []).append((sym, file_path))

        for digest, matches in body_hashes.items():
            if len(matches) < 2:
                continue
            first_sym, first_path = matches[0]
            other_refs = ", ".join(f"{s.qualified_name} ({p}:{s.start_line})" for s, p in matches[1:4])
            pf = parsed_files[first_path]
            evidence_lines = [
                f"{ln_no}: {redact_line_secrets(pf.lines[ln_no - 1])}"
                for ln_no in range(first_sym.start_line, min(first_sym.end_line, first_sym.start_line + 5) + 1)
                if 1 <= ln_no <= len(pf.lines)
            ]
            results.append(
                ReviewFinding(
                    finding_id=make_finding_id(
                        repository_id=repository_id,
                        rule_id="QUAL-STATIC-001",
                        file_path=first_path,
                        start_line=first_sym.start_line,
                        end_line=first_sym.end_line,
                        discriminator=digest,
                    ),
                    review_id=review_id,
                    repository_id=repository_id,
                    title=f"Duplicated function/method body matching {other_refs}",
                    description=(
                        f"Normalized AST body of `{first_sym.qualified_name}` matches {len(matches) - 1} other symbol(s): "
                        f"{other_refs}. Shared behavior can diverge when fixing bugs in only one copy."
                    ),
                    category=FindingCategory.CODE_QUALITY,
                    severity=FindingSeverity.LOW,
                    confidence=FindingConfidence.HIGH,
                    source_type=FindingSourceType.STATIC_ANALYSIS,
                    status=FindingStatus.CONFIRMED_PATTERN,
                    file_path=first_path,
                    start_line=first_sym.start_line,
                    end_line=first_sym.end_line,
                    evidence="\n".join(evidence_lines),
                    recommendation="Extract the shared implementation into a single reusable helper function.",
                    rule_id="QUAL-STATIC-001",
                    language=first_sym.language,
                    related_symbols=[s.qualified_name for s, _p in matches[:4]],
                )
            )

    # 2. Circular dependency cycles detected by M6 Tarjan SCC
    if circular_deps and (cat_set is None or FindingCategory.ARCHITECTURE_RISK in cat_set):
        file_lookup = sorted(parsed_files.keys())
        for cycle in circular_deps[:5]:
            anchor_file = next(
                (fp for fp in file_lookup if any(mod.replace(".", "/") in fp for mod in cycle)),
                file_lookup[0] if file_lookup else None,
            )
            if anchor_file is None:
                continue
            pf = parsed_files[anchor_file]
            results.append(
                ReviewFinding(
                    finding_id=make_finding_id(
                        repository_id=repository_id,
                        rule_id="ARCH-STATIC-001",
                        file_path=anchor_file,
                        start_line=1,
                        end_line=1,
                        discriminator="->".join(cycle),
                    ),
                    review_id=review_id,
                    repository_id=repository_id,
                    title=f"Circular module dependency cycle ({len(cycle)} modules)",
                    description=(
                        f"Static import graph shows a strongly connected dependency cycle: `{' -> '.join(cycle)}`."
                    ),
                    category=FindingCategory.ARCHITECTURE_RISK,
                    severity=FindingSeverity.MEDIUM if len(cycle) >= 3 else FindingSeverity.LOW,
                    confidence=FindingConfidence.HIGH,
                    source_type=FindingSourceType.STATIC_ANALYSIS,
                    status=FindingStatus.CONFIRMED_PATTERN,
                    file_path=anchor_file,
                    start_line=1,
                    end_line=1,
                    evidence=f"1: {redact_line_secrets(pf.lines[0])}" if pf.lines else f"Cycle modules: {' -> '.join(cycle)}",
                    recommendation="Break the import cycle by extracting shared interfaces or inverting module dependencies.",
                    rule_id="ARCH-STATIC-001",
                    language=pf.language,
                    related_symbols=cycle[:6],
                )
            )
    return results
