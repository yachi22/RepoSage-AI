"""Coordinating service for static code intelligence analysis, persistence, and querying."""

import asyncio
import time

from fastapi import status

from app.code_intelligence.architecture_analyzer import (
    analyze_architecture_deterministically,
    maybe_enrich_summary_with_llm,
    project_architecture_graph,
)
from app.code_intelligence.call_extractor import (
    ExtractedCallSite,
    extract_file_call_sites,
    resolve_call_sites,
)
from app.code_intelligence.dependency_extractor import extract_file_dependencies
from app.code_intelligence.graph_builder import build_repository_graph
from app.code_intelligence.symbol_extractor import extract_file_symbols
from app.code_intelligence.traversal_service import (
    GraphTraversalService,
    find_circular_dependencies,
    find_isolated_modules,
)
from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.ingestion.code_parser import parse_source_bytes
from app.ingestion.file_scanner import ScannedSourceFile
from app.ingestion.language_detector import detect_language
from app.rag.llm_provider import LLMProviderProtocol
from app.schemas.code_intelligence import (
    AnalysisStatus,
    AnalyzeRepositoryResponse,
    ArchitectureGraphResponse,
    ArchitectureOverviewResponse,
    CallChainRequest,
    CallChainResponse,
    CallGraphResponse,
    CodeDependency,
    CodeSymbol,
    DependencyListResponse,
    GraphEdgeType,
    GraphNodeType,
    GraphViewType,
    ResolutionStatus,
    SymbolDetailResponse,
    SymbolListResponse,
)
from app.schemas.ingestion import CodeChunk, FileMetadata, RepositoryMetadata
from app.services.graph_store import GraphStoreProtocol
from app.services.repository_store import RepositoryStoreProtocol

logger = get_logger(__name__)


def _analyze_sources_sync(
    *,
    metadata: RepositoryMetadata,
    files: list[FileMetadata],
    source_files: list[ScannedSourceFile],
    max_calls_per_file: int,
) -> tuple[list[CodeSymbol], list[CodeDependency], list, list, ArchitectureOverviewResponse]:
    """Run Tree-sitter static analysis once per file (executed in a worker thread)."""
    repo_files = {f.relative_path for f in files}
    all_symbols: list[CodeSymbol] = []
    all_dependencies: list[CodeDependency] = []
    all_call_sites: list[ExtractedCallSite] = []

    for src in source_files:
        try:
            parsed = parse_source_bytes(
                src.content_bytes,
                relative_path=src.relative_path,
                language=src.language,
                grammar_key=src.grammar_key,
            )
            file_syms = extract_file_symbols(
                parsed,
                src.content_bytes,
                repository_id=metadata.repository_id,
                file_path=src.relative_path,
            )
            file_deps = extract_file_dependencies(
                parsed,
                src.content_bytes,
                repository_id=metadata.repository_id,
                file_path=src.relative_path,
                repo_files=repo_files,
            )
            file_calls = extract_file_call_sites(
                parsed,
                src.content_bytes,
                file_path=src.relative_path,
                file_symbols=file_syms,
                max_calls_per_file=max_calls_per_file,
            )
            all_symbols.extend(file_syms)
            all_dependencies.extend(file_deps)
            all_call_sites.extend(file_calls)
        except Exception as exc:
            logger.warning(
                "Static analysis skipped for '%s' (%s): %s",
                src.relative_path,
                src.language,
                type(exc).__name__,
            )

    call_edges, unresolved_calls = resolve_call_sites(
        all_call_sites,
        symbols=all_symbols,
        dependencies=all_dependencies,
    )
    nodes, edges = build_repository_graph(
        repository_id=metadata.repository_id,
        repository_label=f"{metadata.owner}/{metadata.repository_name}",
        files=files,
        symbols=all_symbols,
        dependencies=all_dependencies,
        call_edges=call_edges,
    )
    overview = analyze_architecture_deterministically(
        metadata=metadata,
        files=files,
        symbols=all_symbols,
        dependencies=all_dependencies,
        nodes=nodes,
        edges=edges,
    )
    if unresolved_calls > 0:
        overview.limitations.append(
            f"{unresolved_calls} call expression(s) could not be statically resolved (e.g. builtins, external calls, or dynamic dispatch)."
        )

    return all_symbols, all_dependencies, nodes, edges, overview


