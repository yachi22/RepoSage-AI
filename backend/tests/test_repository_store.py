"""Tests for SQLAlchemy persistent repository and chunk storage."""

from datetime import datetime, timezone
from pathlib import Path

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


def _make_sample_inventory(repo_id: str, url: str = "https://github.com/psf/requests") -> RepositoryInventoryResponse:
    return RepositoryInventoryResponse(
        metadata=RepositoryMetadata(
            repository_id=repo_id,
            repository_name="requests",
            owner="psf",
            repository_url=url,
            default_branch="main",
            commit_sha="a" * 40,
            total_scanned_files=2,
            supported_source_files=1,
            unsupported_files=1,
            skipped_files=0,
            language_distribution={"python": 1},
            total_extracted_symbols=3,
            parsing_errors_count=0,
            ingestion_status="completed",
            ingested_at=datetime.now(timezone.utc),
        ),
        files=[
            FileMetadata(
                relative_path="src/auth.py",
                size_bytes=120,
                language="python",
                classification=FileClassification.SUPPORTED,
                parsing_status=ParsingStatus.PARSED,
                line_count=10,
            ),
            FileMetadata(
                relative_path="README.md",
                size_bytes=30,
                language=None,
                classification=FileClassification.UNSUPPORTED,
                parsing_status=ParsingStatus.NOT_APPLICABLE,
                line_count=2,
            ),
        ],
        chunks=[
            CodeChunk(
                chunk_id=f"{repo_id}_chunk_{idx}",
                repository_id=repo_id,
                relative_path="src/auth.py",
                language="python",
                symbol_name=f"fn_{idx}",
                symbol_type="function",
                start_line=idx * 5 + 1,
                end_line=idx * 5 + 4,
                source_code=f"def fn_{idx}():\n    return {idx}\n",
                parent_symbol=None,
            )
            for idx in range(3)
        ],
        parsing_errors=[],
    )


async def test_sqlite_store_persists_across_store_restarts(tmp_path: Path) -> None:
    """Repository metadata, files, and chunks should survive store re-instantiation."""
    db_file = tmp_path / "db" / "reposage.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    store_1 = SQLAlchemyRepositoryStore(db_url)
    store_1.initialize()
    inventory = _make_sample_inventory("repo-persist-1")
    await store_1.save_inventory(inventory)
    await store_1.update_indexing_status(
        "repo-persist-1",
        indexing_status=IndexingStatus.INDEXED,
        indexed_chunks_count=3,
        embedding_model="sentence-transformers/all-MiniLM-L6-v2",
        embedding_dimension=384,
        indexed_at=datetime.now(timezone.utc),
    )
    store_1.dispose()

    # Simulate backend restart with fresh store instance pointing at same SQLite file
    store_2 = SQLAlchemyRepositoryStore(db_url)
    store_2.initialize()
    try:
        loaded_meta = await store_2.get_repository_metadata("repo-persist-1")
        assert loaded_meta is not None
        assert loaded_meta.owner == "psf"
        assert loaded_meta.indexing_status == IndexingStatus.INDEXED
        assert loaded_meta.indexed_chunks_count == 3
        assert loaded_meta.embedding_model == "sentence-transformers/all-MiniLM-L6-v2"

        loaded_inv = await store_2.get_inventory("repo-persist-1")
        assert loaded_inv is not None
        assert len(loaded_inv.files) == 2
        assert len(loaded_inv.chunks) == 3

        assert await store_2.count_chunks("repo-persist-1") == 3
        batch_1 = await store_2.fetch_chunk_batch("repo-persist-1", offset=0, limit=2)
        batch_2 = await store_2.fetch_chunk_batch("repo-persist-1", offset=2, limit=2)
        assert [c.symbol_name for c in batch_1] == ["fn_0", "fn_1"]
        assert [c.symbol_name for c in batch_2] == ["fn_2"]

        by_ids = await store_2.get_chunks_by_ids(
            "repo-persist-1", ["repo-persist-1_chunk_1", "missing"]
        )
        assert list(by_ids.keys()) == ["repo-persist-1_chunk_1"]
        assert "def fn_1():" in by_ids["repo-persist-1_chunk_1"].source_code
    finally:
        store_2.dispose()


async def test_sqlite_store_updates_and_deletes_repository(tmp_path: Path) -> None:
    """Re-saving same URL updates cleanly and delete cascades to child tables."""
    db_file = tmp_path / "reposage.db"
    store = SQLAlchemyRepositoryStore(f"sqlite:///{db_file.as_posix()}")
    store.initialize()
    try:
        inv_v1 = _make_sample_inventory("repo-1")
        await store.save_inventory(inv_v1)
        assert await store.get_repository_id_by_url("https://github.com/psf/requests") == "repo-1"

        # Save updated inventory under same repository_id
        inv_v2 = _make_sample_inventory("repo-1")
        inv_v2.metadata.commit_sha = "b" * 40
        inv_v2.chunks = inv_v2.chunks[:1]
        inv_v2.metadata.total_extracted_symbols = 1
        await store.save_inventory(inv_v2)

        loaded = await store.get_inventory("repo-1")
        assert loaded is not None
        assert loaded.metadata.commit_sha == "b" * 40
        assert len(loaded.chunks) == 1

        repos = await store.list_repositories()
        assert len(repos) == 1

        deleted = await store.delete_repository("repo-1")
        assert deleted is True
        assert await store.get_inventory("repo-1") is None
        assert await store.count_chunks("repo-1") == 0
    finally:
        store.dispose()
