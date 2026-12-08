"""Standalone durable worker executing ingestion, indexing, analysis, investigation, and review jobs."""

import asyncio
import contextlib
import signal
from uuid import uuid4

from app.agents.investigation_service import InvestigationService
from app.code_intelligence.intelligence_service import CodeIntelligenceService
from app.code_review.review_service import CodeReviewService
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger, set_log_context
from app.ingestion.ingestion_service import IngestionService
from app.ingestion.repository_validator import validate_github_repository_url
from app.rag.embedding_service import SentenceTransformerEmbeddingService
from app.rag.indexing_service import IndexingService
from app.rag.llm_provider import GroqLLMProvider
from app.rag.retrieval_service import RetrievalService
from app.rag.vector_store import ChromaVectorStore
from app.schemas.code_review import StartReviewRequest
from app.schemas.investigation import InvestigateRepositoryRequest
from app.schemas.jobs import DurableJobResponse, DurableJobType
from app.services.durable_job_store import (
    RedisQueueBroker,
    SQLAlchemyDurableJobStore,
)
from app.services.graph_store import SQLAlchemyGraphStore
from app.services.repository_store import SQLAlchemyRepositoryStore
from app.services.review_store import SQLAlchemyReviewStore

logger = get_logger(__name__)


class DurableJobWorker:
    """Async worker loop consuming queued durable jobs with retries, heartbeats, and graceful shutdown."""

    def __init__(
        self,
        *,
        settings: Settings,
        job_store: SQLAlchemyDurableJobStore,
        ingestion_service: IngestionService,
        indexing_service: IndexingService,
        code_intelligence_service: CodeIntelligenceService,
        investigation_service: InvestigationService,
        code_review_service: CodeReviewService,
        redis_broker: RedisQueueBroker | None = None,
    ) -> None:
        self._settings = settings
        self._job_store = job_store
        self._ingestion = ingestion_service
        self._indexing = indexing_service
        self._code_intel = code_intelligence_service
        self._investigation = investigation_service
        self._review = code_review_service
        self._redis = redis_broker
        self._worker_id = f"worker-{uuid4().hex[:12]}"
        self._semaphore = asyncio.Semaphore(settings.worker_max_concurrency)
        self._stop_event = asyncio.Event()
        self._active_tasks: set[asyncio.Task[None]] = set()

    def request_shutdown(self) -> None:
        """Signal the worker loop to stop accepting new jobs and drain active jobs."""
        self._stop_event.set()

    async def execute_single_job(self, job: DurableJobResponse) -> None:
        """Execute one claimed durable job with heartbeat updates and isolated retry/failure handling."""
        token = set_log_context(job_id=job.job_id, repository_id=job.repository_id)
        payload = await self._job_store.get_job_payload(job.job_id)

        async def _heartbeat_loop() -> None:
            while not self._stop_event.is_set():
                await asyncio.sleep(self._settings.worker_heartbeat_interval_seconds)
                await self._job_store.heartbeat_job(job.job_id, self._worker_id)

        hb_task = asyncio.create_task(_heartbeat_loop())
        try:
            logger.info(
                "Worker '%s' executing job '%s' (type=%s attempt=%d/%d)",
                self._worker_id,
                job.job_id,
                job.job_type.value,
                job.attempt,
                job.max_retries + 1,
            )

            if job.job_type == DurableJobType.INGEST:
                raw_url = str(payload.get("repository_url") or job.repository_url or "")
                validated = validate_github_repository_url(raw_url)
                await self._ingestion._run_pipeline(
                    job.job_id,
                    validated,
                    owner_user_id=job.owner_user_id,
                )
            elif job.job_type == DurableJobType.INDEX:
                repo_id = str(payload.get("repository_id") or job.repository_id or "")
                force = bool(payload.get("force", True))
                meta = await self._indexing.index_repository(repo_id, force_reindex=force)
                await self._job_store.complete_job(
                    job.job_id,
                    repository_id=meta.repository_id,
                    result=meta.model_dump(mode="json"),
                )
            elif job.job_type == DurableJobType.ANALYZE:
                repo_id = str(payload.get("repository_id") or job.repository_id or "")
                res = await self._code_intel.analyze_persisted_repository(repo_id)
                await self._job_store.complete_job(
                    job.job_id,
                    repository_id=res.repository_id,
                    result=res.model_dump(mode="json"),
                )
            elif job.job_type == DurableJobType.INVESTIGATE:
                repo_id = str(payload.get("repository_id") or job.repository_id or "")
                req_data = payload.get("request") or {}
                req = InvestigateRepositoryRequest(**req_data)
                inv = await self._investigation.investigate_repository(repo_id, req)
                await self._job_store.complete_job(
                    job.job_id,
                    repository_id=inv.repository_id,
                    result=inv.model_dump(mode="json"),
                )
            elif job.job_type == DurableJobType.REVIEW:
                repo_id = str(payload.get("repository_id") or job.repository_id or "")
                req_data = payload.get("request") or {}
                req = StartReviewRequest(**req_data)
                rev = await self._review.start_review(repo_id, req)
                await self._job_store.complete_job(
                    job.job_id,
                    repository_id=rev.repository_id,
                    result=rev.model_dump(mode="json"),
                )
        except Exception as exc:
            logger.warning(
                "Worker job '%s' failed (%s): %s",
                job.job_id,
                type(exc).__name__,
                str(exc)[:200],
            )
            await self._job_store.fail_or_retry_job(
                job.job_id,
                error_details=f"{type(exc).__name__}: {str(exc)[:300]}",
                retryable=True,
            )
        finally:
            hb_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await hb_task
            from app.core.logging import reset_log_context

            reset_log_context(token)

    async def process_once(self) -> bool:
        """Recover stale locks and process up to one available job if concurrency permits."""
        await self._job_store.recover_stale_jobs(self._settings.worker_stale_lock_seconds)
        preferred_id = await self._redis.pop_job(timeout_seconds=1) if self._redis else None
        claimed = await self._job_store.claim_next_job(
            worker_id=self._worker_id,
            preferred_job_id=preferred_id,
        )
        if claimed is None and preferred_id is not None:
            claimed = await self._job_store.claim_next_job(worker_id=self._worker_id)
        if claimed is None:
            return False

        async with self._semaphore:
            await self.execute_single_job(claimed)
        return True

    async def run_forever(self) -> None:
        """Run worker polling loop until stop_event is set, then drain active jobs."""
        logger.info("Starting RepoSage durable worker '%s'", self._worker_id)
        recovered = await self._job_store.recover_stale_jobs(
            self._settings.worker_stale_lock_seconds
        )
        if recovered:
            logger.warning("Recovered %d stale worker job(s) on startup", recovered)

        while not self._stop_event.is_set():
            preferred_id = await self._redis.pop_job(timeout_seconds=1) if self._redis else None
            claimed = await self._job_store.claim_next_job(
                worker_id=self._worker_id,
                preferred_job_id=preferred_id,
            )
            if claimed is None and preferred_id is not None:
                claimed = await self._job_store.claim_next_job(worker_id=self._worker_id)

            if claimed is None:
                await asyncio.sleep(self._settings.worker_poll_interval_seconds)
                continue

            await self._semaphore.acquire()

            async def _runner(j: DurableJobResponse) -> None:
                try:
                    await self.execute_single_job(j)
                finally:
                    self._semaphore.release()

            t = asyncio.create_task(_runner(claimed))
            self._active_tasks.add(t)
            t.add_done_callback(self._active_tasks.discard)

        if self._active_tasks:
            logger.info("Draining %d active worker task(s)...", len(self._active_tasks))
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
        logger.info("RepoSage durable worker '%s' stopped cleanly.", self._worker_id)


