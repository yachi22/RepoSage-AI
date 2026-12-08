"""Cycle-safe graph traversal, circular dependency detection, and call-chain tracing."""

from collections import deque
import hashlib
import re

from fastapi import status

from app.code_intelligence.symbol_extractor import file_path_to_module_name
from app.core.config import Settings
from app.core.exceptions import AppError
from app.schemas.code_intelligence import (
    CallChainPath,
    CallChainRequest,
    CallChainResponse,
    CallChainStep,
    CallGraphResponse,
    CodeDependency,
    CodeSymbol,
    GraphEdge,
    GraphEdgeType,
    ResolutionStatus,
)
from app.schemas.ingestion import FileClassification, FileMetadata
from app.services.graph_store import GraphStoreProtocol

_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_STOPWORDS = frozenset(
    {
        "how",
        "does",
        "the",
        "and",
        "from",
        "with",
        "into",
        "reach",
        "reaches",
        "flow",
        "trace",
        "what",
        "which",
        "where",
        "when",
        "that",
        "this",
        "call",
        "calls",
        "function",
        "method",
    }
)


def find_circular_dependencies(dependencies: list[CodeDependency]) -> list[list[str]]:
    """Detect directed cycles among internal modules using iterative Tarjan SCC."""
    adj: dict[str, set[str]] = {}
    for dep in dependencies:
        if not dep.is_internal or not dep.target_file:
            continue
        target_mod = file_path_to_module_name(dep.target_file)
        adj.setdefault(dep.source_module, set()).add(target_mod)
        adj.setdefault(target_mod, set())

    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    scc_stack: list[str] = []
    cycles: list[list[str]] = []

    for start in sorted(adj):
        if start in indices:
            continue
        call_stack: list[tuple[str, list[str], int]] = [(start, sorted(adj[start]), 0)]
        indices[start] = lowlink[start] = index_counter
        index_counter += 1
        scc_stack.append(start)
        on_stack.add(start)

        while call_stack:
            node, neighbors, idx = call_stack[-1]
            if idx < len(neighbors):
                nxt = neighbors[idx]
                call_stack[-1] = (node, neighbors, idx + 1)
                if nxt not in indices:
                    indices[nxt] = lowlink[nxt] = index_counter
                    index_counter += 1
                    scc_stack.append(nxt)
                    on_stack.add(nxt)
                    call_stack.append((nxt, sorted(adj.get(nxt, set())), 0))
                elif nxt in on_stack:
                    lowlink[node] = min(lowlink[node], indices[nxt])
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[node])

                if lowlink[node] == indices[node]:
                    component: list[str] = []
                    while True:
                        member = scc_stack.pop()
                        on_stack.discard(member)
                        component.append(member)
                        if member == node:
                            break
                    component.reverse()
                    if len(component) > 1 or (
                        len(component) == 1 and component[0] in adj.get(component[0], set())
                    ):
                        cycles.append(component)

    cycles.sort(key=lambda c: (len(c), c[0]))
    return cycles[:25]


def find_isolated_modules(
    files: list[FileMetadata],
    dependencies: list[CodeDependency],
) -> list[str]:
    """Identify supported modules that have zero internal incoming and outgoing dependencies."""
    all_modules = {
        file_path_to_module_name(f.relative_path)
        for f in files
        if f.classification == FileClassification.SUPPORTED
    }
    connected: set[str] = set()
    for dep in dependencies:
        if not dep.is_internal or not dep.target_file:
            continue
        connected.add(dep.source_module)
        connected.add(file_path_to_module_name(dep.target_file))
    return sorted(all_modules - connected)


