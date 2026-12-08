"""Pydantic schemas for Milestone 6 static code intelligence, graphs, and architecture."""

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


class AnalysisStatus(str, Enum):
    """Lifecycle status for static code intelligence analysis."""

    PENDING = "pending"
    ANALYZING = "analyzing"
    COMPLETED = "completed"
    FAILED = "failed"


class ResolutionStatus(str, Enum):
    """Confidence/resolution classification for static dependencies and call sites."""

    RESOLVED = "resolved"
    PARTIALLY_RESOLVED = "partially_resolved"
    AMBIGUOUS = "ambiguous"
    UNRESOLVED = "unresolved"


class GraphNodeType(str, Enum):
    """Node categories in the repository relationship graph."""

    REPOSITORY = "repository"
    DIRECTORY = "directory"
    FILE = "file"
    MODULE = "module"
    CLASS = "class"
    FUNCTION = "function"
    METHOD = "method"


class GraphEdgeType(str, Enum):
    """Directed edge relationships in the repository relationship graph."""

    CONTAINS = "CONTAINS"
    IMPORTS = "IMPORTS"
    DEFINES = "DEFINES"
    INHERITS = "INHERITS"
    CALLS = "CALLS"
    DEPENDS_ON = "DEPENDS_ON"


class GraphViewType(str, Enum):
    """Supported frontend architecture visualization projections."""

    ARCHITECTURE = "architecture"
    DEPENDENCIES = "dependencies"
    CLASSES = "classes"
    CALLS = "calls"


class CodeSymbol(BaseModel):
    """Statically extracted symbol metadata from Tree-sitter AST."""

    symbol_id: str
    repository_id: str
    file_path: str
    name: str
    qualified_name: str
    symbol_type: str
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    language: str
    parent_symbol_id: str | None = None
    signature: str | None = None
    docstring: str | None = None
    parameters: list[str] = Field(default_factory=list)
    return_annotation: str | None = None
    bases: list[str] = Field(default_factory=list)
    decorators: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SymbolListResponse(BaseModel):
    """Paginated list of extracted symbols."""

    repository_id: str
    total: int = Field(..., ge=0)
    limit: int = Field(..., ge=1)
    offset: int = Field(..., ge=0)
    items: list[CodeSymbol] = Field(default_factory=list)


class SymbolDetailResponse(BaseModel):
    """Detailed symbol view including incoming/outgoing graph relationships."""

    symbol: CodeSymbol
    incoming_edges: list["GraphEdge"] = Field(default_factory=list)
    outgoing_edges: list["GraphEdge"] = Field(default_factory=list)
    related_nodes: list["GraphNode"] = Field(default_factory=list)


class CodeDependency(BaseModel):
    """Extracted import or module dependency edge with resolution status."""

    dependency_id: str
    repository_id: str
    source_file: str
    source_module: str
    target_module: str
    target_file: str | None = None
    imported_symbols: list[str] = Field(default_factory=list)
    language: str
    is_relative: bool = False
    is_internal: bool = False
    resolution_status: ResolutionStatus
    line_number: int = Field(..., ge=1)
    raw_statement: str


class DependencyListResponse(BaseModel):
    """Filtered dependency and import list for a repository."""

    repository_id: str
    total: int = Field(..., ge=0)
    limit: int = Field(..., ge=1)
    offset: int = Field(..., ge=0)
    circular_dependencies: list[list[str]] = Field(default_factory=list)
    isolated_modules: list[str] = Field(default_factory=list)
    items: list[CodeDependency] = Field(default_factory=list)


class GraphNode(BaseModel):
    """Node inside the repository relationship graph."""

    id: str
    repository_id: str
    label: str
    type: GraphNodeType
    file_path: str | None = None
    language: str | None = None
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    metadata: dict[str, Any] = Field(default_factory=dict)