def _reconstruct_sources_from_persisted_chunks(
    files: list[FileMetadata],
    chunks: list[CodeChunk],
) -> list[ScannedSourceFile]:
    """Reconstruct synthetic source buffers from persisted CodeChunks when raw clone is absent."""
    chunks_by_file: dict[str, list[CodeChunk]] = {}
    for chunk in chunks:
        chunks_by_file.setdefault(chunk.relative_path, []).append(chunk)

    reconstructed: list[ScannedSourceFile] = []
    for file_meta in files:
        file_chunks = sorted(
            chunks_by_file.get(file_meta.relative_path, []),
            key=lambda c: c.start_line,
        )
        if not file_chunks:
            continue
        spec = detect_language(file_meta.relative_path)
        if spec is None:
            continue

        # Reconstruct line-aligned source buffer so extracted start/end lines match persisted chunks
        max_line = max(c.end_line for c in file_chunks)
        lines = [""] * max_line
        for chunk in file_chunks:
            chunk_lines = chunk.source_code.splitlines()
            for offset, text in enumerate(chunk_lines):
                idx = (chunk.start_line - 1) + offset
                if 0 <= idx < max_line and not lines[idx]:
                    lines[idx] = text
        content_bytes = "\n".join(lines).encode("utf-8")
        reconstructed.append(
            ScannedSourceFile(
                relative_path=file_meta.relative_path,
                size_bytes=len(content_bytes),
                language=spec.language,
                grammar_key=spec.grammar_key,
                content_bytes=content_bytes,
                line_count=max_line,
            )
        )
    return reconstructed


