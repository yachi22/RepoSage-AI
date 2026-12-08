"""Tests for persistent ChromaVectorStore operations and repository isolation."""

from pathlib import Path

import pytest

from app.core.exceptions import AppError
from app.rag.vector_store import ChromaVectorStore
from app.schemas.ingestion import CodeChunk


def _chunk(repo_id: str, chunk_id: str, lang: str, name: str) -> CodeChunk:
    return CodeChunk(
        chunk_id=chunk_id,
        repository_id=repo_id,
        relative_path=f"src/{name}.{ 'py' if lang == 'python' else 'ts'}",
        language=lang,
        symbol_name=name,
        symbol_type="function",
        start_line=1,
        end_line=5,
        source_code=f"def {name}(): pass",
        parent_symbol=None,
    )


async def test_vector_store_crud_isolation_dedup_and_persistence(tmp_path: Path) -> None:
    """ChromaVectorStore should isolate repos, prevent duplicates, filter by language, and persist."""
    chroma_dir = str(tmp_path / "chroma")
    store_1 = ChromaVectorStore(chroma_dir)

    repo_a_chunks = [
        _chunk("repo-a", "c1", "python", "authenticate_user"),
        _chunk("repo-a", "c2", "typescript", "renderHeader"),
    ]
    repo_a_vecs = [
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
    ]

    repo_b_chunks = [_chunk("repo-b", "b1", "python", "billing_sync")]
    repo_b_vecs = [[1.0, 0.0, 0.0]]

    inserted = await store_1.upsert_chunks(
        "repo-a",
        repo_a_chunks,
        repo_a_vecs,
        embedding_model="test-model",
        embedding_dimension=3,
        batch_size=1,
    )
    assert inserted == 2

    # Repeated upsert with identical chunk IDs must not create duplicates
    await store_1.upsert_chunks(
        "repo-a",
        repo_a_chunks,
        repo_a_vecs,
        embedding_model="test-model",
        embedding_dimension=3,
    )
    info_a = await store_1.get_collection_info("repo-a")
    assert info_a.exists is True
    assert info_a.count == 2

    await store_1.upsert_chunks(
        "repo-b",
        repo_b_chunks,
        repo_b_vecs,
        embedding_model="test-model",
        embedding_dimension=3,
    )

    # Simulate service restart using a new ChromaVectorStore on the same directory
    store_2 = ChromaVectorStore(chroma_dir)
    hits_a = await store_2.query_similar("repo-a", [1.0, 0.0, 0.0], top_k=5)
    assert [h.chunk_id for h in hits_a] == ["c1", "c2"]
    assert hits_a[0].similarity_score > hits_a[1].similarity_score
    assert all(h.metadata["repository_id"] == "repo-a" for h in hits_a)

    # Language filter
    py_hits = await store_2.query_similar(
        "repo-a", [0.0, 1.0, 0.0], top_k=5, language="python"
    )
    assert [h.chunk_id for h in py_hits] == ["c1"]

    # Deleting repo-a leaves repo-b intact
    await store_2.delete_repository_index("repo-a")
    assert (await store_2.get_collection_info("repo-a")).exists is False
    assert (await store_2.get_collection_info("repo-b")).count == 1


async def test_vector_store_blocks_silent_embedding_model_change(tmp_path: Path) -> None:
    """Upserting with a different embedding model into an existing collection must fail with 409."""
    store = ChromaVectorStore(str(tmp_path / "chroma"))
    await store.upsert_chunks(
        "repo-1",
        [_chunk("repo-1", "c1", "python", "foo")],
        [[1.0, 0.0, 0.0]],
        embedding_model="model-v1",
        embedding_dimension=3,
    )

    with pytest.raises(AppError) as exc_info:
        await store.upsert_chunks(
            "repo-1",
            [_chunk("repo-1", "c2", "python", "bar")],
            [[0.0, 1.0, 0.0]],
            embedding_model="model-v2",
            embedding_dimension=3,
        )
    assert exc_info.value.error_code == "embedding_model_mismatch"
    assert exc_info.value.status_code == 409
