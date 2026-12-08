"""API v1 endpoints for Milestone 6 static code intelligence and architecture analysis."""

from fastapi import APIRouter, Depends, Query, Request

from app.code_intelligence.intelligence_service import CodeIntelligenceService
from app.core.security import verify_repository_access
from app.schemas.auth import UserProfile
from app.schemas.code_intelligence import (
    AnalyzeRepositoryResponse,
    ArchitectureGraphResponse,
    ArchitectureOverviewResponse,
    CallChainRequest,
    CallChainResponse,
    CallGraphResponse,
    DependencyListResponse,
    GraphEdgeType,
    GraphNodeType,
    GraphViewType,
    ResolutionStatus,
    SymbolDetailResponse,
    SymbolListResponse,
)

router = APIRouter()


def get_code_intelligence_service(request: Request) -> CodeIntelligenceService:
    """Resolve the shared CodeIntelligenceService instance from application state."""
    return request.app.state.code_intelligence_service


@router.post(
    "/{repository_id}/analyze",
    response_model=AnalyzeRepositoryResponse,
    summary="Run static code intelligence analysis",
    description="Analyzes persisted repository files/chunks with Tree-sitter and stores symbols, dependencies, and relationship graph.",
)
async def analyze_repository(
    repository_id: str,
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeIntelligenceService = Depends(get_code_intelligence_service),
) -> AnalyzeRepositoryResponse:
    """Trigger idempotent static code analysis without re-cloning."""
    return await service.analyze_persisted_repository(repository_id)


@router.get(
    "/{repository_id}/architecture",
    response_model=ArchitectureOverviewResponse,
    summary="Get repository architecture overview",
    description="Returns deterministic repository architecture summary, directories, modules, entry points, layers, and circular dependencies.",
)
async def get_repository_architecture(
    repository_id: str,
    include_llm_summary: bool = Query(
        default=False,
        description="Optionally enrich deterministic summary via configured Groq LLM.",
    ),
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeIntelligenceService = Depends(get_code_intelligence_service),
) -> ArchitectureOverviewResponse:
    """Retrieve repository architecture overview."""
    return await service.get_architecture_overview(
        repository_id, include_llm_summary=include_llm_summary
    )


@router.get(
    "/{repository_id}/architecture/graph",
    response_model=ArchitectureGraphResponse,
    summary="Get architecture visualization graph",
    description="Returns bounded, filtered frontend-ready nodes and edges for architecture, dependency, class, or call views.",
)
async def get_repository_architecture_graph(
    repository_id: str,
    graph_type: GraphViewType = Query(default=GraphViewType.ARCHITECTURE),
    node_types: list[GraphNodeType] | None = Query(default=None),
    edge_types: list[GraphEdgeType] | None = Query(default=None),
    search: str | None = Query(default=None, max_length=200),
    limit_nodes: int | None = Query(default=None, ge=1, le=1000),
    limit_edges: int | None = Query(default=None, ge=1, le=2500),
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeIntelligenceService = Depends(get_code_intelligence_service),
) -> ArchitectureGraphResponse:
    """Retrieve bounded graph projection for frontend visualization."""
    return await service.get_architecture_graph(
        repository_id,
        graph_type=graph_type,
        node_types=node_types,
        edge_types=edge_types,
        search=search,
        limit_nodes=limit_nodes,
        limit_edges=limit_edges,
    )


@router.get(
    "/{repository_id}/symbols",
    response_model=SymbolListResponse,
    summary="Explore extracted symbols",
    description="Lists statically extracted modules, classes, functions, methods, and signatures with filtering and pagination.",
)
async def list_repository_symbols(
    repository_id: str,
    symbol_type: str | None = Query(default=None, max_length=64),
    language: str | None = Query(default=None, max_length=64),
    file_path: str | None = Query(default=None, max_length=256),
    q: str | None = Query(default=None, max_length=200, description="Symbol name search query."),
    limit: int | None = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeIntelligenceService = Depends(get_code_intelligence_service),
) -> SymbolListResponse:
    """Explore extracted repository symbols."""
    return await service.list_symbols(
        repository_id,
        symbol_type=symbol_type,
        language=language,
        file_path=file_path,
        search=q,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{repository_id}/symbols/{symbol_id}",
    response_model=SymbolDetailResponse,
    summary="Get symbol details and relationships",
    description="Returns detailed symbol metadata along with incoming and outgoing graph relationships.",
)
async def get_repository_symbol_detail(
    repository_id: str,
    symbol_id: str,
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeIntelligenceService = Depends(get_code_intelligence_service),
) -> SymbolDetailResponse:
    """Retrieve symbol detail and connected graph neighborhood."""
    return await service.get_symbol_detail(repository_id, symbol_id)


@router.get(
    "/{repository_id}/dependencies",
    response_model=DependencyListResponse,
    summary="Explore imports and module dependencies",
    description="Lists extracted imports, internal/external classification, circular dependencies, and isolated modules.",
)
async def list_repository_dependencies(
    repository_id: str,
    file_path: str | None = Query(default=None, max_length=256),
    module: str | None = Query(default=None, max_length=256),
    language: str | None = Query(default=None, max_length=64),
    relationship_type: str | None = Query(
        default=None,
        description="Optional filter: 'internal' or 'external'.",
    ),
    resolution_status: ResolutionStatus | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeIntelligenceService = Depends(get_code_intelligence_service),
) -> DependencyListResponse:
    """List repository dependencies and circular dependency diagnostics."""
    return await service.list_dependencies(
        repository_id,
        file_path=file_path,
        module=module,
        language=language,
        relationship_type=relationship_type,
        resolution_status=resolution_status,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{repository_id}/call-graph",
    response_model=CallGraphResponse,
    summary="Explore function call graph",
    description="Returns bounded incoming/outgoing static call relationships around a symbol or repository.",
)
async def get_repository_call_graph(
    repository_id: str,
    symbol: str | None = Query(default=None, max_length=256),
    depth: int | None = Query(default=None, ge=1, le=10),
    direction: str = Query(default="both"),
    limit: int | None = Query(default=None, ge=1, le=2500),
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeIntelligenceService = Depends(get_code_intelligence_service),
) -> CallGraphResponse:
    """Retrieve static call graph."""
    return await service.get_call_graph(
        repository_id,
        symbol=symbol,
        depth=depth,
        direction=direction,
        limit=limit,
    )


@router.post(
    "/{repository_id}/call-chain",
    response_model=CallChainResponse,
    summary="Explore static call chains",
    description="Traces bounded static execution paths from a starting symbol or natural-language flow query.",
)
async def explore_repository_call_chains(
    repository_id: str,
    payload: CallChainRequest,
    _access: UserProfile | None = Depends(verify_repository_access),
    service: CodeIntelligenceService = Depends(get_code_intelligence_service),
) -> CallChainResponse:
    """Trace bounded static call chains with explicit confidence metadata."""
    return await service.trace_call_chains(repository_id, payload)
