"""FastAPI application entrypoint and factory for RepoSage AI."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import time

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.agents.investigation_service import InvestigationService
from app.api.v1.router import api_router
from app.code_intelligence.intelligence_service import CodeIntelligenceService
from app.code_review.review_service import CodeReviewService
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.observability import MetricsRegistry, ObservabilityMiddleware
from app.core.security import (
    RateLimitMiddleware,
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
    SlidingWindowRateLimiter,
    UsageQuotaService,
)
from app.ingestion.ingestion_service import IngestionService
from app.rag.embedding_service import (
    EmbeddingProviderProtocol,
    SentenceTransformerEmbeddingService,
)
from app.rag.indexing_service import IndexingService
from app.rag.llm_provider import GroqLLMProvider, LLMProviderProtocol
from app.rag.qa_service import QAService
from app.rag.retrieval_service import RetrievalService
from app.rag.vector_store import ChromaVectorStore
from app.schemas.health import HealthResponse, RootResponse
from app.services.auth_service import AuthService
from app.services.durable_job_store import (
    RedisQueueBroker,
    SQLAlchemyDurableJobStore,
)
from app.services.graph_store import SQLAlchemyGraphStore
from app.services.health_service import build_health_response, build_root_response
from app.services.repository_store import SQLAlchemyRepositoryStore
from app.services.review_store import SQLAlchemyReviewStore
from app.worker import DurableJobWorker

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage application startup and graceful shutdown lifecycle."""
    settings: Settings = app.state.settings
    app.state.started_at = time.monotonic()
    logger.info(
        "Starting %s v%s in '%s' environment (auth_required=%s, job_mode=%s)",
        settings.app_name,
        settings.app_version,
        settings.app_env,
        settings.auth_required,
        settings.job_execution_mode,
    )
    yield
    if getattr(app.state, "inline_worker", None) is not None:
        app.state.inline_worker.request_shutdown()
    await app.state.job_manager.shutdown()
    await app.state.rate_limiter.close()
    await app.state.llm_provider.close()
    app.state.repository_store.dispose()
    logger.info("Shutting down %s", settings.app_name)