class GraphEdge(BaseModel):
    """Directed relationship edge inside the repository relationship graph."""

    id: str
    repository_id: str
    source: str
    target: str
    type: GraphEdgeType
    confidence: ResolutionStatus = ResolutionStatus.RESOLVED
    file_path: str | None = None
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CallGraphResponse(BaseModel):
    """Subgraph of incoming/outgoing function and method calls around a symbol or repository."""

    repository_id: str
    root_symbol_id: str | None = None
    root_symbol_name: str | None = None
    direction: str
    depth: int = Field(..., ge=1)
    truncated: bool = False
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class CallChainRequest(BaseModel):
    """Request to trace possible static execution paths from a source symbol or query."""

    source_symbol: str | None = Field(
        default=None,
        min_length=1,
        max_length=256,
        description="Starting symbol name, qualified name, or symbol_id.",
    )
    target_symbol: str | None = Field(
        default=None,
        min_length=1,
        max_length=256,
        description="Optional target symbol name or ID to reach.",
    )
    question: str | None = Field(
        default=None,
        min_length=1,
        max_length=1000,
        description="Optional natural-language flow query (e.g. 'How does login reach the database?').",
    )
    max_depth: int = Field(default=4, ge=1, le=10)
    max_paths: int = Field(default=10, ge=1, le=100)

    @field_validator("source_symbol", "target_symbol", "question")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class CallChainStep(BaseModel):
    """Single step in a statically traced call chain."""

    step_index: int = Field(..., ge=0)
    symbol_id: str
    symbol_name: str
    symbol_type: str
    file_path: str | None = None
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    edge_confidence: ResolutionStatus | None = None
    call_site_line: int | None = Field(default=None, ge=1)


class CallChainPath(BaseModel):
    """Single deduplicated static call chain with overall certainty indicator."""

    path_id: str
    confirmed: bool
    has_uncertain_links: bool
    steps: list[CallChainStep] = Field(default_factory=list)


class CallChainResponse(BaseModel):
    """Call-chain traversal result with explicit uncertainty and limitations."""

    repository_id: str
    query_summary: str
    max_depth: int
    total_paths: int = Field(..., ge=0)
    paths: list[CallChainPath] = Field(default_factory=list)
    insufficient_static_info: bool = False
    explanation: str
    limitations: list[str] = Field(default_factory=list)


class DirectoryOverview(BaseModel):
    """Directory-level summary of files and symbols."""

    path: str
    file_count: int = Field(..., ge=0)
    symbol_count: int = Field(..., ge=0)
    languages: dict[str, int] = Field(default_factory=dict)


class ComponentHighlight(BaseModel):
    """Important or high-connectivity module/symbol identified by static analysis."""

    id: str
    name: str
    component_type: str
    file_path: str | None = None
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    incoming_count: int = Field(default=0, ge=0)
    outgoing_count: int = Field(default=0, ge=0)
    reason: str


class ArchitecturalLayer(BaseModel):
    """Inferred architectural layer grouping modules by static naming/directory heuristics."""

    layer_name: str
    modules: list[str] = Field(default_factory=list)
    basis: str = "heuristic_path_and_dependency_inference"


class ArchitectureOverviewResponse(BaseModel):
    """Repository-level static architecture analysis separating facts, inferences, and LLM summary."""

    repository_id: str
    repository_name: str
    owner: str
    analysis_status: AnalysisStatus
    analyzed_at: datetime | None = None
    summary: str
    llm_summary_used: bool = False
    total_symbols: int = Field(..., ge=0)
    total_dependencies: int = Field(..., ge=0)
    total_graph_nodes: int = Field(..., ge=0)
    total_graph_edges: int = Field(..., ge=0)
    directories: list[DirectoryOverview] = Field(default_factory=list)
    important_files: list[str] = Field(default_factory=list)
    detected_modules: list[str] = Field(default_factory=list)
    entry_points: list[ComponentHighlight] = Field(default_factory=list)
    high_connectivity_components: list[ComponentHighlight] = Field(default_factory=list)
    inferred_layers: list[ArchitecturalLayer] = Field(default_factory=list)
    circular_dependencies: list[list[str]] = Field(default_factory=list)
    isolated_modules: list[str] = Field(default_factory=list)
    potential_bottlenecks: list[ComponentHighlight] = Field(default_factory=list)
    extracted_facts: list[str] = Field(default_factory=list)
    static_inferences: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class ArchitectureGraphResponse(BaseModel):
    """Frontend-friendly graph projection with filtering and size limits applied."""

    repository_id: str
    graph_type: GraphViewType
    total_nodes_available: int = Field(..., ge=0)
    total_edges_available: int = Field(..., ge=0)
    truncated: bool = False
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)


class AnalyzeRepositoryResponse(BaseModel):
    """Response payload after triggering static code intelligence analysis."""

    repository_id: str
    analysis_status: AnalysisStatus
    total_symbols: int = Field(..., ge=0)
    total_dependencies: int = Field(..., ge=0)
    total_graph_nodes: int = Field(..., ge=0)
    total_graph_edges: int = Field(..., ge=0)
    message: str


SymbolDetailResponse.model_rebuild()
