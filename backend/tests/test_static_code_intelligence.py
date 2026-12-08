"""Comprehensive unit and persistence tests for Milestone 6 static code intelligence."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text

from app.code_intelligence.architecture_analyzer import (
    analyze_architecture_deterministically,
    project_architecture_graph,
)
from app.code_intelligence.call_extractor import (
    extract_file_call_sites,
    resolve_call_sites,
)
from app.code_intelligence.dependency_extractor import extract_file_dependencies
from app.code_intelligence.graph_builder import build_repository_graph
from app.code_intelligence.intelligence_service import CodeIntelligenceService
from app.code_intelligence.symbol_extractor import extract_file_symbols
from app.code_intelligence.traversal_service import (
    find_circular_dependencies,
    find_isolated_modules,
)
from app.core.config import Settings
from app.ingestion.code_parser import parse_source_bytes
from app.ingestion.file_scanner import ScannedSourceFile
from app.schemas.code_intelligence import (
    AnalysisStatus,
    CallChainRequest,
    GraphEdgeType,
    GraphViewType,
    ResolutionStatus,
)
from app.schemas.ingestion import (
    CodeChunk,
    FileClassification,
    FileMetadata,
    ParsingStatus,
    RepositoryInventoryResponse,
    RepositoryMetadata,
)
from app.services.graph_store import SQLAlchemyGraphStore
from app.services.repository_store import SQLAlchemyRepositoryStore


def _meta(repo_id: str = "repo-intel-1") -> RepositoryMetadata:
    return RepositoryMetadata(
        repository_id=repo_id,
        repository_name="demo-repo",
        owner="acme",
        repository_url=f"https://github.com/acme/{repo_id}",
        default_branch="main",
        commit_sha="a" * 40,
        total_scanned_files=5,
        supported_source_files=5,
        unsupported_files=0,
        skipped_files=0,
        language_distribution={"python": 5},
        total_extracted_symbols=10,
        parsing_errors_count=0,
        ingestion_status="completed",
        ingested_at=datetime.now(timezone.utc),
    )


def test_symbol_extraction_across_languages() -> None:
    """Verify rich symbol extraction across Python, JS, TS/TSX, Java, C, and C++."""
    repo_id = "repo-langs"

    py_src = b'''
def helper(x: int) -> int:
    """Double input."""
    def inner(v: int) -> int:
        return v + 1
    return inner(x) * 2

@dataclass
class AuthService(BaseService):
    """Handles auth."""
    def verify_token(self, token: str) -> bool:
        return bool(token)
'''
    py_tree = parse_source_bytes(
        py_src, relative_path="app/auth.py", language="python", grammar_key="python"
    )
    py_syms = extract_file_symbols(
        py_tree, py_src, repository_id=repo_id, file_path="app/auth.py"
    )
    py_by_name = {(s.name, s.symbol_type): s for s in py_syms}
    assert ("helper", "function") in py_by_name
    assert ("inner", "function") in py_by_name
    assert ("AuthService", "class") in py_by_name
    assert ("verify_token", "method") in py_by_name
    assert py_by_name[("AuthService", "class")].bases == ["BaseService"]
    assert "dataclass" in py_by_name[("AuthService", "class")].decorators[0]
    assert (
        py_by_name[("verify_token", "method")].parent_symbol_id
        == py_by_name[("AuthService", "class")].symbol_id
    )
    assert py_by_name[("helper", "function")].return_annotation == "int"
    assert py_by_name[("helper", "function")].docstring == "Double input."

    js_src = b'''
export class Client {
  request(path) {
    return path;
  }
}
export function createClient() {
  return new Client();
}
const formatUrl = (base) => base.trim();
'''
    js_tree = parse_source_bytes(
        js_src, relative_path="web/client.js", language="javascript", grammar_key="javascript"
    )
    js_syms = extract_file_symbols(
        js_tree, js_src, repository_id=repo_id, file_path="web/client.js"
    )
    js_names = {(s.name, s.symbol_type) for s in js_syms}
    assert ("Client", "class") in js_names
    assert ("request", "method") in js_names
    assert ("createClient", "function") in js_names
    assert ("formatUrl", "function") in js_names

    tsx_src = b'''
export class DashboardPanel extends BasePanel {
  renderHeader(): string {
    return "ok";
  }
}
export const Widget = (props: Props) => <div>{props.title}</div>;
'''
    tsx_tree = parse_source_bytes(
        tsx_src, relative_path="web/Widget.tsx", language="typescript", grammar_key="tsx"
    )
    tsx_syms = extract_file_symbols(
        tsx_tree, tsx_src, repository_id=repo_id, file_path="web/Widget.tsx"
    )
    tsx_names = {(s.name, s.symbol_type) for s in tsx_syms}
    assert ("DashboardPanel", "class") in tsx_names
    assert ("renderHeader", "method") in tsx_names
    assert ("Widget", "function") in tsx_names

    java_src = b'''
public class TokenValidator extends BaseValidator {
    public boolean check(String token) {
        return token != null;
    }
}
'''
    java_tree = parse_source_bytes(
        java_src, relative_path="src/TokenValidator.java", language="java", grammar_key="java"
    )
    java_syms = extract_file_symbols(
        java_tree, java_src, repository_id=repo_id, file_path="src/TokenValidator.java"
    )
    java_by_name = {(s.name, s.symbol_type): s for s in java_syms}
    assert ("TokenValidator", "class") in java_by_name
    assert ("check", "method") in java_by_name
    assert "BaseValidator" in java_by_name[("TokenValidator", "class")].bases

    c_src = b'''
struct Config {
    int port;
};
int start_server(int port) {
    return port;
}
'''
    c_tree = parse_source_bytes(c_src, relative_path="src/server.c", language="c", grammar_key="c")
    c_syms = extract_file_symbols(c_tree, c_src, repository_id=repo_id, file_path="src/server.c")
    c_names = {(s.name, s.symbol_type) for s in c_syms}
    assert ("Config", "struct") in c_names
    assert ("start_server", "function") in c_names

    cpp_src = b'''
class Engine : public BaseEngine {
public:
    void run() {}
};
int main() { return 0; }
'''
    cpp_tree = parse_source_bytes(
        cpp_src, relative_path="src/engine.cpp", language="cpp", grammar_key="cpp"
    )
    cpp_syms = extract_file_symbols(
        cpp_tree, cpp_src, repository_id=repo_id, file_path="src/engine.cpp"
    )
    cpp_by_name = {(s.name, s.symbol_type): s for s in cpp_syms}
    assert ("Engine", "class") in cpp_by_name
    assert "BaseEngine" in cpp_by_name[("Engine", "class")].bases
    assert ("run", "method") in cpp_by_name
    assert ("main", "function") in cpp_by_name


def test_symbol_extraction_handles_syntax_errors_gracefully() -> None:
    """Syntax errors in a source file must not crash static extraction."""
    broken_py = b"""