class GraphTraversalService:
    """Bounded, cycle-safe traversal over persisted repository relationship graphs."""

    def __init__(self, settings: Settings, graph_store: GraphStoreProtocol) -> None:
        self._settings = settings
        self._graph_store = graph_store

    async def get_call_graph(
        self,
        repository_id: str,
        *,
        symbol_query: str | None = None,
        depth: int | None = None,
        direction: str = "both",
        limit: int | None = None,
    ) -> CallGraphResponse:
        """Return bounded incoming/outgoing call graph around a symbol or repository."""
        resolved_depth = (
            self._settings.code_intel_default_call_depth if depth is None else depth
        )
        if resolved_depth < 1 or resolved_depth > self._settings.code_intel_max_call_depth:
            raise AppError(
                message=(
                    f"depth ({resolved_depth}) must be between 1 and "
                    f"{self._settings.code_intel_max_call_depth}."
                ),
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_traversal_depth",
            )

        norm_dir = direction.strip().lower()
        if norm_dir not in {"outgoing", "incoming", "both"}:
            raise AppError(
                message="direction must be one of 'outgoing', 'incoming', or 'both'.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_direction",
            )

        max_edges = min(
            limit or self._settings.code_intel_max_graph_edges,
            self._settings.code_intel_max_graph_edges,
        )

        all_nodes = await self._graph_store.get_graph_nodes(repository_id)
        node_by_id = {n.id: n for n in all_nodes}
        call_edges = await self._graph_store.get_graph_edges(
            repository_id, edge_types=[GraphEdgeType.CALLS]
        )

        if not symbol_query:
            truncated = len(call_edges) > max_edges
            kept_edges = call_edges[:max_edges]
            referenced_ids = {e.source for e in kept_edges} | {e.target for e in kept_edges}
            kept_nodes = [node_by_id[nid] for nid in sorted(referenced_ids) if nid in node_by_id]
            return CallGraphResponse(
                repository_id=repository_id,
                direction=norm_dir,
                depth=resolved_depth,
                truncated=truncated,
                nodes=kept_nodes,
                edges=kept_edges,
                limitations=[
                    "Static call extraction cannot resolve dynamic dispatch, reflection, or runtime monkey-patching."
                ],
            )

        candidates = await self._graph_store.find_symbols_by_name(
            repository_id, symbol_query, limit=5
        )
        if not candidates:
            raise AppError(
                message=f"Symbol '{symbol_query}' was not found in repository '{repository_id}'.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="symbol_not_found",
            )

        root = candidates[0]
        outgoing_adj: dict[str, list[GraphEdge]] = {}
        incoming_adj: dict[str, list[GraphEdge]] = {}
        for edge in call_edges:
            outgoing_adj.setdefault(edge.source, []).append(edge)
            incoming_adj.setdefault(edge.target, []).append(edge)

        visited_nodes: set[str] = {root.symbol_id}
        collected_edges: dict[str, GraphEdge] = {}
        queue: deque[tuple[str, int]] = deque([(root.symbol_id, 0)])
        truncated = False

        while queue:
            current_id, cur_depth = queue.popleft()
            if cur_depth >= resolved_depth:
                continue

            next_edges: list[GraphEdge] = []
            if norm_dir in {"outgoing", "both"}:
                next_edges.extend(outgoing_adj.get(current_id, []))
            if norm_dir in {"incoming", "both"}:
                next_edges.extend(incoming_adj.get(current_id, []))

            for edge in next_edges:
                if len(collected_edges) >= max_edges:
                    truncated = True
                    break
                collected_edges[edge.id] = edge
                neighbor_id = edge.target if edge.source == current_id else edge.source
                if neighbor_id not in visited_nodes:
                    visited_nodes.add(neighbor_id)
                    queue.append((neighbor_id, cur_depth + 1))

            if truncated:
                break

        kept_nodes = [node_by_id[nid] for nid in sorted(visited_nodes) if nid in node_by_id]
        return CallGraphResponse(
            repository_id=repository_id,
            root_symbol_id=root.symbol_id,
            root_symbol_name=root.qualified_name,
            direction=norm_dir,
            depth=resolved_depth,
            truncated=truncated,
            nodes=kept_nodes,
            edges=list(collected_edges.values()),
            limitations=[
                "Edges marked partially_resolved or ambiguous reflect heuristic static matching without full type inference."
            ],
        )

    async def explore_call_chains(
        self,
        repository_id: str,
        request: CallChainRequest,
    ) -> CallChainResponse:
        """Trace bounded, deduplicated static call chains from source symbol or natural-language query."""
        if request.max_depth > self._settings.code_intel_max_call_depth:
            raise AppError(
                message=(
                    f"max_depth ({request.max_depth}) exceeds maximum limit of "
                    f"{self._settings.code_intel_max_call_depth}."
                ),
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_traversal_depth",
            )
        if request.max_paths > self._settings.code_intel_max_call_chains:
            raise AppError(
                message=(
                    f"max_paths ({request.max_paths}) exceeds maximum limit of "
                    f"{self._settings.code_intel_max_call_chains}."
                ),
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="max_paths_exceeded",
            )

        if not request.source_symbol and not request.question:
            raise AppError(
                message="Provide either 'source_symbol' or 'question' to trace call chains.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="missing_call_chain_input",
            )

        all_symbols, _ = await self._graph_store.query_symbols(
            repository_id, limit=5000, offset=0
        )
        sym_by_id = {s.symbol_id: s for s in all_symbols}
        call_edges = await self._graph_store.get_graph_edges(
            repository_id, edge_types=[GraphEdgeType.CALLS]
        )

        outgoing_adj: dict[str, list[GraphEdge]] = {}
        for edge in call_edges:
            outgoing_adj.setdefault(edge.source, []).append(edge)

        start_symbols: list[CodeSymbol] = []
        target_ids: set[str] = set()

        if request.source_symbol:
            start_symbols = await self._graph_store.find_symbols_by_name(
                repository_id, request.source_symbol, limit=3
            )
        elif request.question:
            keywords = [
                w.lower()
                for w in _WORD_RE.findall(request.question)
                if w.lower() not in _STOPWORDS
            ]
            scored: list[tuple[int, CodeSymbol]] = []
            for sym in all_symbols:
                if sym.symbol_type not in {"function", "method", "constructor"}:
                    continue
                hay = f"{sym.name} {sym.qualified_name} {sym.file_path}".lower()
                score = sum(2 if kw in sym.name.lower() else (1 if kw in hay else 0) for kw in keywords)
                if score > 0 and sym.symbol_id in outgoing_adj:
                    scored.append((score, sym))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            start_symbols = [sym for _, sym in scored[:3]]

        if request.target_symbol:
            targets = await self._graph_store.find_symbols_by_name(
                repository_id, request.target_symbol, limit=5
            )
            target_ids = {t.symbol_id for t in targets}

        query_label = request.source_symbol or request.question or ""
        limitations = [
            "Call chains are derived solely from static AST analysis; dynamic dispatch, callbacks, and runtime reflection may break or hide links."
        ]

        if not start_symbols:
            return CallChainResponse(
                repository_id=repository_id,
                query_summary=query_label,
                max_depth=request.max_depth,
                total_paths=0,
                paths=[],
                insufficient_static_info=True,
                explanation=(
                    "No matching starting callable symbol with outgoing static calls was found "
                    "for the requested symbol or question."
                ),
                limitations=limitations,
            )

        raw_paths: list[list[tuple[str, GraphEdge | None]]] = []
        seen_signatures: set[str] = set()

        def dfs(
            current_id: str,
            path: list[tuple[str, GraphEdge | None]],
            visited_on_path: set[str],
            depth: int,
        ) -> None:
            if len(raw_paths) >= request.max_paths:
                return

            if target_ids and current_id in target_ids and len(path) > 1:
                sig = "->".join(node_id for node_id, _ in path)
                if sig not in seen_signatures:
                    seen_signatures.add(sig)
                    raw_paths.append(list(path))
                return

            next_edges = outgoing_adj.get(current_id, [])
            if depth >= request.max_depth or not next_edges:
                if not target_ids and len(path) > 1:
                    sig = "->".join(node_id for node_id, _ in path)
                    if sig not in seen_signatures:
                        seen_signatures.add(sig)
                        raw_paths.append(list(path))
                return

            progressed = False
            for edge in next_edges:
                if edge.target in visited_on_path:
                    continue
                progressed = True
                visited_on_path.add(edge.target)
                path.append((edge.target, edge))
                dfs(edge.target, path, visited_on_path, depth + 1)
                path.pop()
                visited_on_path.remove(edge.target)
                if len(raw_paths) >= request.max_paths:
                    return

            if not progressed and not target_ids and len(path) > 1:
                sig = "->".join(node_id for node_id, _ in path)
                if sig not in seen_signatures:
                    seen_signatures.add(sig)
                    raw_paths.append(list(path))

        for start in start_symbols:
            if len(raw_paths) >= request.max_paths:
                break
            dfs(start.symbol_id, [(start.symbol_id, None)], {start.symbol_id}, 0)

        formatted_paths: list[CallChainPath] = []
        for chain in raw_paths:
            steps: list[CallChainStep] = []
            has_uncertain = False
            for idx, (sym_id, edge) in enumerate(chain):
                sym = sym_by_id.get(sym_id)
                if edge is not None and edge.confidence != ResolutionStatus.RESOLVED:
                    has_uncertain = True
                steps.append(
                    CallChainStep(
                        step_index=idx,
                        symbol_id=sym_id,
                        symbol_name=sym.qualified_name if sym else sym_id,
                        symbol_type=sym.symbol_type if sym else "unknown",
                        file_path=sym.file_path if sym else None,
                        start_line=sym.start_line if sym else None,
                        end_line=sym.end_line if sym else None,
                        edge_confidence=edge.confidence if edge else None,
                        call_site_line=edge.start_line if edge else None,
                    )
                )
            path_sig = "->".join(s.symbol_id for s in steps)
            formatted_paths.append(
                CallChainPath(
                    path_id=hashlib.sha256(path_sig.encode("utf-8")).hexdigest()[:16],
                    confirmed=not has_uncertain,
                    has_uncertain_links=has_uncertain,
                    steps=steps,
                )
            )

        insufficient = len(formatted_paths) == 0
        if insufficient:
            explanation = (
                "Static analysis found starting symbol(s) but could not trace a complete path "
                "within the configured depth without inventing missing links."
            )
        else:
            confirmed_count = sum(1 for p in formatted_paths if p.confirmed)
            explanation = (
                f"Traced {len(formatted_paths)} static call chain(s) "
                f"({confirmed_count} confirmed, {len(formatted_paths) - confirmed_count} containing uncertain links)."
            )

        return CallChainResponse(
            repository_id=repository_id,
            query_summary=query_label,
            max_depth=request.max_depth,
            total_paths=len(formatted_paths),
            paths=formatted_paths,
            insufficient_static_info=insufficient,
            explanation=explanation,
            limitations=limitations,
        )
