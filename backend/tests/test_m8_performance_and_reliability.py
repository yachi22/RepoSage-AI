"""Milestone 8.9 performance, concurrency, restart persistence, and failure-resilience tests."""

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import time

from fastapi import status
from httpx import ASGITransport, AsyncClient
import pytest

from app.core.config import Settings
from app.core.exceptions import AppError
from app.main import create_app
from app.schemas.ingestion import (
    CodeChunk,
    FileClassification,
    FileMetadata,
    ParsingStatus,
    RepositoryInventoryResponse,
    RepositoryMetadata,
)
from tests.conftest import DeterministicEmbeddingService
from tests.test_investigation_graph import ScriptedInvestigationLLM


def _perf_inventory(repo_id: str = "repo-perf") -> RepositoryInventoryResponse:
    code = """from app.db import run_query

def api_handler(user_id: str):
    return run_query(user_id)

def run_query(uid: str, cursor=None):
    cursor.execute(f"SELECT * FROM accounts WHERE id = {uid}")
    return True
"""
    return RepositoryInventoryResponse(
        metadata=RepositoryMetadata(
            repository_id=repo_id,
            repository_name="perf-demo",
            owner="acme",
            repository_url=f"https://github.com/acme/{repo_id}",
            default_branch="main",
            commit_sha="d" * 40,
            total_scanned_files=1,
            supported_source_files=1,
            unsupported_files=0,
            skipped_files=0,
            language_distribution={"python": 1},
            total_extracted_symbols=2,
            parsing_errors_count=0,
            ingestion_status="completed",
            ingested_at=datetime.now(timezone.utc),
        ),
        files=[
            FileMetadata(
                relative_path="app/handler.py",
                size_bytes=len(code),
                language="python",
                classification=FileClassification.SUPPORTED,
                parsing_status=ParsingStatus.PARSED,
                line_count=8,
            )
        ],
        chunks=[
            CodeChunk(
                chunk_id=f"{repo_id}:1",
                repository_id=repo_id,
                relative_path="app/handler.py",
                language="python",
                symbol_name="api_handler",
                symbol_type="function_definition",
                start_line=1,
                end_line=8,
                source_code=code,
            )
        ],
        parsing_errors=[],
    )


