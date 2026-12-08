"""Tests for SentenceTransformerEmbeddingService (unit + optional real-model integration)."""

import math
import os
import sys
from types import ModuleType

import numpy as np
import pytest

from app.core.exceptions import AppError
from app.rag.embedding_service import SentenceTransformerEmbeddingService


class _FakeSentenceTransformer:
    init_calls: int = 0
    should_fail_load: bool = False
    should_fail_encode: bool = False
    reported_dim: int = 4

    def __init__(self, model_name: str) -> None:
        if _FakeSentenceTransformer.should_fail_load:
            raise RuntimeError("Simulated model load error")
        _FakeSentenceTransformer.init_calls += 1
        self.model_name = model_name

    def get_sentence_embedding_dimension(self) -> int:
        return _FakeSentenceTransformer.reported_dim

    def encode_document(
        self,
        texts: list[str],
        *,
        batch_size: int = 32,
        normalize_embeddings: bool = True,
        show_progress_bar: bool = False,
    ) -> np.ndarray:
        if _FakeSentenceTransformer.should_fail_encode:
            raise RuntimeError("Simulated encode failure")
        rows = []
        for idx, _ in enumerate(texts):
            vec = np.array([1.0, float(idx + 1), 0.0, 0.0], dtype=np.float32)
            if normalize_embeddings:
                vec = vec / np.linalg.norm(vec)
            rows.append(vec)
        return np.vstack(rows)

    def encode_query(
        self,
        texts: list[str],
        *,
        batch_size: int = 1,
        normalize_embeddings: bool = True,
        show_progress_bar: bool = False,
    ) -> np.ndarray:
        return self.encode_document(
            texts,
            batch_size=batch_size,
            normalize_embeddings=normalize_embeddings,
            show_progress_bar=show_progress_bar,
        )


def _install_fake_sentence_transformers(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeSentenceTransformer.init_calls = 0
    _FakeSentenceTransformer.should_fail_load = False
    _FakeSentenceTransformer.should_fail_encode = False
    _FakeSentenceTransformer.reported_dim = 4
    fake_mod = ModuleType("sentence_transformers")
    fake_mod.SentenceTransformer = _FakeSentenceTransformer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_mod)


async def test_lazy_loading_batching_and_dimension_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Model loads lazily once, encodes batches, and validates output dimensions."""
    _install_fake_sentence_transformers(monkeypatch)

    svc = SentenceTransformerEmbeddingService(
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        batch_size=2,
        expected_dimension=4,
    )
    assert svc.is_loaded is False

    docs = ["def a(): pass", "def b(): pass", "def c(): pass"]
    vectors = await svc.embed_documents(docs)
    assert svc.is_loaded is True
    assert _FakeSentenceTransformer.init_calls == 1
    assert len(vectors) == 3
    assert all(len(v) == 4 for v in vectors)

    # Reusing the service must not reload the model
    query_vec = await svc.embed_query("find function a")
    assert len(query_vec) == 4
    assert _FakeSentenceTransformer.init_calls == 1
    norm = math.sqrt(sum(x * x for x in query_vec))
    assert math.isclose(norm, 1.0, rel_tol=1e-4)


async def test_invalid_and_empty_inputs_are_handled_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty list returns [], while blank documents or queries raise 422 AppError."""
    _install_fake_sentence_transformers(monkeypatch)
    svc = SentenceTransformerEmbeddingService(expected_dimension=4)

    assert await svc.embed_documents([]) == []

    with pytest.raises(AppError) as doc_exc:
        await svc.embed_documents(["valid", "   "])
    assert doc_exc.value.error_code == "invalid_embedding_input"
    assert doc_exc.value.status_code == 422

    with pytest.raises(AppError) as query_exc:
        await svc.embed_query("   ")
    assert query_exc.value.error_code == "invalid_embedding_input"
    assert query_exc.value.status_code == 422


async def test_dimension_mismatch_and_model_errors_raise_app_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Model load failures, encode errors, and dimension mismatches raise structured AppErrors."""
    _install_fake_sentence_transformers(monkeypatch)
    _FakeSentenceTransformer.reported_dim = 8

    svc_mismatch = SentenceTransformerEmbeddingService(expected_dimension=4)
    with pytest.raises(AppError) as dim_exc:
        await svc_mismatch.get_dimension()
    assert dim_exc.value.error_code == "embedding_dimension_mismatch"

    _FakeSentenceTransformer.reported_dim = 4
    _FakeSentenceTransformer.should_fail_load = True
    svc_load_fail = SentenceTransformerEmbeddingService(expected_dimension=4)
    with pytest.raises(AppError) as load_exc:
        await svc_load_fail.get_dimension()
    assert load_exc.value.error_code == "embedding_model_load_failed"

    _FakeSentenceTransformer.should_fail_load = False
    _FakeSentenceTransformer.should_fail_encode = True
    svc_encode_fail = SentenceTransformerEmbeddingService(expected_dimension=4)
    with pytest.raises(AppError) as enc_exc:
        await svc_encode_fail.embed_documents(["def foo(): pass"])
    assert enc_exc.value.error_code == "embedding_generation_failed"


@pytest.mark.skipif(
    os.getenv("RUN_REAL_EMBEDDING_TEST") != "1",
    reason="Set RUN_REAL_EMBEDDING_TEST=1 to run live HuggingFace model integration test.",
)
async def test_real_sentence_transformer_all_minilm_l6_v2_integration() -> None:
    """Verify actual sentence-transformers/all-MiniLM-L6-v2 produces 384d normalized vectors."""
    svc = SentenceTransformerEmbeddingService(
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        expected_dimension=384,
        normalize_embeddings=True,
    )
    dim = await svc.get_dimension()
    assert dim == 384

    docs = [
        "def authenticate_user(username: str, password: str) -> bool: return verify_password(password)",
        "def calculate_triangle_area(base: float, height: float) -> float: return 0.5 * base * height",
    ]
    doc_vecs = await svc.embed_documents(docs)
    query_vec = await svc.embed_query("Where is user authentication implemented?")

    assert len(doc_vecs) == 2
    assert len(query_vec) == 384

    auth_sim = sum(a * b for a, b in zip(query_vec, doc_vecs[0], strict=True))
    math_sim = sum(a * b for a, b in zip(query_vec, doc_vecs[1], strict=True))
    assert auth_sim > math_sim