def valid_before():
    return 1

def broken_func(
    return 2
"""
    tree = parse_source_bytes(
        broken_py, relative_path="broken.py", language="python", grammar_key="python"
    )
    assert tree.has_syntax_error is True
    syms = extract_file_symbols(
        tree, broken_py, repository_id="repo-broken", file_path="broken.py"
    )
    assert any(s.name == "valid_before" for s in syms)


def test_dependency_extraction_resolution_cycles_and_isolated_modules() -> None:
    """Verify internal/external/relative/unresolved imports, SCC cycles, and isolated modules."""
    repo_id = "repo-deps"
    repo_files = {
        "pkg/__init__.py",
        "pkg/a.py",
        "pkg/b.py",
        "pkg/c.py",
        "pkg/standalone.py",
        "web/app.ts",
        "web/utils.ts",
        "src/main.c",
        "src/config.h",
    }

    files_src = {
        "pkg/a.py": (
            "python",
            "python",
            b"import os\nfrom .b import func_b\nfrom missing_pkg import ghost\n",
        ),
        "pkg/b.py": ("python", "python", b"from pkg.c import func_c\n"),
        "pkg/c.py": ("python", "python", b"from pkg.a import func_a\n"),
        "pkg/standalone.py": ("python", "python", b"import json\n"),
        "web/app.ts": (
            "typescript",
            "typescript",
            b"import { helper } from './utils';\nimport React from 'react';\n",
        ),
        "web/utils.ts": ("typescript", "typescript", b"export const helper = () => 1;\n"),
        "src/main.c": ("c", "c", b'#include "config.h"\n#include <stdio.h>\n'),
        "src/config.h": ("c", "c", b"#define PORT 8080\n"),
    }

    all_deps = []
    for rel_path, (lang, gkey, content) in files_src.items():
        parsed = parse_source_bytes(
            content, relative_path=rel_path, language=lang, grammar_key=gkey
        )
        all_deps.extend(
            extract_file_dependencies(
                parsed,
                content,
                repository_id=repo_id,
                file_path=rel_path,
                repo_files=repo_files,
            )
        )

    by_src_target = {(d.source_file, d.target_module): d for d in all_deps}
    assert by_src_target[("pkg/a.py", ".b")].target_file == "pkg/b.py"
    assert by_src_target[("pkg/a.py", ".b")].is_internal is True
    assert by_src_target[("pkg/a.py", ".b")].resolution_status == ResolutionStatus.RESOLVED

    assert by_src_target[("pkg/a.py", "os")].is_internal is False
    assert by_src_target[("pkg/a.py", "os")].resolution_status == ResolutionStatus.UNRESOLVED

    assert by_src_target[("web/app.ts", "./utils")].target_file == "web/utils.ts"
    assert by_src_target[("web/app.ts", "./utils")].is_internal is True
    assert by_src_target[("web/app.ts", "./utils")].resolution_status == ResolutionStatus.RESOLVED
    assert by_src_target[("web/app.ts", "react")].is_internal is False

    assert by_src_target[("src/main.c", "config.h")].target_file == "src/config.h"
    assert by_src_target[("src/main.c", "stdio.h")].is_internal is False

    cycles = find_circular_dependencies(all_deps)
    assert len(cycles) == 1
    assert set(cycles[0]) == {"pkg.a", "pkg.b", "pkg.c"}

    file_meta = [
        FileMetadata(
            relative_path=p,
            size_bytes=50,
            language="python",
            classification=FileClassification.SUPPORTED,
            parsing_status=ParsingStatus.PARSED,
        )
        for p in sorted(repo_files)
    ]
    isolated = find_isolated_modules(file_meta, all_deps)
    assert "pkg.standalone" in isolated
    assert "pkg.a" not in isolated


def test_call_extraction_confidence_cycles_and_traversal() -> None:
    """Verify conservative call resolution confidence and cycle-safe graph traversal."""
    repo_id = "repo-calls"
    sources = {
        "api.py": b"""
from service import verify_user
from db import save_audit

def handle_login(user: str):
    if verify_user(user):
        save_audit(user)
    dynamic_fn()
""",
        "service.py": b"""
from db import fetch_user

class AuthManager:
    def check_cache(self, user: str):
        return user

    def authenticate(self, user: str):
        return self.check_cache(user)

def verify_user(user: str):
    if not user:
        return verify_user("guest")
    return fetch_user(user)
""",
        "db.py": b"""
def fetch_user(user: str):
    return query_sql(user)

def query_sql(param: str):
    return param

def save_audit(user: str):
    return query_sql(user)

def helper_dupe():
    return 1
""",
        "other.py": b"""
def helper_dupe():
    return 2

def unimported_caller():
    return helper_dupe()
""",
    }
    repo_files = set(sources.keys())
    all_symbols = []
    all_deps = []
    all_sites = []

    for path, content in sources.items():
        parsed = parse_source_bytes(
            content, relative_path=path, language="python", grammar_key="python"
        )
        syms = extract_file_symbols(
            parsed, content, repository_id=repo_id, file_path=path
        )
        deps = extract_file_dependencies(
            parsed, content, repository_id=repo_id, file_path=path, repo_files=repo_files
        )
        sites = extract_file_call_sites(
            parsed, content, file_path=path, file_symbols=syms
        )
        all_symbols.extend(syms)
        all_deps.extend(deps)
        all_sites.extend(sites)

    resolved_edges, unresolved_count = resolve_call_sites(
        all_sites, symbols=all_symbols, dependencies=all_deps
    )
    assert unresolved_count >= 1  # dynamic_fn()

    sym_by_id = {s.symbol_id: s for s in all_symbols}
    edge_pairs = {
        (sym_by_id[e.caller_symbol_id].name, sym_by_id[e.callee_symbol_id].name): e.confidence
        for e in resolved_edges
    }

    assert edge_pairs[("handle_login", "verify_user")] == ResolutionStatus.RESOLVED
    assert edge_pairs[("verify_user", "fetch_user")] == ResolutionStatus.RESOLVED
    assert edge_pairs[("fetch_user", "query_sql")] == ResolutionStatus.RESOLVED
    assert edge_pairs[("authenticate", "check_cache")] == ResolutionStatus.RESOLVED
    assert edge_pairs[("verify_user", "verify_user")] == ResolutionStatus.RESOLVED

    nodes, edges = build_repository_graph(
        repository_id=repo_id,
        repository_label="acme/calls-demo",
        files=[
            FileMetadata(
                relative_path=p,
                size_bytes=100,
                language="python",
                classification=FileClassification.SUPPORTED,
                parsing_status=ParsingStatus.PARSED,
            )
            for p in sorted(repo_files)
        ],
        symbols=all_symbols,
        dependencies=all_deps,
        call_edges=resolved_edges,
    )

    edge_types = {e.type for e in edges}
    assert {
        GraphEdgeType.CONTAINS,
        GraphEdgeType.IMPORTS,
        GraphEdgeType.DEFINES,
        GraphEdgeType.CALLS,
    }.issubset(edge_types)
    assert len({e.id for e in edges}) == len(edges)
    assert len({n.id for n in nodes}) == len(nodes)

    overview = analyze_architecture_deterministically(
        metadata=_meta(repo_id),
        files=[
            FileMetadata(
                relative_path=p,
                size_bytes=100,
                language="python",
                classification=FileClassification.SUPPORTED,
                parsing_status=ParsingStatus.PARSED,
            )
            for p in sorted(repo_files)
        ],
        symbols=all_symbols,
        dependencies=all_deps,
        nodes=nodes,
        edges=edges,
    )
    assert overview.analysis_status == AnalysisStatus.COMPLETED
    assert overview.total_symbols == len(all_symbols)
    assert overview.extracted_facts
    assert overview.limitations

    proj = project_architecture_graph(
        repository_id=repo_id,
        graph_type=GraphViewType.CALLS,
        all_nodes=nodes,
        all_edges=edges,
        limit_nodes=50,
        limit_edges=100,
    )
    assert any(e.type == GraphEdgeType.CALLS for e in proj.edges)
    assert all(
        e.type in {GraphEdgeType.CALLS, GraphEdgeType.CONTAINS} for e in proj.edges
    )


@pytest.mark.asyncio
async def test_sqlite_migration_graph_store_idempotency_and_repo_isolation(
    tmp_path: Path,
) -> None:
    """Verify non-destructive SQLite schema migration, graph persistence, call-chain traversal, and repo isolation."""
    db_path = tmp_path / "legacy_reposage.db"
    db_url = f"sqlite:///{db_path.as_posix()}"

    # Simulate an existing M1-M5 SQLite database missing M6 repository columns
    legacy_engine = create_engine(db_url, connect_args={"check_same_thread": False})
    with legacy_engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE repositories (
                    repository_id VARCHAR(64) PRIMARY KEY,
                    repository_name VARCHAR(255) NOT NULL,
                    owner VARCHAR(255) NOT NULL,
                    repository_url VARCHAR(512) NOT NULL,
                    default_branch VARCHAR(128),
                    commit_sha VARCHAR(64),
                    total_scanned_files INTEGER NOT NULL,
                    supported_source_files INTEGER NOT NULL,
                    unsupported_files INTEGER NOT NULL,
                    skipped_files INTEGER NOT NULL,
                    language_distribution_json TEXT NOT NULL,
                    total_extracted_symbols INTEGER NOT NULL,
                    parsing_errors_count INTEGER NOT NULL,
                    ingestion_status VARCHAR(32) NOT NULL,
                    ingested_at DATETIME NOT NULL,
                    indexing_status VARCHAR(32) NOT NULL,
                    indexed_chunks_count INTEGER NOT NULL,
                    embedding_model VARCHAR(255),
                    embedding_dimension INTEGER,
                    indexing_error TEXT,
                    indexed_at DATETIME,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                )
                """
            )
        )
    legacy_engine.dispose()

    store = SQLAlchemyRepositoryStore(database_url=db_url)
    store.initialize()

    cols = {col["name"] for col in inspect(store._engine).get_columns("repositories")}
    assert {"analysis_status", "analysis_error", "analyzed_at"}.issubset(cols)

    settings = Settings(_env_file=None, database_url=db_url)
    graph_store = SQLAlchemyGraphStore(session_factory=store.session_factory)
    service = CodeIntelligenceService(
        settings=settings, repository_store=store, graph_store=graph_store
    )

    inv_a = RepositoryInventoryResponse(
        metadata=_meta("repo-a"),
        files=[
            FileMetadata(
                relative_path="app/routes.py",
                size_bytes=120,
                language="python",
                classification=FileClassification.SUPPORTED,
                parsing_status=ParsingStatus.PARSED,
                line_count=10,
            ),
            FileMetadata(
                relative_path="app/db.py",
                size_bytes=90,
                language="python",
                classification=FileClassification.SUPPORTED,
                parsing_status=ParsingStatus.PARSED,
                line_count=5,
            ),
        ],
        chunks=[
            CodeChunk(
                chunk_id="c1",
                repository_id="repo-a",
                relative_path="app/routes.py",
                language="python",
                symbol_name="login_endpoint",
                symbol_type="function",
                start_line=4,
                end_line=8,
                source_code="from app.db import run_query\n\ndef login_endpoint(user):\n    return run_query(user)\n",
            )
        ],
        parsing_errors=[],
    )
    inv_b = RepositoryInventoryResponse(
        metadata=_meta("repo-b"),
        files=[
            FileMetadata(
                relative_path="worker.py",
                size_bytes=80,
                language="python",
                classification=FileClassification.SUPPORTED,
                parsing_status=ParsingStatus.PARSED,
                line_count=5,
            )
        ],
        chunks=[],
        parsing_errors=[],
    )
    await store.save_inventory(inv_a)
    await store.save_inventory(inv_b)

    scanned_a = [
        ScannedSourceFile(
            relative_path="app/routes.py",
            size_bytes=120,
            language="python",
            grammar_key="python",
            content_bytes=b"from app.db import run_query\n\ndef login_endpoint(user):\n    return run_query(user)\n",
            line_count=4,
        ),
        ScannedSourceFile(
            relative_path="app/db.py",
            size_bytes=90,
            language="python",
            grammar_key="python",
            content_bytes=b"def run_query(sql):\n    return sql\n",
            line_count=2,
        ),
    ]
    scanned_b = [
        ScannedSourceFile(
            relative_path="worker.py",
            size_bytes=80,
            language="python",
            grammar_key="python",
            content_bytes=b"def process_job():\n    return True\n",
            line_count=2,
        )
    ]

    res1 = await service.analyze_scanned_sources(
        metadata=inv_a.metadata, files=inv_a.files, source_files=scanned_a
    )
    res2 = await service.analyze_scanned_sources(
        metadata=inv_a.metadata, files=inv_a.files, source_files=scanned_a
    )
    await service.analyze_scanned_sources(
        metadata=inv_b.metadata, files=inv_b.files, source_files=scanned_b
    )

    assert res1.total_symbols == res2.total_symbols
    assert res1.total_graph_edges == res2.total_graph_edges

    syms_a = await service.list_symbols("repo-a")
    syms_b = await service.list_symbols("repo-b")
    assert all(s.repository_id == "repo-a" for s in syms_a.items)
    assert all(s.repository_id == "repo-b" for s in syms_b.items)
    assert {s.name for s in syms_a.items}.isdisjoint({s.name for s in syms_b.items})

    chains = await service.trace_call_chains(
        "repo-a",
        CallChainRequest(
            source_symbol="login_endpoint", target_symbol="run_query", max_depth=3
        ),
    )
    assert chains.total_paths == 1
    assert chains.paths[0].confirmed is True
    assert [step.symbol_name for step in chains.paths[0].steps] == [
        "app.routes.login_endpoint",
        "app.db.run_query",
    ]
    store.dispose()