def create_app(
    settings: Settings | None = None,
    *,
    embedding_service: EmbeddingProviderProtocol | None = None,
    llm_provider: LLMProviderProtocol | None = None,
) -> FastAPI:
    """Construct and configure the production-ready FastAPI application instance."""
    resolved_settings = settings or get_settings()
    configure_logging(
        resolved_settings.log_level, log_format=resolved_settings.log_format
    )

    docs_url = "/docs" if resolved_settings.app_env.lower() != "production" else None
    redoc_url = "/redoc" if resolved_settings.app_env.lower() != "production" else None

    application = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        description="AI-powered GitHub Repository Intelligence Platform",
        docs_url=docs_url,
        redoc_url=redoc_url,
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.state.started_at = time.monotonic()
    application.state.metrics = MetricsRegistry()

    repository_store = SQLAlchemyRepositoryStore(
        resolved_settings.database_url,
        pool_size=resolved_settings.db_pool_size,
        max_overflow=resolved_settings.db_max_overflow,
        pool_timeout=resolved_settings.db_pool_timeout,
        pool_recycle=resolved_settings.db_pool_recycle,
    )
    repository_store.initialize()

    resolved_embedding_service: EmbeddingProviderProtocol = (
        embedding_service
        or SentenceTransformerEmbeddingService(
            model_name=resolved_settings.embedding_model,
            batch_size=resolved_settings.embedding_batch_size,
            normalize_embeddings=resolved_settings.embedding_normalize,
            expected_dimension=resolved_settings.embedding_expected_dimension,
        )
    )
    vector_store = ChromaVectorStore(resolved_settings.chroma_persist_directory)
    indexing_service = IndexingService(
        settings=resolved_settings,
        repository_store=repository_store,
        embedding_service=resolved_embedding_service,
        vector_store=vector_store,
    )
    retrieval_service = RetrievalService(
        settings=resolved_settings,
        repository_store=repository_store,
        embedding_service=resolved_embedding_service,
        vector_store=vector_store,
    )
    resolved_llm_provider: LLMProviderProtocol = llm_provider or GroqLLMProvider(
        api_key=resolved_settings.groq_api_key,
        model_name=resolved_settings.groq_model,
        temperature=resolved_settings.groq_temperature,
        max_output_tokens=resolved_settings.groq_max_output_tokens,
        timeout_seconds=resolved_settings.groq_timeout_seconds,
    )
    qa_service = QAService(
        settings=resolved_settings,
        retrieval_service=retrieval_service,
        llm_provider=resolved_llm_provider,
    )
    graph_store = SQLAlchemyGraphStore(repository_store.session_factory)
    review_store = SQLAlchemyReviewStore(repository_store.session_factory)
    code_intelligence_service = CodeIntelligenceService(
        settings=resolved_settings,
        repository_store=repository_store,
        graph_store=graph_store,
        llm_provider=resolved_llm_provider,
    )
    investigation_service = InvestigationService(
        settings=resolved_settings,
        repository_store=repository_store,
        retrieval_service=retrieval_service,
        llm_provider=resolved_llm_provider,
        code_intelligence_service=code_intelligence_service,
    )
    code_review_service = CodeReviewService(
        settings=resolved_settings,
        repository_store=repository_store,
        graph_store=graph_store,
        review_store=review_store,
        code_intelligence_service=code_intelligence_service,
        llm_provider=resolved_llm_provider,
    )

    redis_broker = RedisQueueBroker(resolved_settings.redis_url)
    job_manager = SQLAlchemyDurableJobStore(
        repository_store.session_factory,
        repository_store=repository_store,
        redis_broker=redis_broker,
        default_max_retries=resolved_settings.job_default_max_retries,
        retry_backoff_seconds=resolved_settings.job_retry_backoff_seconds,
    )
    ingestion_service = IngestionService(
        settings=resolved_settings,
        job_manager=job_manager,
        repository_store=repository_store,
        indexing_service=indexing_service,
        code_intelligence_service=code_intelligence_service,
    )
    auth_service = AuthService(
        settings=resolved_settings,
        session_factory=repository_store.session_factory,
    )
    quota_service = UsageQuotaService(
        settings=resolved_settings,
        session_factory=repository_store.session_factory,
    )
    rate_limiter = SlidingWindowRateLimiter(
        enabled=resolved_settings.rate_limit_enabled,
        requests_per_minute=resolved_settings.rate_limit_requests_per_minute,
        redis_url=resolved_settings.redis_url,
    )
    inline_worker = DurableJobWorker(
        settings=resolved_settings,
        job_store=job_manager,
        ingestion_service=ingestion_service,
        indexing_service=indexing_service,
        code_intelligence_service=code_intelligence_service,
        investigation_service=investigation_service,
        code_review_service=code_review_service,
        redis_broker=redis_broker,
    )

    application.state.repository_store = repository_store
    application.state.graph_store = graph_store
    application.state.review_store = review_store
    application.state.code_intelligence_service = code_intelligence_service
    application.state.code_review_service = code_review_service
    application.state.embedding_service = resolved_embedding_service
    application.state.vector_store = vector_store
    application.state.indexing_service = indexing_service
    application.state.retrieval_service = retrieval_service
    application.state.llm_provider = resolved_llm_provider
    application.state.qa_service = qa_service
    application.state.investigation_service = investigation_service
    application.state.redis_broker = redis_broker
    application.state.job_manager = job_manager
    application.state.ingestion_service = ingestion_service
    application.state.auth_service = auth_service
    application.state.quota_service = quota_service
    application.state.rate_limiter = rate_limiter
    application.state.inline_worker = inline_worker

    # Middleware execution order is outermost-first when added last -> add inner layers first
    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept", "X-Request-ID"],
    )
    application.add_middleware(
        RequestSizeLimitMiddleware,
        max_body_bytes=resolved_settings.max_request_body_bytes,
    )
    application.add_middleware(RateLimitMiddleware)
    application.add_middleware(SecurityHeadersMiddleware)
    if resolved_settings.trusted_hosts and resolved_settings.trusted_hosts != ["*"]:
        application.add_middleware(
            TrustedHostMiddleware,
            allowed_hosts=resolved_settings.trusted_hosts,
        )
    application.add_middleware(ObservabilityMiddleware)

    register_exception_handlers(application)

    @application.get(
        "/",
        response_model=RootResponse,
        tags=["Root"],
        summary="Root service metadata",
    )
    async def read_root(request: Request) -> RootResponse:
        """Return basic service metadata and navigation links."""
        return build_root_response(
            settings=request.app.state.settings,
            docs_url=request.app.docs_url,
        )

    @application.get(
        "/health",
        response_model=HealthResponse,
        tags=["Health"],
        summary="Root health check",
    )
    async def root_health_check(request: Request) -> HealthResponse:
        """Expose liveness health check at the root path as well as versioned API."""
        return build_health_response(
            settings=request.app.state.settings,
            started_at=request.app.state.started_at,
        )

    if resolved_settings.metrics_enabled:
        @application.get(
            "/metrics",
            tags=["Observability"],
            summary="Prometheus metrics exposition",
            response_class=PlainTextResponse,
        )
        async def prometheus_metrics(request: Request) -> PlainTextResponse:
            return PlainTextResponse(
                content=request.app.state.metrics.render_prometheus_text(),
                media_type="text/plain; version=0.0.4; charset=utf-8",
            )

    application.include_router(api_router, prefix=resolved_settings.api_v1_prefix)
    return application


app = create_app()
