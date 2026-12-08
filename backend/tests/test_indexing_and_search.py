"""Tests for IndexingService, RetrievalService, search API, and restart persistence."""

from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from fastapi import status
from httpx import ASGITransport, AsyncClient
import pytest

from app.core.config import Settings
from app.core.exceptions import AppError
from app.main import create_app
from app.rag.indexing_service import IndexingService
from app.rag.vector_store import ChromaVectorStore
from app.schemas.ingestion import (
    CodeChunk,
    FileClassification,
    FileMetadata,
    ParsingStatus,
    RepositoryInventoryResponse,
    RepositoryMetadata,
)
from app.schemas.rag import IndexingStatus
from app.services.repository_store import SQLAlchemyRepositoryStore
from tests.conftest import DeterministicEmbeddingService


def _build_inventory(repo_id: str, chunks: list[CodeChunk], url: str) -> RepositoryInventoryResponse:
    return RepositoryInventoryResponse(
        metadata=RepositoryMetadata(
            repository_id=repo_id,
            repository_name=repo_id,
            owner="acme",
            repository_url=url,
            default_branch="main",
            commit_sha="c" * 40,
            total_scanned_files=1,
            supported_source_files=1,
            unsupported_files=0,
            skipped_files=0,
            language_distribution={"python": 1} if chunks else {},
            total_extracted_symbols=len(chunks),
            parsing_errors_count=0,
            ingestion_status="completed",
            ingested_at=datetime.now(timezone.utc),
        ),
        files=[
            FileMetadata(
                relative_path="src/auth.py",
                size_bytes=200,
                language="python",
                classification=FileClassification.SUPPORTED,
                parsing_status=ParsingStatus.PARSED,
                line_count=20,
            )
        ]
        if chunks
        else [],
        chunks=chunks,
        parsing_errors=[],
    )


async def test_indexing_handles_empty_duplicate_reindex_and_partial_failure(
    test_settings: Settings,
) -> None:
    """IndexingService should handle empty repos, skip duplicates, re-index, and roll back partial failures."""
    store = SQLAlchemyRepositoryStore(test_settings.database_url)
    store.initialize()
    vector_store = ChromaVectorStore(test_settings.chroma_persist_directory)
    embedder = DeterministicEmbeddingService()
    indexing = IndexingService(test_settings, store, embedder, vector_store)

    try:
        # 1. Empty repository
        empty_inv = _build_inventory("empty-repo", [], "https://github.com/acme/empty")
        await store.save_inventory(empty_inv)
        empty_meta = await indexing.index_repository("empty-repo")
        assert empty_meta.indexing_status == IndexingStatus.INDEXED
        assert empty_meta.indexed_chunks_count == 0

        # 2. Normal multi-batch indexing (batch_size=4, 6 chunks)
        chunks = [
            CodeChunk(
                chunk_id=f"c_{i}",
                repository_id="main-repo",
                relative_path="src/auth.py",
                language="python",
                symbol_name=f"auth_helper_{i}",
                symbol_type="function",
                start_line=i * 5 + 1,
                end_line=i * 5 + 4,
                source_code=f"def auth_helper_{i}(user):\n    return True\n",
            )
            for i in range(6)
        ]
        await store.save_inventory(
            _build_inventory("main-repo", chunks, "https://github.com/acme/main")
        )
        indexed_meta = await indexing.index_repository("main-repo")
        assert indexed_meta.indexing_status == IndexingStatus.INDEXED
        assert indexed_meta.indexed_chunks_count == 6

        # 3. Duplicate indexing call skips re-work cleanly
        second_meta = await indexing.index_repository("main-repo", force_reindex=False)
        assert second_meta.indexed_chunks_count == 6

        # 4. Partial failure on second batch rolls back index and marks FAILED
        class FailingSecondBatchEmbedder(DeterministicEmbeddingService):
            def __init__(self) -> None:
                super().__init__()
                self.calls = 0

            async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
                self.calls += 1
                if self.calls == 2:
                    raise AppError("Simulated batch 2 failure", status_code=500, error_code="batch_fail")
                return await super().embed_documents(texts)

        failing_indexing = IndexingService(
            test_settings, store, FailingSecondBatchEmbedder(), vector_store
        )
        with pytest.raises(AppError, match="Simulated batch 2 failure"):
            await failing_indexing.index_repository("main-repo", force_reindex=True)

        failed_status = await indexing.get_indexing_status("main-repo")
        assert failed_status.indexing_status == IndexingStatus.FAILED
        assert failed_status.indexed_chunks_count == 0
        assert (await vector_store.get_collection_info("main-repo")).exists is False

        # 5. Re-index recovers cleanly
        recovered = await indexing.index_repository("main-repo", force_reindex=True)
        assert recovered.indexing_status == IndexingStatus.INDEXED
        assert recovered.indexed_chunks_count == 6
    finally:
        store.dispose()