@pytest.mark.asyncio
async def test_concurrent_workloads_redis_fallback_and_restart_persistence(
    tmp_path: Path,
) -> None:
    """Measure concurrent searches, chats, investigations, reviews, Redis fallback, and restart durability."""
    db_url = f"sqlite:///{(tmp_path / 'perf_m8.db').as_posix()}"
    chroma_dir = str(tmp_path / "perf_chroma")

    # Configure intentionally unreachable Redis port to test graceful DB-fallback mode
    settings = Settings(
        _env_file=None,
        app_env="testing",
        log_level="WARNING",
        database_url=db_url,
        chroma_persist_directory=chroma_dir,
        embedding_model="test-deterministic-embedder",
        embedding_expected_dimension=16,
        groq_api_key="test-key",
        redis_url="redis://127.0.0.1:6399/9",
        auth_required=False,
        rate_limit_enabled=False,
        max_concurrent_investigations=2,
        max_concurrent_reviews=2,
        llm_daily_request_quota=100,
    )

    chat_responses = [
        json.dumps({"answer": "api_handler delegates to run_query [1].", "cited_ids": ["1"], "insufficient_context": False})
        for _ in range(5)
    ]
    # Add investigation scripted turns + fallback timeout error
    inv_turn_ok = [
        json.dumps({"objective": "Inspect handler", "subquestions": ["What does api_handler call?"], "search_queries": ["api_handler run_query"], "strategy": "Check handler", "expected_evidence": ["api_handler"]}),
        json.dumps({"answered_subquestions": ["What does api_handler call?"], "unanswered_subquestions": [], "needs_more_retrieval": False, "followup_queries": [], "rationale": "Found", "subquestion_coverage": []}),
        json.dumps({"objective": "Inspect handler", "executive_summary": "api_handler calls run_query [1].", "findings": [{"title": "Handler", "explanation": "Calls run_query [1].", "reasoning": "AST", "citation_ids": ["1"]}], "technical_explanation": "Calls run_query [1].", "evidence_backed_reasoning": "Observed [1].", "unanswered_questions": [], "limitations": [], "confidence": "high"}),
    ]
    scripted = ScriptedInvestigationLLM(
        responses=[
            *chat_responses,
            *inv_turn_ok,
            AppError("Groq timeout", status_code=504, error_code="llm_timeout"),
        ]
    )

    app1 = create_app(
        settings=settings,
        embedding_service=DeterministicEmbeddingService(),
        llm_provider=scripted,
    )

    try:
        inv = _perf_inventory()
        await app1.state.repository_store.save_inventory(inv)
        await app1.state.indexing_service.index_repository("repo-perf")
        await app1.state.code_intelligence_service.analyze_persisted_repository("repo-perf")

        transport1 = ASGITransport(app=app1)
        async with AsyncClient(transport=transport1, base_url="http://testserver") as client:
            # 1. Verify Redis unavailability is reported gracefully on /ready without crashing API
            ready = await client.get("/api/v1/health/ready")
            assert ready.status_code == status.HTTP_200_OK
            assert ready.json()["checks"]["database"]["status"] == "ok"
            assert ready.json()["checks"]["redis"]["status"] == "unavailable"

            # 2. Concurrent semantic searches (6 parallel queries)
            t0 = time.perf_counter()
            search_tasks = [
                client.post(
                    "/api/v1/repositories/repo-perf/search",
                    json={"query": f"api_handler query {i}", "top_k": 3},
                )
                for i in range(6)
            ]
            search_resps = await asyncio.gather(*search_tasks)
            search_elapsed = time.perf_counter() - t0
            assert all(r.status_code == status.HTTP_200_OK for r in search_resps)
            assert search_elapsed < 10.0

            # 3. Concurrent chat requests (5 parallel)
            chat_tasks = [
                client.post(
                    "/api/v1/repositories/repo-perf/chat",
                    json={"question": f"Explain handler {i}"},
                )
                for i in range(5)
            ]
            chat_resps = await asyncio.gather(*chat_tasks)
            assert all(r.status_code == status.HTTP_200_OK for r in chat_resps)

            # 4. Concurrent code reviews (3 parallel, bounded by max_concurrent_reviews=2)
            review_tasks = [
                client.post(
                    "/api/v1/repositories/repo-perf/review",
                    json={"scope": "security_only", "ai_assisted": False},
                )
                for _ in range(3)
            ]
            review_resps = await asyncio.gather(*review_tasks)
            assert all(r.status_code == status.HTTP_200_OK for r in review_resps)
            assert all(r.json()["counts"]["rule_based_count"] >= 1 for r in review_resps)

            # 5. Investigation + Groq timeout handling
            inv_ok_resp = await client.post(
                "/api/v1/repositories/repo-perf/investigate",
                json={"question": "What does api_handler do?"},
            )
            assert inv_ok_resp.status_code == status.HTTP_200_OK

            inv_err_resp = await client.post(
                "/api/v1/repositories/repo-perf/investigate",
                json={"question": "Trigger timeout"},
            )
            # Falls back or surfaces structured AppError safely without 500 crash
            assert inv_err_resp.status_code in {status.HTTP_200_OK, status.HTTP_504_GATEWAY_TIMEOUT}
    finally:
        await app1.state.job_manager.shutdown()
        await app1.state.rate_limiter.close()
        app1.state.repository_store.dispose()

    # 6. Simulate full backend restart & verify ChromaDB + SQLite + Review history persist
    app2 = create_app(
        settings=settings,
        embedding_service=DeterministicEmbeddingService(),
        llm_provider=ScriptedInvestigationLLM(responses=[]),
    )
    try:
        transport2 = ASGITransport(app=app2)
        async with AsyncClient(transport=transport2, base_url="http://testserver") as client2:
            persisted_search = await client2.post(
                "/api/v1/repositories/repo-perf/search",
                json={"query": "run_query", "top_k": 2},
            )
            assert persisted_search.status_code == status.HTTP_200_OK
            assert persisted_search.json()["total_results"] >= 1

            persisted_reviews = await client2.get("/api/v1/repositories/repo-perf/reviews")
            assert persisted_reviews.status_code == status.HTTP_200_OK
            assert persisted_reviews.json()["total"] == 3
    finally:
        await app2.state.job_manager.shutdown()
        await app2.state.rate_limiter.close()
        app2.state.repository_store.dispose()
