"""Builder for repository-isolated nodes and relationships (CONTAINS, IMPORTS, DEFINES, INHERITS, CALLS, DEPENDS_ON)."""

import hashlib
from pathlib import PurePosixPath

from app.code_intelligence.call_extractor import ResolvedCallEdge
from app.schemas.code_intelligence import (
    CodeDependency,
    CodeSymbol,
    GraphEdge,
    GraphEdgeType,
    GraphNode,
    GraphNodeType,
    ResolutionStatus,
)
from app.schemas.ingestion import FileMetadata


def _stable_node_id(kind: str, repository_id: str, key: str) -> str:
    raw = f"{repository_id}:{kind}:{key}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _stable_edge_id(
    repository_id: str,
    source: str,
    target: str,
    edge_type: GraphEdgeType,
    line: int | None = None,
) -> str:
    raw = f"{repository_id}:{source}:{target}:{edge_type.value}:{line or 0}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def build_repository_graph(
    *,
    repository_id: str,
    repository_label: str,
    files: list[FileMetadata],
    symbols: list[CodeSymbol],
    dependencies: list[CodeDependency],
    call_edges: list[ResolvedCallEdge],
) -> tuple[list[GraphNode], list[GraphEdge]]:
    """Construct deduplicated GraphNodes and GraphEdges strictly from extracted evidence."""
    nodes_by_id: dict[str, GraphNode] = {}
    edges_by_id: dict[str, GraphEdge] = {}

    def add_node(node: GraphNode) -> None:
        nodes_by_id.setdefault(node.id, node)

    def add_edge(edge: GraphEdge) -> None:
        edges_by_id.setdefault(edge.id, edge)

    repo_node_id = f"repo:{repository_id}"
    add_node(
        GraphNode(
            id=repo_node_id,
            repository_id=repository_id,
            label=repository_label,
            type=GraphNodeType.REPOSITORY,
        )
    )

    dir_node_ids: dict[str, str] = {}
    file_node_ids: dict[str, str] = {}
    module_by_file: dict[str, CodeSymbol] = {}

    for sym in symbols:
        if sym.symbol_type == "module":
            module_by_file[sym.file_path] = sym

    def ensure_directory(dir_path: str) -> str:
        if dir_path in dir_node_ids:
            return dir_node_ids[dir_path]
        node_id = _stable_node_id("dir", repository_id, dir_path)
        dir_node_ids[dir_path] = node_id
        add_node(
            GraphNode(
                id=node_id,
                repository_id=repository_id,
                label=dir_path,
                type=GraphNodeType.DIRECTORY,
                file_path=dir_path,
            )
        )
        parent = PurePosixPath(dir_path).parent.as_posix()
        parent_id = repo_node_id if parent in {".", ""} else ensure_directory(parent)
        add_edge(
            GraphEdge(
                id=_stable_edge_id(repository_id, parent_id, node_id, GraphEdgeType.CONTAINS),
                repository_id=repository_id,
                source=parent_id,
                target=node_id,
                type=GraphEdgeType.CONTAINS,
                confidence=ResolutionStatus.RESOLVED,
            )
        )
        return node_id

    for file_meta in files:
        file_id = _stable_node_id("file", repository_id, file_meta.relative_path)
        file_node_ids[file_meta.relative_path] = file_id
        add_node(
            GraphNode(
                id=file_id,
                repository_id=repository_id,
                label=file_meta.relative_path,
                type=GraphNodeType.FILE,
                file_path=file_meta.relative_path,
                language=file_meta.language,
                start_line=1,
                end_line=max(1, file_meta.line_count or 1),
            )
        )
        parent_dir = PurePosixPath(file_meta.relative_path).parent.as_posix()
        parent_id = repo_node_id if parent_dir in {".", ""} else ensure_directory(parent_dir)
        add_edge(
            GraphEdge(
                id=_stable_edge_id(repository_id, parent_id, file_id, GraphEdgeType.CONTAINS),
                repository_id=repository_id,
                source=parent_id,
                target=file_id,
                type=GraphEdgeType.CONTAINS,
                confidence=ResolutionStatus.RESOLVED,
                file_path=file_meta.relative_path,
            )
        )

    # Symbol nodes + DEFINES / CONTAINS edges
    symbol_type_to_node_type = {
        "module": GraphNodeType.MODULE,
        "class": GraphNodeType.CLASS,
        "interface": GraphNodeType.CLASS,
        "struct": GraphNodeType.CLASS,
        "enum": GraphNodeType.CLASS,
        "record": GraphNodeType.CLASS,
        "function": GraphNodeType.FUNCTION,
        "namespace": GraphNodeType.MODULE,
        "type_alias": GraphNodeType.CLASS,
        "method": GraphNodeType.METHOD,
        "constructor": GraphNodeType.METHOD,
    }

    classes_by_name: dict[str, list[CodeSymbol]] = {}
    for sym in symbols:
        node_type = symbol_type_to_node_type.get(sym.symbol_type, GraphNodeType.FUNCTION)
        add_node(
            GraphNode(
                id=sym.symbol_id,
                repository_id=repository_id,
                label=sym.name,
                type=node_type,
                file_path=sym.file_path,
                language=sym.language,
                start_line=sym.start_line,
                end_line=sym.end_line,
                metadata={
                    "symbol_type": sym.symbol_type,
                    "qualified_name": sym.qualified_name,
                },
            )
        )
        if node_type == GraphNodeType.CLASS:
            classes_by_name.setdefault(sym.name, []).append(sym)

        if sym.symbol_type == "module":
            file_id = file_node_ids.get(sym.file_path)
            if file_id:
                add_edge(
                    GraphEdge(
                        id=_stable_edge_id(
                            repository_id, file_id, sym.symbol_id, GraphEdgeType.DEFINES
                        ),
                        repository_id=repository_id,
                        source=file_id,
                        target=sym.symbol_id,
                        type=GraphEdgeType.DEFINES,
                        confidence=ResolutionStatus.RESOLVED,
                        file_path=sym.file_path,
                        start_line=sym.start_line,
                        end_line=sym.end_line,
                    )
                )
        elif sym.parent_symbol_id:
            edge_kind = (
                GraphEdgeType.CONTAINS
                if sym.symbol_type in {"method", "constructor"}
                else GraphEdgeType.DEFINES
            )
            add_edge(
                GraphEdge(
                    id=_stable_edge_id(
                        repository_id, sym.parent_symbol_id, sym.symbol_id, edge_kind
                    ),
                    repository_id=repository_id,
                    source=sym.parent_symbol_id,
                    target=sym.symbol_id,
                    type=edge_kind,
                    confidence=ResolutionStatus.RESOLVED,
                    file_path=sym.file_path,
                    start_line=sym.start_line,
                    end_line=sym.end_line,
                )
            )

    # INHERITS edges (conservative resolution)
    for sym in symbols:
        if not sym.bases:
            continue
        for base_expr in sym.bases:
            base_name = base_expr.split(".")[-1].split("[")[0].strip()
            candidates = [
                c for c in classes_by_name.get(base_name, []) if c.symbol_id != sym.symbol_id
            ]
            if len(candidates) == 1:
                conf = (
                    ResolutionStatus.RESOLVED
                    if candidates[0].file_path == sym.file_path
                    else ResolutionStatus.PARTIALLY_RESOLVED
                )
                add_edge(
                    GraphEdge(
                        id=_stable_edge_id(
                            repository_id,
                            sym.symbol_id,
                            candidates[0].symbol_id,
                            GraphEdgeType.INHERITS,
                            sym.start_line,
                        ),
                        repository_id=repository_id,
                        source=sym.symbol_id,
                        target=candidates[0].symbol_id,
                        type=GraphEdgeType.INHERITS,
                        confidence=conf,
                        file_path=sym.file_path,
                        start_line=sym.start_line,
                        end_line=sym.end_line,
                    )
                )

    # IMPORTS (Module -> Module) & DEPENDS_ON (File -> File) edges for internal dependencies
    for dep in dependencies:
        if not dep.is_internal or not dep.target_file:
            continue
        src_mod = module_by_file.get(dep.source_file)
        tgt_mod = module_by_file.get(dep.target_file)
        if src_mod and tgt_mod:
            add_edge(
                GraphEdge(
                    id=_stable_edge_id(
                        repository_id,
                        src_mod.symbol_id,
                        tgt_mod.symbol_id,
                        GraphEdgeType.IMPORTS,
                        dep.line_number,
                    ),
                    repository_id=repository_id,
                    source=src_mod.symbol_id,
                    target=tgt_mod.symbol_id,
                    type=GraphEdgeType.IMPORTS,
                    confidence=dep.resolution_status,
                    file_path=dep.source_file,
                    start_line=dep.line_number,
                    end_line=dep.line_number,
                )
            )

        src_file_id = file_node_ids.get(dep.source_file)
        tgt_file_id = file_node_ids.get(dep.target_file)
        if src_file_id and tgt_file_id:
            add_edge(
                GraphEdge(
                    id=_stable_edge_id(
                        repository_id,
                        src_file_id,
                        tgt_file_id,
                        GraphEdgeType.DEPENDS_ON,
                        dep.line_number,
                    ),
                    repository_id=repository_id,
                    source=src_file_id,
                    target=tgt_file_id,
                    type=GraphEdgeType.DEPENDS_ON,
                    confidence=dep.resolution_status,
                    file_path=dep.source_file,
                    start_line=dep.line_number,
                    end_line=dep.line_number,
                )
            )

    # CALLS edges
    for call in call_edges:
        add_edge(
            GraphEdge(
                id=_stable_edge_id(
                    repository_id,
                    call.caller_symbol_id,
                    call.callee_symbol_id,
                    GraphEdgeType.CALLS,
                    call.line_number,
                ),
                repository_id=repository_id,
                source=call.caller_symbol_id,
                target=call.callee_symbol_id,
                type=GraphEdgeType.CALLS,
                confidence=call.confidence,
                file_path=call.file_path,
                start_line=call.line_number,
                end_line=call.line_number,
                metadata={"raw_expression": call.raw_expression},
            )
        )

    return list(nodes_by_id.values()), list(edges_by_id.values())
