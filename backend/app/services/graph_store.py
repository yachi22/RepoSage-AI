"""Persistent repository-scoped graph and symbol storage service."""

import asyncio
from datetime import datetime, timezone
import json
from typing import Protocol

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.models.code_intelligence import (
    ArchitectureSnapshotRecord,
    CodeDependencyRecord,
    CodeSymbolRecord,
    GraphEdgeRecord,
    GraphNodeRecord,
)
from app.models.repository import RepositoryRecord
from app.schemas.code_intelligence import (
    AnalysisStatus,
    ArchitectureOverviewResponse,
    CodeDependency,
    CodeSymbol,
    GraphEdge,
    GraphEdgeType,
    GraphNode,
    GraphNodeType,
    ResolutionStatus,
)


class GraphStoreProtocol(Protocol):
    """Replaceable persistence interface for symbols, dependencies, and graph edges."""

    async def save_analysis_artifacts(
        self,
        repository_id: str,
        *,
        symbols: list[CodeSymbol],
        dependencies: list[CodeDependency],
        nodes: list[GraphNode],
        edges: list[GraphEdge],
        architecture_snapshot: ArchitectureOverviewResponse,
    ) -> None: ...

    async def update_analysis_status(
        self,
        repository_id: str,
        *,
        analysis_status: AnalysisStatus,
        analysis_error: str | None = None,
        clear_error: bool = False,
        analyzed_at: datetime | None = None,
    ) -> None: ...

    async def query_symbols(
        self,
        repository_id: str,
        *,
        symbol_type: str | None = None,
        language: str | None = None,
        file_path: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[CodeSymbol], int]: ...

    async def get_symbol(
        self, repository_id: str, symbol_id: str
    ) -> CodeSymbol | None: ...

    async def find_symbols_by_name(
        self, repository_id: str, name_or_id: str, *, limit: int = 10
    ) -> list[CodeSymbol]: ...

    async def query_dependencies(
        self,
        repository_id: str,
        *,
        file_path: str | None = None,
        module: str | None = None,
        language: str | None = None,
        relationship_type: str | None = None,
        resolution_status: ResolutionStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[CodeDependency], int]: ...

    async def get_all_dependencies(self, repository_id: str) -> list[CodeDependency]: ...

    async def get_graph_nodes(
        self,
        repository_id: str,
        *,
        node_types: list[GraphNodeType] | None = None,
        search: str | None = None,
    ) -> list[GraphNode]: ...

    async def get_graph_edges(
        self,
        repository_id: str,
        *,
        edge_types: list[GraphEdgeType] | None = None,
        node_id: str | None = None,
    ) -> list[GraphEdge]: ...

    async def get_symbol_edges(
        self, repository_id: str, symbol_id: str
    ) -> tuple[list[GraphEdge], list[GraphEdge], list[GraphNode]]: ...

    async def get_architecture_snapshot(
        self, repository_id: str
    ) -> ArchitectureOverviewResponse | None: ...


def _symbol_record_to_schema(row: CodeSymbolRecord) -> CodeSymbol:
    return CodeSymbol(
        symbol_id=row.symbol_id,
        repository_id=row.repository_id,
        file_path=row.file_path,
        name=row.name,
        qualified_name=row.qualified_name,
        symbol_type=row.symbol_type,
        start_line=row.start_line,
        end_line=row.end_line,
        language=row.language,
        parent_symbol_id=row.parent_symbol_id,
        signature=row.signature,
        docstring=row.docstring,
        parameters=json.loads(row.parameters_json or "[]"),
        return_annotation=row.return_annotation,
        bases=json.loads(row.bases_json or "[]"),
        decorators=json.loads(row.decorators_json or "[]"),
        metadata=json.loads(row.metadata_json or "{}"),
    )


def _dependency_record_to_schema(row: CodeDependencyRecord) -> CodeDependency:
    return CodeDependency(
        dependency_id=row.dependency_id,
        repository_id=row.repository_id,
        source_file=row.source_file,
        source_module=row.source_module,
        target_module=row.target_module,
        target_file=row.target_file,
        imported_symbols=json.loads(row.imported_symbols_json or "[]"),
        language=row.language,
        is_relative=row.is_relative,
        is_internal=row.is_internal,
        resolution_status=ResolutionStatus(row.resolution_status),
        line_number=row.line_number,
        raw_statement=row.raw_statement,
    )