class CodeIntelligenceService:
    """High-level coordinator for static analysis, graph persistence, and architecture queries."""

    def __init__(
        self,
        settings: Settings,
        repository_store: RepositoryStoreProtocol,
        graph_store: GraphStoreProtocol,
        llm_provider: LLMProviderProtocol | None = None,
    ) -> None:
        self._settings = settings
        self._repository_store = repository_store
        self._graph_store = graph_store
        self._llm_provider = llm_provider
        self._traversal = GraphTraversalService(settings, graph_store)

    async def _require_repository(self, repository_id: str) -> RepositoryMetadata:
        meta = await self._repository_store.get_repository_metadata(repository_id)
        if meta is None:
            raise AppError(
                message=f"Repository '{repository_id}' was not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="repository_not_found",
            )
        return meta

    async def analyze_scanned_sources(
        self,
        *,
        metadata: RepositoryMetadata,
        files: list[FileMetadata],
        source_files: list[ScannedSourceFile],
    ) -> AnalyzeRepositoryResponse:
        """Analyze scanned source files during ingestion and persist graph artifacts."""
        started = time.monotonic()
        await self._graph_store.update_analysis_status(
            metadata.repository_id,
            analysis_status=AnalysisStatus.ANALYZING,
            clear_error=True,
        )
        try:
            symbols, deps, nodes, edges, overview = await asyncio.to_thread(
                _analyze_sources_sync,
                metadata=metadata,
                files=files,
                source_files=source_files,
                max_calls_per_file=self._settings.code_intel_max_calls_per_file,
            )
            await self._graph_store.save_analysis_artifacts(
                metadata.repository_id,
                symbols=symbols,
                dependencies=deps,
                nodes=nodes,
                edges=edges,
                architecture_snapshot=overview,
            )
            logger.info(
                "Static analysis completed for '%s' in %.3fs (symbols=%d, deps=%d, nodes=%d, edges=%d)",
                metadata.repository_id,
                time.monotonic() - started,
                len(symbols),
                len(deps),
                len(nodes),
                len(edges),
            )
            return AnalyzeRepositoryResponse(
                repository_id=metadata.repository_id,
                analysis_status=AnalysisStatus.COMPLETED,
                total_symbols=len(symbols),
                total_dependencies=len(deps),
                total_graph_nodes=len(nodes),
                total_graph_edges=len(edges),
                message="Static code intelligence analysis completed.",
            )
        except Exception as exc:
            await self._graph_store.update_analysis_status(
                metadata.repository_id,
                analysis_status=AnalysisStatus.FAILED,
                analysis_error="Static code analysis failed.",
            )
            logger.exception("Static analysis failed for '%s'", metadata.repository_id)
            raise AppError(
                message="Static code analysis failed.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="code_analysis_failed",
            ) from exc

    async def analyze_persisted_repository(
        self, repository_id: str
    ) -> AnalyzeRepositoryResponse:
        """Analyze or re-analyze an already-persisted repository without re-cloning."""
        inventory = await self._repository_store.get_inventory(repository_id)
        if inventory is None:
            raise AppError(
                message=f"Repository '{repository_id}' was not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="repository_not_found",
            )
        reconstructed = await asyncio.to_thread(
            _reconstruct_sources_from_persisted_chunks,
            inventory.files,
            inventory.chunks,
        )
        response = await self.analyze_scanned_sources(
            metadata=inventory.metadata,
            files=inventory.files,
            source_files=reconstructed,
        )
        return response

    async def ensure_analyzed(self, repository_id: str) -> RepositoryMetadata:
        """Ensure persisted M6 artifacts exist for a repository, analyzing on demand if needed."""
        meta = await self._require_repository(repository_id)
        snapshot = await self._graph_store.get_architecture_snapshot(repository_id)
        if meta.analysis_status != AnalysisStatus.COMPLETED or snapshot is None:
            await self.analyze_persisted_repository(repository_id)
            meta = await self._require_repository(repository_id)
        return meta

    async def get_architecture_overview(
        self,
        repository_id: str,
        *,
        include_llm_summary: bool = False,
    ) -> ArchitectureOverviewResponse:
        """Return repository architecture overview, analyzing persisted data lazily if needed."""
        await self.ensure_analyzed(repository_id)
        snapshot = await self._graph_store.get_architecture_snapshot(repository_id)
        if snapshot is None:
            raise AppError(
                message=f"Architecture overview is not available for repository '{repository_id}'.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="architecture_not_found",
            )
        if include_llm_summary:
            return await maybe_enrich_summary_with_llm(snapshot, self._llm_provider)
        return snapshot

    async def list_symbols(
        self,
        repository_id: str,
        *,
        symbol_type: str | None = None,
        language: str | None = None,
        file_path: str | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> SymbolListResponse:
        """List extracted symbols with filtering and bounded pagination."""
        await self.ensure_analyzed(repository_id)
        resolved_limit = limit if limit is not None else self._settings.code_intel_default_page_size
        if resolved_limit < 1 or resolved_limit > self._settings.code_intel_max_page_size:
            raise AppError(
                message=(
                    f"limit ({resolved_limit}) must be between 1 and "
                    f"{self._settings.code_intel_max_page_size}."
                ),
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_pagination_limit",
            )
        if offset < 0:
            raise AppError(
                message="offset must be >= 0.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_pagination_offset",
            )

        items, total = await self._graph_store.query_symbols(
            repository_id,
            symbol_type=symbol_type,
            language=language,
            file_path=file_path,
            search=search,
            limit=resolved_limit,
            offset=offset,
        )
        return SymbolListResponse(
            repository_id=repository_id,
            total=total,
            limit=resolved_limit,
            offset=offset,
            items=items,
        )

    async def get_symbol_detail(
        self, repository_id: str, symbol_id: str
    ) -> SymbolDetailResponse:
        """Return detailed symbol metadata and connected incoming/outgoing graph edges."""
        await self.ensure_analyzed(repository_id)
        symbol = await self._graph_store.get_symbol(repository_id, symbol_id)
        if symbol is None:
            raise AppError(
                message=f"Symbol '{symbol_id}' was not found in repository '{repository_id}'.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="symbol_not_found",
            )
        incoming, outgoing, related = await self._graph_store.get_symbol_edges(
            repository_id, symbol_id
        )
        return SymbolDetailResponse(
            symbol=symbol,
            incoming_edges=incoming,
            outgoing_edges=outgoing,
            related_nodes=related,
        )

    async def list_dependencies(
        self,
        repository_id: str,
        *,
        file_path: str | None = None,
        module: str | None = None,
        language: str | None = None,
        relationship_type: str | None = None,
        resolution_status: ResolutionStatus | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> DependencyListResponse:
        """List extracted dependencies, circular dependencies, and isolated modules."""
        await self.ensure_analyzed(repository_id)
        resolved_limit = limit if limit is not None else self._settings.code_intel_default_page_size
        if resolved_limit < 1 or resolved_limit > self._settings.code_intel_max_page_size:
            raise AppError(
                message=(
                    f"limit ({resolved_limit}) must be between 1 and "
                    f"{self._settings.code_intel_max_page_size}."
                ),
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_pagination_limit",
            )
        if offset < 0:
            raise AppError(
                message="offset must be >= 0.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_pagination_offset",
            )

        items, total = await self._graph_store.query_dependencies(
            repository_id,
            file_path=file_path,
            module=module,
            language=language,
            relationship_type=relationship_type,
            resolution_status=resolution_status,
            limit=resolved_limit,
            offset=offset,
        )
        all_deps = await self._graph_store.get_all_dependencies(repository_id)
        inventory = await self._repository_store.get_inventory(repository_id)
        files = inventory.files if inventory else []
        return DependencyListResponse(
            repository_id=repository_id,
            total=total,
            limit=resolved_limit,
            offset=offset,
            circular_dependencies=find_circular_dependencies(all_deps),
            isolated_modules=find_isolated_modules(files, all_deps),
            items=items,
        )

    async def get_call_graph(
        self,
        repository_id: str,
        *,
        symbol: str | None = None,
        depth: int | None = None,
        direction: str = "both",
        limit: int | None = None,
    ) -> CallGraphResponse:
        """Query incoming/outgoing call graph around a symbol or repository."""
        await self.ensure_analyzed(repository_id)
        return await self._traversal.get_call_graph(
            repository_id,
            symbol_query=symbol,
            depth=depth,
            direction=direction,
            limit=limit,
        )

    async def trace_call_chains(
        self, repository_id: str, request: CallChainRequest
    ) -> CallChainResponse:
        """Trace bounded static call chains from a starting symbol or flow question."""
        await self.ensure_analyzed(repository_id)
        return await self._traversal.explore_call_chains(repository_id, request)

    async def get_architecture_graph(
        self,
        repository_id: str,
        *,
        graph_type: GraphViewType = GraphViewType.ARCHITECTURE,
        node_types: list[GraphNodeType] | None = None,
        edge_types: list[GraphEdgeType] | None = None,
        search: str | None = None,
        limit_nodes: int | None = None,
        limit_edges: int | None = None,
    ) -> ArchitectureGraphResponse:
        """Return bounded, filtered frontend-ready graph nodes and edges."""
        await self.ensure_analyzed(repository_id)
        max_n = min(
            limit_nodes or self._settings.code_intel_max_graph_nodes,
            self._settings.code_intel_max_graph_nodes,
        )
        max_e = min(
            limit_edges or self._settings.code_intel_max_graph_edges,
            self._settings.code_intel_max_graph_edges,
        )
        all_nodes = await self._graph_store.get_graph_nodes(repository_id)
        all_edges = await self._graph_store.get_graph_edges(repository_id)
        return project_architecture_graph(
            repository_id=repository_id,
            graph_type=graph_type,
            all_nodes=all_nodes,
            all_edges=all_edges,
            node_types=node_types,
            edge_types=edge_types,
            search=search,
            limit_nodes=max_n,
            limit_edges=max_e,
        )