async def test_semantic_search_api_ranking_filtering_isolation_and_restart_persistence(
    tmp_path: Path,
) -> None:
    """Search API should rank relevant code, filter by language, isolate repos, and survive restarts."""
    db_path = tmp_path / "persist.db"
    chroma_dir = tmp_path / "chroma"
    settings = Settings(
        _env_file=None,
        log_level="WARNING",
        database_url=f"sqlite:///{db_path.as_posix()}",
        chroma_persist_directory=str(chroma_dir),
        embedding_model="test-deterministic-embedder",
        embedding_expected_dimension=16,
        search_max_top_k=10,
    )
    embedder = DeterministicEmbeddingService()

    # Boot app instance #1, save & index two repositories
    app_1 = create_app(settings=settings, embedding_service=embedder)
    try:
        repo_1_chunks = [
            CodeChunk(
                chunk_id="r1_auth",
                repository_id="repo-1",
                relative_path="src/auth.py",
                language="python",
                symbol_name="authenticate_user",
                symbol_type="function",
                start_line=10,
                end_line=22,
                source_code="def authenticate_user(username, password):\n    return verify_token(username)\n",
            ),
            CodeChunk(
                chunk_id="r1_ui",
                repository_id="repo-1",
                relative_path="src/Button.tsx",
                language="typescript",
                symbol_name="SubmitButton",
                symbol_type="function",
                start_line=4,
                end_line=12,
                source_code="export function SubmitButton() { return '<button />'; }\n",
            ),
        ]
        repo_2_chunks = [
            CodeChunk(
                chunk_id="r2_auth",
                repository_id="repo-2",
                relative_path="other/auth.py",
                language="python",
                symbol_name="unrelated_repo_auth",
                symbol_type="function",
                start_line=1,
                end_line=5,
                source_code="def unrelated_repo_auth(): return False\n",
            ),
        ]
        await app_1.state.repository_store.save_inventory(
            _build_inventory("repo-1", repo_1_chunks, "https://github.com/acme/repo1")
        )
        await app_1.state.repository_store.save_inventory(
            _build_inventory("repo-2", repo_2_chunks, "https://github.com/acme/repo2")
        )
        await app_1.state.indexing_service.index_repository("repo-1")
        await app_1.state.indexing_service.index_repository("repo-2")
    finally:
        app_1.state.repository_store.dispose()

    # Boot fresh app instance #2 on same SQLite + ChromaDB storage (simulating backend restart)
    app_2 = create_app(settings=settings, embedding_service=embedder)
    try:
        transport = ASGITransport(app=app_2)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            list_resp = await client.get("/api/v1/repositories")
            assert list_resp.status_code == status.HTTP_200_OK
            assert len(list_resp.json()) == 2

            status_resp = await client.get("/api/v1/repositories/repo-1/indexing-status")
            assert status_resp.status_code == status.HTTP_200_OK
            assert status_resp.json()["indexing_status"] == "indexed"
            assert status_resp.json()["indexed_chunks_count"] == 2

            # Search with python query
            search_resp = await client.post(
                "/api/v1/repositories/repo-1/search",
                json={"query": "authenticate_user password verify_token", "top_k": 5},
            )
            assert search_resp.status_code == status.HTTP_200_OK
            payload = search_resp.json()
            assert payload["score_metric"] == "cosine_similarity"
            assert payload["total_results"] == 2
            assert payload["results"][0]["chunk_id"] == "r1_auth"
            assert payload["results"][0]["start_line"] == 10
            assert payload["results"][0]["end_line"] == 22
            assert "verify_token" in payload["results"][0]["source_code"]
            # Repository isolation: repo-2 chunk never appears
            assert all(r["chunk_id"] != "r2_auth" for r in payload["results"])

            # Language filter
            ts_resp = await client.post(
                "/api/v1/repositories/repo-1/search",
                json={"query": "button", "top_k": 5, "language": "typescript"},
            )
            assert ts_resp.status_code == status.HTTP_200_OK
            assert [r["chunk_id"] for r in ts_resp.json()["results"]] == ["r1_ui"]

            # Unmatched language returns empty results gracefully
            java_resp = await client.post(
                "/api/v1/repositories/repo-1/search",
                json={"query": "authenticate_user", "top_k": 5, "language": "java"},
            )
            assert java_resp.status_code == status.HTTP_200_OK
            assert java_resp.json()["total_results"] == 0
            assert java_resp.json()["results"] == []

            # top_k exceeding configured search_max_top_k (10) rejected
            bad_topk = await client.post(
                "/api/v1/repositories/repo-1/search",
                json={"query": "auth", "top_k": 50},
            )
            assert bad_topk.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

            # Unknown repository returns 404
            missing_resp = await client.post(
                "/api/v1/repositories/nonexistent/search",
                json={"query": "auth", "top_k": 5},
            )
            assert missing_resp.status_code == status.HTTP_404_NOT_FOUND
    finally:
        app_2.state.repository_store.dispose()