def _node_record_to_schema(row: GraphNodeRecord) -> GraphNode:
    return GraphNode(
        id=row.node_id,
        repository_id=row.repository_id,
        label=row.label,
        type=GraphNodeType(row.node_type),
        file_path=row.file_path,
        language=row.language,
        start_line=row.start_line,
        end_line=row.end_line,
        metadata=json.loads(row.metadata_json or "{}"),
    )


def _edge_record_to_schema(row: GraphEdgeRecord) -> GraphEdge:
    return GraphEdge(
        id=row.edge_id,
        repository_id=row.repository_id,
        source=row.source_id,
        target=row.target_id,
        type=GraphEdgeType(row.edge_type),
        confidence=ResolutionStatus(row.confidence),
        file_path=row.file_path,
        start_line=row.start_line,
        end_line=row.end_line,
        metadata=json.loads(row.metadata_json or "{}"),
    )


class SQLAlchemyGraphStore:
    """SQLAlchemy-backed repository-isolated symbol, dependency, and graph persistence."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def _save_analysis_artifacts_sync(
        self,
        repository_id: str,
        *,
        symbols: list[CodeSymbol],
        dependencies: list[CodeDependency],
        nodes: list[GraphNode],
        edges: list[GraphEdge],
        architecture_snapshot: ArchitectureOverviewResponse,
    ) -> None:
        with self._session_factory() as session:
            # Clear prior M6 artifacts idempotently inside one transaction
            session.execute(
                delete(CodeSymbolRecord).where(CodeSymbolRecord.repository_id == repository_id)
            )
            session.execute(
                delete(CodeDependencyRecord).where(
                    CodeDependencyRecord.repository_id == repository_id
                )
            )
            session.execute(
                delete(GraphEdgeRecord).where(GraphEdgeRecord.repository_id == repository_id)
            )
            session.execute(
                delete(GraphNodeRecord).where(GraphNodeRecord.repository_id == repository_id)
            )
            session.execute(
                delete(ArchitectureSnapshotRecord).where(
                    ArchitectureSnapshotRecord.repository_id == repository_id
                )
            )

            # Deduplicate defensively by stable IDs before insert
            dedup_symbols = {s.symbol_id: s for s in symbols}
            dedup_deps = {d.dependency_id: d for d in dependencies}
            dedup_nodes = {n.id: n for n in nodes}
            dedup_edges = {e.id: e for e in edges}

            if dedup_symbols:
                session.add_all(
                    [
                        CodeSymbolRecord(
                            repository_id=repository_id,
                            symbol_id=s.symbol_id,
                            file_path=s.file_path,
                            name=s.name,
                            qualified_name=s.qualified_name,
                            symbol_type=s.symbol_type,
                            start_line=s.start_line,
                            end_line=s.end_line,
                            language=s.language,
                            parent_symbol_id=s.parent_symbol_id,
                            signature=s.signature,
                            docstring=s.docstring,
                            parameters_json=json.dumps(s.parameters),
                            return_annotation=s.return_annotation,
                            bases_json=json.dumps(s.bases),
                            decorators_json=json.dumps(s.decorators),
                            metadata_json=json.dumps(s.metadata),
                        )
                        for s in dedup_symbols.values()
                    ]
                )

            if dedup_deps:
                session.add_all(
                    [
                        CodeDependencyRecord(
                            repository_id=repository_id,
                            dependency_id=d.dependency_id,
                            source_file=d.source_file,
                            source_module=d.source_module,
                            target_module=d.target_module,
                            target_file=d.target_file,
                            imported_symbols_json=json.dumps(d.imported_symbols),
                            language=d.language,
                            is_relative=d.is_relative,
                            is_internal=d.is_internal,
                            resolution_status=d.resolution_status.value,
                            line_number=d.line_number,
                            raw_statement=d.raw_statement,
                        )
                        for d in dedup_deps.values()
                    ]
                )

            if dedup_nodes:
                session.add_all(
                    [
                        GraphNodeRecord(
                            repository_id=repository_id,
                            node_id=n.id,
                            label=n.label,
                            node_type=n.type.value,
                            file_path=n.file_path,
                            language=n.language,
                            start_line=n.start_line,
                            end_line=n.end_line,
                            metadata_json=json.dumps(n.metadata),
                        )
                        for n in dedup_nodes.values()
                    ]
                )

            if dedup_edges:
                session.add_all(
                    [
                        GraphEdgeRecord(
                            repository_id=repository_id,
                            edge_id=e.id,
                            source_id=e.source,
                            target_id=e.target,
                            edge_type=e.type.value,
                            confidence=e.confidence.value,
                            file_path=e.file_path,
                            start_line=e.start_line,
                            end_line=e.end_line,
                            metadata_json=json.dumps(e.metadata),
                        )
                        for e in dedup_edges.values()
                    ]
                )

            session.add(
                ArchitectureSnapshotRecord(
                    repository_id=repository_id,
                    snapshot_json=architecture_snapshot.model_dump_json(),
                )
            )

            repo_record = session.get(RepositoryRecord, repository_id)
            if repo_record is not None:
                repo_record.analysis_status = AnalysisStatus.COMPLETED.value
                repo_record.analysis_error = None
                repo_record.analyzed_at = datetime.now(timezone.utc)
                repo_record.updated_at = datetime.now(timezone.utc)

            session.commit()

    async def save_analysis_artifacts(
        self,
        repository_id: str,
        *,
        symbols: list[CodeSymbol],
        dependencies: list[CodeDependency],
        nodes: list[GraphNode],
        edges: list[GraphEdge],
        architecture_snapshot: ArchitectureOverviewResponse,
    ) -> None:
        """Atomically persist symbols, dependencies, graph nodes/edges, and architecture snapshot."""
        await asyncio.to_thread(
            self._save_analysis_artifacts_sync,
            repository_id,
            symbols=symbols,
            dependencies=dependencies,
            nodes=nodes,
            edges=edges,
            architecture_snapshot=architecture_snapshot,
        )

    def _update_analysis_status_sync(
        self,
        repository_id: str,
        *,
        analysis_status: AnalysisStatus,
        analysis_error: str | None,
        clear_error: bool,
        analyzed_at: datetime | None,
    ) -> None:
        with self._session_factory() as session:
            record = session.get(RepositoryRecord, repository_id)
            if record is None:
                return
            record.analysis_status = analysis_status.value
            if clear_error:
                record.analysis_error = None
            elif analysis_error is not None:
                record.analysis_error = analysis_error
            if analyzed_at is not None:
                record.analyzed_at = analyzed_at
            record.updated_at = datetime.now(timezone.utc)
            session.commit()

    async def update_analysis_status(
        self,
        repository_id: str,
        *,
        analysis_status: AnalysisStatus,
        analysis_error: str | None = None,
        clear_error: bool = False,
        analyzed_at: datetime | None = None,
    ) -> None:
        """Update repository static analysis status."""
        await asyncio.to_thread(
            self._update_analysis_status_sync,
            repository_id,
            analysis_status=analysis_status,
            analysis_error=analysis_error,
            clear_error=clear_error,
            analyzed_at=analyzed_at,
        )

    def _query_symbols_sync(
        self,
        repository_id: str,
        *,
        symbol_type: str | None,
        language: str | None,
        file_path: str | None,
        search: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[CodeSymbol], int]:
        with self._session_factory() as session:
            filters = [CodeSymbolRecord.repository_id == repository_id]
            if symbol_type:
                filters.append(CodeSymbolRecord.symbol_type == symbol_type.strip().lower())
            if language:
                filters.append(CodeSymbolRecord.language == language.strip().lower())
            if file_path:
                filters.append(CodeSymbolRecord.file_path.ilike(f"%{file_path.strip()}%"))
            if search:
                pattern = f"%{search.strip()}%"
                filters.append(
                    or_(
                        CodeSymbolRecord.name.ilike(pattern),
                        CodeSymbolRecord.qualified_name.ilike(pattern),
                    )
                )

            total = int(
                session.execute(select(func.count(CodeSymbolRecord.id)).where(*filters)).scalar_one()
            )
            rows = session.execute(
                select(CodeSymbolRecord)
                .where(*filters)
                .order_by(CodeSymbolRecord.file_path, CodeSymbolRecord.start_line, CodeSymbolRecord.id)
                .offset(offset)
                .limit(limit)
            ).scalars()
            return [_symbol_record_to_schema(r) for r in rows], total

    async def query_symbols(
        self,
        repository_id: str,
        *,
        symbol_type: str | None = None,
        language: str | None = None,
        file_path: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[CodeSymbol], int]:
        """Query persisted symbols with filtering and pagination."""
        return await asyncio.to_thread(
            self._query_symbols_sync,
            repository_id,
            symbol_type=symbol_type,
            language=language,
            file_path=file_path,
            search=search,
            limit=limit,
            offset=offset,
        )

    def _get_symbol_sync(self, repository_id: str, symbol_id: str) -> CodeSymbol | None:
        with self._session_factory() as session:
            row = session.execute(
                select(CodeSymbolRecord).where(
                    CodeSymbolRecord.repository_id == repository_id,
                    CodeSymbolRecord.symbol_id == symbol_id,
                )
            ).scalar_one_or_none()
            return _symbol_record_to_schema(row) if row is not None else None

    async def get_symbol(self, repository_id: str, symbol_id: str) -> CodeSymbol | None:
        """Fetch a single symbol scoped to repository_id."""
        return await asyncio.to_thread(self._get_symbol_sync, repository_id, symbol_id)

    def _find_symbols_by_name_sync(
        self, repository_id: str, name_or_id: str, *, limit: int
    ) -> list[CodeSymbol]:
        with self._session_factory() as session:
            cleaned = name_or_id.strip()
            stmt = (
                select(CodeSymbolRecord)
                .where(
                    CodeSymbolRecord.repository_id == repository_id,
                    or_(
                        CodeSymbolRecord.symbol_id == cleaned,
                        CodeSymbolRecord.qualified_name == cleaned,
                        CodeSymbolRecord.name == cleaned,
                        CodeSymbolRecord.name.ilike(f"%{cleaned}%"),
                    ),
                )
                .order_by(CodeSymbolRecord.id)
                .limit(limit)
            )
            return [_symbol_record_to_schema(r) for r in session.execute(stmt).scalars()]

    async def find_symbols_by_name(
        self, repository_id: str, name_or_id: str, *, limit: int = 10
    ) -> list[CodeSymbol]:
        """Resolve symbol candidates by exact ID, qualified name, or partial name."""
        return await asyncio.to_thread(
            self._find_symbols_by_name_sync, repository_id, name_or_id, limit=limit
        )

    def _query_dependencies_sync(
        self,
        repository_id: str,
        *,
        file_path: str | None,
        module: str | None,
        language: str | None,
        relationship_type: str | None,
        resolution_status: ResolutionStatus | None,
        limit: int,
        offset: int,
    ) -> tuple[list[CodeDependency], int]:
        with self._session_factory() as session:
            filters = [CodeDependencyRecord.repository_id == repository_id]
            if file_path:
                filters.append(CodeDependencyRecord.source_file.ilike(f"%{file_path.strip()}%"))
            if module:
                mod = f"%{module.strip()}%"
                filters.append(
                    or_(
                        CodeDependencyRecord.source_module.ilike(mod),
                        CodeDependencyRecord.target_module.ilike(mod),
                    )
                )
            if language:
                filters.append(CodeDependencyRecord.language == language.strip().lower())
            if relationship_type:
                rel = relationship_type.strip().lower()
                if rel == "internal":
                    filters.append(CodeDependencyRecord.is_internal.is_(True))
                elif rel == "external":
                    filters.append(CodeDependencyRecord.is_internal.is_(False))
            if resolution_status is not None:
                filters.append(CodeDependencyRecord.resolution_status == resolution_status.value)

            total = int(
                session.execute(
                    select(func.count(CodeDependencyRecord.id)).where(*filters)
                ).scalar_one()
            )
            rows = session.execute(
                select(CodeDependencyRecord)
                .where(*filters)
                .order_by(
                    CodeDependencyRecord.source_file,
                    CodeDependencyRecord.line_number,
                    CodeDependencyRecord.id,
                )
                .offset(offset)
                .limit(limit)
            ).scalars()
            return [_dependency_record_to_schema(r) for r in rows], total

    async def query_dependencies(
        self,
        repository_id: str,
        *,
        file_path: str | None = None,
        module: str | None = None,
        language: str | None = None,
        relationship_type: str | None = None,
        resolution_status: ResolutionStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[CodeDependency], int]:
        """Query persisted dependency edges with filtering and pagination."""
        return await asyncio.to_thread(
            self._query_dependencies_sync,
            repository_id,
            file_path=file_path,
            module=module,
            language=language,
            relationship_type=relationship_type,
            resolution_status=resolution_status,
            limit=limit,
            offset=offset,
        )

    def _get_all_dependencies_sync(self, repository_id: str) -> list[CodeDependency]:
        with self._session_factory() as session:
            rows = session.execute(
                select(CodeDependencyRecord)
                .where(CodeDependencyRecord.repository_id == repository_id)
                .order_by(CodeDependencyRecord.id)
            ).scalars()
            return [_dependency_record_to_schema(r) for r in rows]

    async def get_all_dependencies(self, repository_id: str) -> list[CodeDependency]:
        """Load all persisted dependencies for a repository."""
        return await asyncio.to_thread(self._get_all_dependencies_sync, repository_id)

    def _get_graph_nodes_sync(
        self,
        repository_id: str,
        *,
        node_types: list[GraphNodeType] | None,
        search: str | None,
    ) -> list[GraphNode]:
        with self._session_factory() as session:
            filters = [GraphNodeRecord.repository_id == repository_id]
            if node_types:
                filters.append(GraphNodeRecord.node_type.in_([t.value for t in node_types]))
            if search:
                filters.append(GraphNodeRecord.label.ilike(f"%{search.strip()}%"))
            rows = session.execute(
                select(GraphNodeRecord).where(*filters).order_by(GraphNodeRecord.id)
            ).scalars()
            return [_node_record_to_schema(r) for r in rows]

    async def get_graph_nodes(
        self,
        repository_id: str,
        *,
        node_types: list[GraphNodeType] | None = None,
        search: str | None = None,
    ) -> list[GraphNode]:
        """Load graph nodes filtered by type or label."""
        return await asyncio.to_thread(
            self._get_graph_nodes_sync,
            repository_id,
            node_types=node_types,
            search=search,
        )

    def _get_graph_edges_sync(
        self,
        repository_id: str,
        *,
        edge_types: list[GraphEdgeType] | None,
        node_id: str | None,
    ) -> list[GraphEdge]:
        with self._session_factory() as session:
            filters = [GraphEdgeRecord.repository_id == repository_id]
            if edge_types:
                filters.append(GraphEdgeRecord.edge_type.in_([t.value for t in edge_types]))
            if node_id:
                filters.append(
                    or_(
                        GraphEdgeRecord.source_id == node_id,
                        GraphEdgeRecord.target_id == node_id,
                    )
                )
            rows = session.execute(
                select(GraphEdgeRecord).where(*filters).order_by(GraphEdgeRecord.id)
            ).scalars()
            return [_edge_record_to_schema(r) for r in rows]

    async def get_graph_edges(
        self,
        repository_id: str,
        *,
        edge_types: list[GraphEdgeType] | None = None,
        node_id: str | None = None,
    ) -> list[GraphEdge]:
        """Load graph edges filtered by relationship type or connected node."""
        return await asyncio.to_thread(
            self._get_graph_edges_sync,
            repository_id,
            edge_types=edge_types,
            node_id=node_id,
        )

    def _get_symbol_edges_sync(
        self, repository_id: str, symbol_id: str
    ) -> tuple[list[GraphEdge], list[GraphEdge], list[GraphNode]]:
        with self._session_factory() as session:
            incoming = [
                _edge_record_to_schema(r)
                for r in session.execute(
                    select(GraphEdgeRecord).where(
                        GraphEdgeRecord.repository_id == repository_id,
                        GraphEdgeRecord.target_id == symbol_id,
                    )
                ).scalars()
            ]
            outgoing = [
                _edge_record_to_schema(r)
                for r in session.execute(
                    select(GraphEdgeRecord).where(
                        GraphEdgeRecord.repository_id == repository_id,
                        GraphEdgeRecord.source_id == symbol_id,
                    )
                ).scalars()
            ]
            neighbor_ids = {e.source for e in incoming} | {e.target for e in outgoing}
            neighbor_ids.discard(symbol_id)
            related: list[GraphNode] = []
            if neighbor_ids:
                related = [
                    _node_record_to_schema(r)
                    for r in session.execute(
                        select(GraphNodeRecord).where(
                            GraphNodeRecord.repository_id == repository_id,
                            GraphNodeRecord.node_id.in_(sorted(neighbor_ids)),
                        )
                    ).scalars()
                ]
            return incoming, outgoing, related

    async def get_symbol_edges(
        self, repository_id: str, symbol_id: str
    ) -> tuple[list[GraphEdge], list[GraphEdge], list[GraphNode]]:
        """Fetch incoming/outgoing edges and neighbor nodes for a symbol."""
        return await asyncio.to_thread(self._get_symbol_edges_sync, repository_id, symbol_id)

    def _get_architecture_snapshot_sync(
        self, repository_id: str
    ) -> ArchitectureOverviewResponse | None:
        with self._session_factory() as session:
            row = session.get(ArchitectureSnapshotRecord, repository_id)
            if row is None:
                return None
            return ArchitectureOverviewResponse.model_validate_json(row.snapshot_json)

    async def get_architecture_snapshot(
        self, repository_id: str
    ) -> ArchitectureOverviewResponse | None:
        """Load cached architecture overview snapshot."""
        return await asyncio.to_thread(self._get_architecture_snapshot_sync, repository_id)