async def _main_async() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, log_format=settings.log_format)

    repo_store = SQLAlchemyRepositoryStore(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=settings.db_pool_recycle,
    )
    repo_store.initialize()
    graph_store = SQLAlchemyGraphStore(repo_store.session_factory)
    review_store = SQLAlchemyReviewStore(repo_store.session_factory)
    redis_broker = RedisQueueBroker(settings.redis_url)
    job_store = SQLAlchemyDurableJobStore(
        repo_store.session_factory,
        repository_store=repo_store,
        redis_broker=redis_broker,
        default_max_retries=settings.job_default_max_retries,
        retry_backoff_seconds=settings.job_retry_backoff_seconds,
    )

    embedding_service = SentenceTransformerEmbeddingService(
        model_name=settings.embedding_model,
        batch_size=settings.embedding_batch_size,
        normalize_embeddings=settings.embedding_normalize,
        expected_dimension=settings.embedding_expected_dimension,
    )
    vector_store = ChromaVectorStore(settings.chroma_persist_directory)
    indexing_service = IndexingService(
        settings=settings,
        repository_store=repo_store,
        embedding_service=embedding_service,
        vector_store=vector_store,
    )
    retrieval_service = RetrievalService(
        settings=settings,
        repository_store=repo_store,
        embedding_service=embedding_service,
        vector_store=vector_store,
    )
    llm_provider = GroqLLMProvider(
        api_key=settings.groq_api_key,
        model_name=settings.groq_model,
        temperature=settings.groq_temperature,
        max_output_tokens=settings.groq_max_output_tokens,
        timeout_seconds=settings.groq_timeout_seconds,
    )
    code_intel = CodeIntelligenceService(
        settings=settings,
        repository_store=repo_store,
        graph_store=graph_store,
        llm_provider=llm_provider,
    )
    investigation = InvestigationService(
        settings=settings,
        repository_store=repo_store,
        retrieval_service=retrieval_service,
        llm_provider=llm_provider,
        code_intelligence_service=code_intel,
    )
    review = CodeReviewService(
        settings=settings,
        repository_store=repo_store,
        graph_store=graph_store,
        review_store=review_store,
        code_intelligence_service=code_intel,
        llm_provider=llm_provider,
    )
    ingestion = IngestionService(
        settings=settings,
        job_manager=job_store,
        repository_store=repo_store,
        indexing_service=indexing_service,
        code_intelligence_service=code_intel,
    )

    worker = DurableJobWorker(
        settings=settings,
        job_store=job_store,
        ingestion_service=ingestion,
        indexing_service=indexing_service,
        code_intelligence_service=code_intel,
        investigation_service=investigation,
        code_review_service=review,
        redis_broker=redis_broker,
    )

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, worker.request_shutdown)

    try:
        await worker.run_forever()
    finally:
        await llm_provider.close()
        await job_store.shutdown()
        repo_store.dispose()


if __name__ == "__main__":
    asyncio.run(_main_async())
