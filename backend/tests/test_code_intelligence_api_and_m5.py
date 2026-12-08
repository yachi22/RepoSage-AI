"""Integration tests for Milestone 6 REST endpoints and M5 LangGraph integration."""

from datetime import datetime, timezone
import json
from pathlib import Path

from fastapi import status
from httpx import ASGITransport, AsyncClient
import pytest

from app.core.config import Settings
from app.main import create_app
from app.schemas.code_intelligence import (
    AnalysisStatus,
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
from tests.conftest import DeterministicEmbeddingService, FakeLLMProvider
from tests.test_investigation_graph import ScriptedInvestigationLLM


def _sample_inventory(repo_id: str = "repo-intel-api") -> RepositoryInventoryResponse:
    routes_code = """from app.auth import verify_session

class AuthRouter:
    def login(self, token: str):
        return verify_session(token)
"""
    auth_code = """from app.db import fetch_account

def verify_session(token: str) -> bool:
    return fetch_account(token) is not None
"""
    db_code = """def fetch_account(token: str):
    return {"user": token}
"""
    files = [
        FileMetadata(
            relative_path="app/routes.py",
            size_bytes=len(routes_code),
            language="python",
            classification=FileClassification.SUPPORTED,
            parsing_status=ParsingStatus.PARSED,
            line_count=5,
        ),
        FileMetadata(
            relative_path="app/auth.py",
            size_bytes=len(auth_code),
            language="python",
            classification=FileClassification.SUPPORTED,
            parsing_status=ParsingStatus.PARSED,
            line_count=4,
        ),
        FileMetadata(
            relative_path="app/db.py",
            size_bytes=len(db_code),
            language="python",
            classification=FileClassification.SUPPORTED,
            parsing_status=ParsingStatus.PARSED,
            line_count=2,
        ),
    ]
    chunks = [
        CodeChunk(
            chunk_id=f"{repo_id}:routes:1",
            repository_id=repo_id,
            relative_path="app/routes.py",
            language="python",
            symbol_name="AuthRouter",
            symbol_type="class_definition",
            start_line=1,
            end_line=5,
            source_code=routes_code,
        ),
        CodeChunk(
            chunk_id=f"{repo_id}:auth:1",
            repository_id=repo_id,
            relative_path="app/auth.py",
            language="python",
            symbol_name="verify_session",
            symbol_type="function_definition",
            start_line=1,
            end_line=4,
            source_code=auth_code,
        ),
        CodeChunk(
            chunk_id=f"{repo_id}:db:1",
            repository_id=repo_id,
            relative_path="app/db.py",
            language="python",
            symbol_name="fetch_account",
            symbol_type="function_definition",
            start_line=1,
            end_line=2,
            source_code=db_code,
        ),
    ]
    return RepositoryInventoryResponse(
        metadata=RepositoryMetadata(
            repository_id=repo_id,
            repository_name="intel-api-demo",
            owner="acme",
            repository_url="https://github.com/acme/intel-api-demo",
            default_branch="main",
            commit_sha="b" * 40,
            total_scanned_files=3,
            supported_source_files=3,
            unsupported_files=0,
            skipped_files=0,
            language_distribution={"python": 3},
            total_extracted_symbols=4,
            parsing_errors_count=0,
            ingestion_status="completed",
            ingested_at=datetime.now(timezone.utc),
        ),
        files=files,
        chunks=chunks,
        parsing_errors=[],
    )


@pytest.mark.asyncio
async def test_code_intelligence_rest_endpoints_end_to_end(tmp_path: Path) -> None:
    """Exercise all M6 API endpoints, filters, pagination, graph limits, and 404/422 errors."""
    settings = Settings(
        _env_file=None,
        app_env="testing",
        database_url=f"sqlite:///{(tmp_path / 'api_intel.db').as_posix()}",
        chroma_persist_directory=str(tmp_path / "chroma"),
        embedding_model="test-deterministic-embedder",
        embedding_expected_dimension=16,
        groq_api_key="test-key",
    )
    fake_llm = FakeLLMProvider(
        response_payload={
            "summary": "The app separates routes, auth verification, and db access cleanly."
        }
    )
    app = create_app(
        settings=settings,
        embedding_service=DeterministicEmbeddingService(),
        llm_provider=fake_llm,
    )

    try:
        inventory = _sample_inventory()
        await app.state.repository_store.save_inventory(inventory)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Trigger static analysis on persisted chunks without re-cloning
            analyze_resp = await client.post(
                f"/api/v1/repositories/{inventory.metadata.repository_id}/analyze"
            )
            assert analyze_resp.status_code == status.HTTP_200_OK
            analyze_payload = analyze_resp.json()
            assert analyze_payload["analysis_status"] == AnalysisStatus.COMPLETED.value
            assert analyze_payload["total_symbols"] >= 4
            assert analyze_payload["total_dependencies"] >= 2

            # 2. Deterministic architecture overview
            arch_resp = await client.get(
                f"/api/v1/repositories/{inventory.metadata.repository_id}/architecture"
            )
            assert arch_resp.status_code == status.HTTP_200_OK
            arch_data = arch_resp.json()
            assert arch_data["llm_summary_used"] is False
            assert arch_data["extracted_facts"]
            assert len(arch_data["directories"]) >= 1

            # 3. LLM-enriched architecture overview
            arch_llm_resp = await client.get(
                f"/api/v1/repositories/{inventory.metadata.repository_id}/architecture",
                params={"include_llm_summary": "true"},
            )
            assert arch_llm_resp.status_code == status.HTTP_200_OK
            assert arch_llm_resp.json()["llm_summary_used"] is True
            assert "separates routes" in arch_llm_resp.json()["summary"]

            # 4. Bounded architecture graph projections & repeated query params
            graph_resp = await client.get(
                f"/api/v1/repositories/{inventory.metadata.repository_id}/architecture/graph",
                params=[
                    ("graph_type", GraphViewType.CALLS.value),
                    ("node_types", "function"),
                    ("node_types", "method"),
                    ("limit_nodes", "2"),
                ],
            )
            assert graph_resp.status_code == status.HTTP_200_OK
            graph_data = graph_resp.json()
            assert len(graph_data["nodes"]) <= 2

            # 5. Symbols list, pagination & detail
            syms_resp = await client.get(
                f"/api/v1/repositories/{inventory.metadata.repository_id}/symbols",
                params={"q": "verify_session", "limit": 10, "offset": 0},
            )
            assert syms_resp.status_code == status.HTTP_200_OK
            syms_data = syms_resp.json()
            assert syms_data["total"] == 1
            verify_sym_id = syms_data["items"][0]["symbol_id"]

            sym_detail_resp = await client.get(
                f"/api/v1/repositories/{inventory.metadata.repository_id}/symbols/{verify_sym_id}"
            )
            assert sym_detail_resp.status_code == status.HTTP_200_OK
            sym_detail = sym_detail_resp.json()
            assert sym_detail["symbol"]["name"] == "verify_session"
            assert len(sym_detail["incoming_edges"]) >= 1
            assert len(sym_detail["outgoing_edges"]) >= 1

            # Missing symbol returns 404
            missing_sym = await client.get(
                f"/api/v1/repositories/{inventory.metadata.repository_id}/symbols/does-not-exist"
            )
            assert missing_sym.status_code == status.HTTP_404_NOT_FOUND

            # 6. Dependencies endpoint filtering
            deps_resp = await client.get(
                f"/api/v1/repositories/{inventory.metadata.repository_id}/dependencies",
                params={
                    "relationship_type": "internal",
                    "resolution_status": ResolutionStatus.RESOLVED.value,
                },
            )
            assert deps_resp.status_code == status.HTTP_200_OK
            assert deps_resp.json()["total"] == 2

            # 7. Call graph & call-chain tracing
            cg_resp = await client.get(
                f"/api/v1/repositories/{inventory.metadata.repository_id}/call-graph",
                params={"symbol": "login", "direction": "outgoing", "depth": 3},
            )
            assert cg_resp.status_code == status.HTTP_200_OK
            cg_data = cg_resp.json()
            assert cg_data["root_symbol_name"] == "app.routes.AuthRouter.login"
            assert any(n["label"] == "fetch_account" for n in cg_data["nodes"])

            missing_cg = await client.get(
                f"/api/v1/repositories/{inventory.metadata.repository_id}/call-graph",
                params={"symbol": "totally_unknown_symbol"},
            )
            assert missing_cg.status_code == status.HTTP_404_NOT_FOUND

            chain_resp = await client.post(
                f"/api/v1/repositories/{inventory.metadata.repository_id}/call-chain",
                json={
                    "source_symbol": "login",
                    "target_symbol": "fetch_account",
                    "max_depth": 4,
                },
            )
            assert chain_resp.status_code == status.HTTP_200_OK
            chain_data = chain_resp.json()
            assert chain_data["total_paths"] == 1
            assert [s["symbol_name"] for s in chain_data["paths"][0]["steps"]] == [
                "app.routes.AuthRouter.login",
                "app.auth.verify_session",
                "app.db.fetch_account",
            ]

            # Empty call-chain request must reject with 422
            bad_chain = await client.post(
                f"/api/v1/repositories/{inventory.metadata.repository_id}/call-chain",
                json={},
            )
            assert bad_chain.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

            # Unknown repository returns 404
            missing_repo = await client.get(
                "/api/v1/repositories/unknown-repo/architecture"
            )
            assert missing_repo.status_code == status.HTTP_404_NOT_FOUND
    finally:
        app.state.repository_store.dispose()


@pytest.mark.asyncio
async def test_m5_investigation_uses_static_code_intelligence_with_validated_citations(
    tmp_path: Path,
) -> None:
    """Ensure M5 LangGraph agent enriches architectural queries with M6 structural facts while preserving citations."""
    settings = Settings(
        _env_file=None,
        app_env="testing",
        database_url=f"sqlite:///{(tmp_path / 'm5_intel.db').as_posix()}",
        chroma_persist_directory=str(tmp_path / "chroma"),
        embedding_model="test-deterministic-embedder",
        embedding_expected_dimension=16,
        groq_api_key="test-key",
    )
    scripted_llm = ScriptedInvestigationLLM(
        responses=[
            # Node B: Plan
            json.dumps(
                {
                    "objective": "Trace how login reaches account lookup and map module architecture.",
                    "subquestions": [
                        "How does AuthRouter.login call verify_session and fetch_account?"
                    ],
                    "suggested_areas": ["app/routes.py", "app/auth.py", "app/db.py"],
                    "search_queries": ["login verify_session fetch_account"],
                    "strategy": "Inspect login route, auth verification, and database lookup.",
                    "expected_evidence": ["login", "verify_session", "fetch_account"],
                }
            ),
            # Node D: Evaluate evidence -> sufficient
            json.dumps(
                {
                    "answered_subquestions": [
                        "How does AuthRouter.login call verify_session and fetch_account?"
                    ],
                    "unanswered_subquestions": [],
                    "needs_more_retrieval": False,
                    "followup_queries": [],
                    "rationale": "Static call chain and source chunks clearly show login -> verify_session -> fetch_account.",
                    "subquestion_coverage": [],
                }
            ),
            # Node F: Report synthesizer
            json.dumps(
                {
                    "objective": "Trace how login reaches account lookup and map module architecture.",
                    "executive_summary": "AuthRouter.login delegates to verify_session [1], which calls fetch_account [2].",
                    "findings": [
                        {
                            "title": "Login Execution Path",
                            "explanation": "login invokes verify_session [1] which resolves account data via fetch_account [2].",
                            "reasoning": "Confirmed via Tree-sitter call resolution and AST chunks.",
                            "citation_ids": ["1", "2", "99"],
                        }
                    ],
                    "technical_explanation": "Routes delegate token checks to app/auth.py [1] and database lookup to app/db.py [2].",
                    "evidence_backed_reasoning": "Both static call graph and indexed chunks confirm the call chain [1] [2].",
                    "unanswered_questions": [],
                    "limitations": ["Static analysis only."],
                    "confidence": "high",
                }
            ),
        ]
    )

    app = create_app(
        settings=settings,
        embedding_service=DeterministicEmbeddingService(),
        llm_provider=scripted_llm,
    )

    try:
        inventory = _sample_inventory("repo-m5-m6")
        await app.state.repository_store.save_inventory(inventory)
        await app.state.indexing_service.index_repository("repo-m5-m6")
        await app.state.code_intelligence_service.analyze_persisted_repository("repo-m5-m6")

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            resp = await client.post(
                "/api/v1/repositories/repo-m5-m6/investigate",
                json={
                    "question": "How is the repository architecture structured and how does login flow work?"
                },
            )
            assert resp.status_code == status.HTTP_200_OK
            payload = resp.json()
            assert payload["status"] == "completed"
            assert payload["findings"][0]["citation_ids"]
            assert "99" not in payload["findings"][0]["citation_ids"]

            # Confirm static_code_intelligence block was included in LangGraph synthesizer prompt
            synthesizer_messages = " ".join(m.content for m in scripted_llm.calls[-1])
            assert "<static_code_intelligence>" in synthesizer_messages
            assert (
                "AuthRouter" in synthesizer_messages
                or "verify_session" in synthesizer_messages
            )
    finally:
        app.state.repository_store.dispose()
