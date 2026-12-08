"""Shared Pytest fixtures for RepoSage AI backend tests."""

from collections.abc import AsyncIterator, Sequence
import hashlib
import json
import math
from pathlib import Path

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from app.core.config import Settings
from app.main import create_app
from app.rag.llm_provider import LLMCompletionResult, LLMMessage


class DeterministicEmbeddingService:
    """Fast deterministic embedding provider for offline unit and API tests."""

    def __init__(
        self,
        model_name: str = "test-deterministic-embedder",
        dimension: int = 16,
        batch_size: int = 4,
    ) -> None:
        self._model_name = model_name
        self._dimension = dimension
        self._batch_size = batch_size

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def batch_size(self) -> int:
        return self._batch_size

    async def get_dimension(self) -> int:
        return self._dimension

    def _embed_text(self, text: str) -> list[float]:
        vec = [0.0] * self._dimension
        tokens = [tok.strip("()[]{}:.,\"'`").lower() for tok in text.split()]
        for token in tokens:
            if not token:
                continue
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            bucket = digest[0] % self._dimension
            sign = 1.0 if (digest[1] % 2 == 0) else -1.0
            vec[bucket] += sign

        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            vec[0] = 1.0
            return vec
        return [v / norm for v in vec]

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_text(t) for t in texts]

    async def embed_query(self, query: str) -> list[float]:
        return self._embed_text(query)


class FakeLLMProvider:
    """Deterministic offline LLM provider for testing grounded RAG Q&A."""

    def __init__(
        self,
        model_name: str = "test-groq-llama",
        response_payload: dict | None = None,
    ) -> None:
        self._model_name = model_name
        self.response_payload = response_payload
        self.calls: list[list[LLMMessage]] = []
        self.closed = False

    @property
    def model_name(self) -> str:
        return self._model_name

    async def generate(
        self,
        *,
        messages: Sequence[LLMMessage],
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMCompletionResult:
        self.calls.append(list(messages))
        payload = self.response_payload or {
            "answer": "Authentication is implemented in authenticate_user [1].",
            "cited_ids": ["1"],
            "insufficient_context": False,
        }
        return LLMCompletionResult(
            content=json.dumps(payload),
            model=self._model_name,
            usage={"prompt_tokens": 120, "completion_tokens": 25, "total_tokens": 145},
            finish_reason="stop",
        )

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Provide isolated test settings backed by temporary SQLite and Chroma directories."""
    db_path = tmp_path / "test_reposage.db"
    chroma_dir = tmp_path / "test_chroma"
    return Settings(
        _env_file=None,
        app_name="RepoSage AI Test",
        app_env="testing",
        app_version="0.1.0",
        api_v1_prefix="/api/v1",
        log_level="WARNING",
        cors_origins=["http://localhost:5173"],
        database_url=f"sqlite:///{db_path.as_posix()}",
        chroma_persist_directory=str(chroma_dir),
        embedding_model="test-deterministic-embedder",
        embedding_expected_dimension=16,
        embedding_batch_size=4,
        vector_insert_batch_size=4,
    )


@pytest.fixture
def test_embedding_service() -> DeterministicEmbeddingService:
    """Provide deterministic offline embedding service for API tests."""
    return DeterministicEmbeddingService()


@pytest.fixture
def test_llm_provider() -> FakeLLMProvider:
    """Provide deterministic offline LLM provider for API tests."""
    return FakeLLMProvider()


@pytest.fixture
def test_app(
    test_settings: Settings,
    test_embedding_service: DeterministicEmbeddingService,
    test_llm_provider: FakeLLMProvider,
) -> FastAPI:
    """Create a fresh FastAPI application configured for testing."""
    app = create_app(
        settings=test_settings,
        embedding_service=test_embedding_service,
        llm_provider=test_llm_provider,
    )
    yield app  # type: ignore[misc]
    app.state.repository_store.dispose()


@pytest.fixture
async def async_client(test_app: FastAPI) -> AsyncIterator[AsyncClient]:
    """Provide an HTTPX AsyncClient wired directly to the ASGI app."""
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    await test_app.state.job_manager.shutdown()
