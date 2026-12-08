"""Durable SQLAlchemy job store with optional Redis wakeup queue, retries, and crash recovery."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

from redis import asyncio as aioredis
from sqlalchemy import and_, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import get_logger
from app.models.jobs import DurableJobRecord
from app.schemas.ingestion import (
    IngestionProgress,
    IngestionSummary,
    JobStatus,
    JobStatusResponse,
    RepositoryInventoryResponse,
)
from app.schemas.jobs import (
    DurableJobProgress,
    DurableJobResponse,
    DurableJobStatus,
    DurableJobType,
)
from app.services.repository_store import RepositoryStoreProtocol

logger = get_logger(__name__)

_JOB_QUEUE_KEY = "reposage:jobs:queue"


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _map_legacy_to_durable(legacy_status: JobStatus) -> DurableJobStatus:
    if legacy_status == JobStatus.PENDING:
        return DurableJobStatus.QUEUED
    if legacy_status in {
        JobStatus.CLONING,
        JobStatus.SCANNING,
        JobStatus.PARSING,
        JobStatus.INDEXING,
    }:
        return DurableJobStatus.RUNNING
    if legacy_status == JobStatus.COMPLETED:
        return DurableJobStatus.COMPLETED
    return DurableJobStatus.FAILED


def _map_durable_to_legacy(row: DurableJobRecord) -> JobStatus:
    if row.legacy_status:
        try:
            return JobStatus(row.legacy_status)
        except ValueError:
            pass
    mapping = {
        DurableJobStatus.QUEUED.value: JobStatus.PENDING,
        DurableJobStatus.RUNNING.value: JobStatus.CLONING,
        DurableJobStatus.COMPLETED.value: JobStatus.COMPLETED,
        DurableJobStatus.FAILED.value: JobStatus.FAILED,
        DurableJobStatus.CANCELLED.value: JobStatus.FAILED,
    }
    return mapping.get(row.status, JobStatus.PENDING)


def _record_to_durable_response(row: DurableJobRecord) -> DurableJobResponse:
    prog_raw = json.loads(row.progress_json or "{}")
    result_raw = json.loads(row.result_json) if row.result_json else None
    return DurableJobResponse(
        job_id=row.job_id,
        job_type=DurableJobType(row.job_type),
        status=DurableJobStatus(row.status),
        owner_user_id=row.owner_user_id,
        repository_id=row.repository_id,
        repository_url=row.repository_url,
        idempotency_key=row.idempotency_key,
        progress=DurableJobProgress(**prog_raw),
        result=result_raw,
        error_details=row.error_details,
        attempt=row.attempt,
        max_retries=row.max_retries,
        cancel_requested=row.cancel_requested,
        created_at=_ensure_utc(row.created_at) or datetime.now(timezone.utc),
        started_at=_ensure_utc(row.started_at),
        completed_at=_ensure_utc(row.completed_at),
        updated_at=_ensure_utc(row.updated_at) or datetime.now(timezone.utc),
    )


def _record_to_legacy_job(row: DurableJobRecord) -> JobStatusResponse:
    prog_raw = json.loads(row.progress_json or "{}")
    result_raw = json.loads(row.result_json) if row.result_json else None
    summary = None
    if result_raw and "repository_id" in result_raw and "total_scanned_files" in result_raw:
        try:
            summary = IngestionSummary(**result_raw)
        except Exception:
            summary = None

    return JobStatusResponse(
        job_id=row.job_id,
        status=_map_durable_to_legacy(row),
        repository_url=row.repository_url or "",
        repository_id=row.repository_id,
        created_at=_ensure_utc(row.created_at) or datetime.now(timezone.utc),
        updated_at=_ensure_utc(row.updated_at) or datetime.now(timezone.utc),
        progress=IngestionProgress(**prog_raw) if prog_raw else None,
        error_details=row.error_details,
        summary=summary,
    )


class RedisQueueBroker:
    """Optional Redis signal queue with graceful fallback when Redis is unavailable."""

    def __init__(self, redis_url: str | None) -> None:
        self._redis_url = (redis_url or "").strip() or None
        self._client: aioredis.Redis | None = None

    @property
    def configured(self) -> bool:
        return self._redis_url is not None

    def _get_client(self) -> aioredis.Redis | None:
        if self._redis_url is None:
            return None
        if self._client is None:
            self._client = aioredis.from_url(
                self._redis_url,
                decode_responses=True,
                socket_connect_timeout=2.0,
                socket_timeout=2.0,
            )
        return self._client

    async def push_job(self, job_id: str) -> bool:
        client = self._get_client()
        if client is None:
            return False
        try:
            await client.rpush(_JOB_QUEUE_KEY, job_id)
            return True
        except Exception as exc:
            logger.warning("Redis push_job fallback to DB polling (%s)", type(exc).__name__)
            return False

    async def pop_job(self, timeout_seconds: int = 1) -> str | None:
        client = self._get_client()
        if client is None:
            return None
        try:
            res = await client.blpop(_JOB_QUEUE_KEY, timeout=timeout_seconds)
            if res and len(res) == 2:
                return str(res[1])
        except Exception:
            return None
        return None

    async def ping(self) -> bool:
        client = self._get_client()
        if client is None:
            return False
        try:
            return bool(await client.ping())
        except Exception:
            return False

    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None


class SQLAlchemyDurableJobStore:
    """Durable SQLAlchemy job store implementing both M8 durable jobs and M2 JobStoreProtocol."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        repository_store: RepositoryStoreProtocol | None = None,
        redis_broker: RedisQueueBroker | None = None,
        default_max_retries: int = 2,
        retry_backoff_seconds: float = 2.0,
    ) -> None:
        self._session_factory = session_factory
        self._repository_store = repository_store
        self._redis = redis_broker
        self._default_max_retries = default_max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._tasks: set[asyncio.Task[None]] = set()
        self._fallback_inventories: dict[str, RepositoryInventoryResponse] = {}

    def track_task(self, task: asyncio.Task[None]) -> None:
        """Retain strong task reference for graceful shutdown."""
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def shutdown(self) -> None:
        """Cancel/drain tracked asyncio background tasks cleanly on shutdown."""
        pending = [t for t in self._tasks if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if self._redis is not None:
            await self._redis.close()

    # ------------------------------------------------------------------
    # M8 Durable Job APIs
    # ------------------------------------------------------------------
    def _create_durable_job_sync(
        self,
        *,
        job_type: DurableJobType,
        owner_user_id: str | None,
        repository_id: str | None,
        repository_url: str | None,
        payload: dict,
        idempotency_key: str | None,
        max_retries: int,
        legacy_status: str | None = None,
    ) -> tuple[DurableJobResponse, bool]:
        now = datetime.now(timezone.utc)
        with self._session_factory() as session:
            if idempotency_key:
                stmt = select(DurableJobRecord).where(
                    DurableJobRecord.idempotency_key == idempotency_key,
                    DurableJobRecord.status.in_(
                        [DurableJobStatus.QUEUED.value, DurableJobStatus.RUNNING.value]
                    ),
                )
                if owner_user_id is None:
                    stmt = stmt.where(DurableJobRecord.owner_user_id.is_(None))
                else:
                    stmt = stmt.where(DurableJobRecord.owner_user_id == owner_user_id)
                existing = session.execute(stmt).scalar_one_or_none()
                if existing is not None:
                    return _record_to_durable_response(existing), False

            job_id = uuid4().hex
            row = DurableJobRecord(
                job_id=job_id,
                job_type=job_type.value,
                status=DurableJobStatus.QUEUED.value,
                legacy_status=legacy_status,
                owner_user_id=owner_user_id,
                repository_id=repository_id,
                repository_url=repository_url,
                idempotency_key=idempotency_key,
                payload_json=json.dumps(payload or {}),
                progress_json=json.dumps({"stage": "queued", "processed_files": 0, "total_files": 0, "extracted_symbols": 0}),
                attempt=0,
                max_retries=max_retries,
                next_run_at=now,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.commit()
            return _record_to_durable_response(row), True

    async def enqueue_job(
        self,
        *,
        job_type: DurableJobType,
        owner_user_id: str | None = None,
        repository_id: str | None = None,
        repository_url: str | None = None,
        payload: dict | None = None,
        idempotency_key: str | None = None,
        max_retries: int | None = None,
        legacy_status: str | None = None,
    ) -> tuple[DurableJobResponse, bool]:
        """Persist a new queued job idempotently and optionally notify Redis."""
        resolved_retries = self._default_max_retries if max_retries is None else max_retries
        job, created = await asyncio.to_thread(
            self._create_durable_job_sync,
            job_type=job_type,
            owner_user_id=owner_user_id,
            repository_id=repository_id,
            repository_url=repository_url,
            payload=payload or {},
            idempotency_key=idempotency_key,
            max_retries=resolved_retries,
            legacy_status=legacy_status,
        )
        if created and self._redis is not None:
            await self._redis.push_job(job.job_id)
        return job, created

    def _get_durable_job_sync(
        self,
        job_id: str,
        *,
        owner_user_id: str | None = None,
        enforce_owner: bool = False,
    ) -> DurableJobResponse | None:
        with self._session_factory() as session:
            stmt = select(DurableJobRecord).where(DurableJobRecord.job_id == job_id)
            if enforce_owner:
                if owner_user_id is None:
                    stmt = stmt.where(DurableJobRecord.owner_user_id.is_(None))
                else:
                    stmt = stmt.where(DurableJobRecord.owner_user_id == owner_user_id)
            row = session.execute(stmt).scalar_one_or_none()
            return _record_to_durable_response(row) if row is not None else None

    async def get_durable_job(
        self,
        job_id: str,
        *,
        owner_user_id: str | None = None,
        enforce_owner: bool = False,
    ) -> DurableJobResponse | None:
        return await asyncio.to_thread(
            self._get_durable_job_sync,
            job_id,
            owner_user_id=owner_user_id,
            enforce_owner=enforce_owner,
        )

    def _get_job_payload_sync(self, job_id: str) -> dict:
        with self._session_factory() as session:
            row = session.get(DurableJobRecord, job_id)
            if row is None:
                return {}
            return json.loads(row.payload_json or "{}")

    async def get_job_payload(self, job_id: str) -> dict:
        return await asyncio.to_thread(self._get_job_payload_sync, job_id)

    def _list_durable_jobs_sync(
        self,
        *,
        owner_user_id: str | None = None,
        repository_id: str | None = None,
        job_type: DurableJobType | None = None,
        status_filter: DurableJobStatus | None = None,
        limit: int = 50,
    ) -> list[DurableJobResponse]:
        with self._session_factory() as session:
            filters = []
            if owner_user_id is None:
                filters.append(DurableJobRecord.owner_user_id.is_(None))
            else:
                filters.append(DurableJobRecord.owner_user_id == owner_user_id)
            if repository_id is not None:
                filters.append(DurableJobRecord.repository_id == repository_id)
            if job_type is not None:
                filters.append(DurableJobRecord.job_type == job_type.value)
            if status_filter is not None:
                filters.append(DurableJobRecord.status == status_filter.value)

            stmt = (
                select(DurableJobRecord)
                .where(*filters)
                .order_by(DurableJobRecord.created_at.desc())
                .limit(limit)
            )
            rows = session.execute(stmt).scalars().all()
            return [_record_to_durable_response(r) for r in rows]

    async def list_durable_jobs(
        self,
        *,
        owner_user_id: str | None = None,
        repository_id: str | None = None,
        job_type: DurableJobType | None = None,
        status_filter: DurableJobStatus | None = None,
        limit: int = 50,
    ) -> list[DurableJobResponse]:
        return await asyncio.to_thread(
            self._list_durable_jobs_sync,
            owner_user_id=owner_user_id,
            repository_id=repository_id,
            job_type=job_type,
            status_filter=status_filter,
            limit=limit,
        )

    def _claim_job_sync(
        self,
        *,
        worker_id: str,
        preferred_job_id: str | None = None,
    ) -> DurableJobResponse | None:
        now = datetime.now(timezone.utc)
        with self._session_factory() as session:
            stmt = select(DurableJobRecord).where(
                DurableJobRecord.status == DurableJobStatus.QUEUED.value,
                DurableJobRecord.cancel_requested.is_(False),
                and_(
                    (DurableJobRecord.next_run_at.is_(None))
                    | (DurableJobRecord.next_run_at <= now)
                ),
            )
            if preferred_job_id is not None:
                stmt = stmt.where(DurableJobRecord.job_id == preferred_job_id)
            stmt = stmt.order_by(DurableJobRecord.created_at.asc()).limit(1)

            row = session.execute(stmt).scalar_one_or_none()
            if row is None:
                return None

            row.status = DurableJobStatus.RUNNING.value
            row.locked_by = worker_id
            row.heartbeat_at = now
            row.attempt = (row.attempt or 0) + 1
            row.started_at = row.started_at or now
            row.updated_at = now
            session.commit()
            return _record_to_durable_response(row)

    async def claim_next_job(
        self,
        *,
        worker_id: str,
        preferred_job_id: str | None = None,
    ) -> DurableJobResponse | None:
        """Atomically claim a due queued job for execution."""
        return await asyncio.to_thread(
            self._claim_job_sync,
            worker_id=worker_id,
            preferred_job_id=preferred_job_id,
        )

    def _heartbeat_sync(self, job_id: str, worker_id: str) -> None:
        now = datetime.now(timezone.utc)
        with self._session_factory() as session:
            row = session.get(DurableJobRecord, job_id)
            if row is not None and row.status == DurableJobStatus.RUNNING.value and row.locked_by == worker_id:
                row.heartbeat_at = now
                row.updated_at = now
                session.commit()

    async def heartbeat_job(self, job_id: str, worker_id: str) -> None:
        await asyncio.to_thread(self._heartbeat_sync, job_id, worker_id)

    def _complete_job_sync(
        self,
        job_id: str,
        *,
        repository_id: str | None = None,
        result: dict | None = None,
        legacy_status: str | None = None,
    ) -> DurableJobResponse | None:
        now = datetime.now(timezone.utc)
        with self._session_factory() as session:
            row = session.get(DurableJobRecord, job_id)
            if row is None:
                return None
            if row.cancel_requested:
                row.status = DurableJobStatus.CANCELLED.value
            else:
                row.status = DurableJobStatus.COMPLETED.value
            if legacy_status is not None:
                row.legacy_status = legacy_status
            if repository_id is not None:
                row.repository_id = repository_id
            if result is not None:
                row.result_json = json.dumps(result)
            row.locked_by = None
            row.heartbeat_at = None
            row.completed_at = now
            row.updated_at = now
            session.commit()
            return _record_to_durable_response(row)

    async def complete_job(
        self,
        job_id: str,
        *,
        repository_id: str | None = None,
        result: dict | None = None,
        legacy_status: str | None = None,
    ) -> DurableJobResponse | None:
        return await asyncio.to_thread(
            self._complete_job_sync,
            job_id,
            repository_id=repository_id,
            result=result,
            legacy_status=legacy_status,
        )

    def _fail_or_retry_sync(
        self,
        job_id: str,
        *,
        error_details: str,
        retryable: bool = True,
    ) -> DurableJobResponse | None:
        now = datetime.now(timezone.utc)
        with self._session_factory() as session:
            row = session.get(DurableJobRecord, job_id)
            if row is None:
                return None
            row.error_details = error_details
            row.locked_by = None
            row.heartbeat_at = None
            row.updated_at = now

            if retryable and (row.attempt or 0) <= row.max_retries and not row.cancel_requested:
                backoff = self._retry_backoff_seconds * (2 ** max(0, (row.attempt or 1) - 1))
                row.status = DurableJobStatus.QUEUED.value
                row.next_run_at = now + timedelta(seconds=backoff)
                row.legacy_status = JobStatus.PENDING.value if row.job_type == DurableJobType.INGEST.value else None
            else:
                row.status = (
                    DurableJobStatus.CANCELLED.value
                    if row.cancel_requested
                    else DurableJobStatus.FAILED.value
                )
                row.completed_at = now
                if row.job_type == DurableJobType.INGEST.value:
                    row.legacy_status = JobStatus.FAILED.value
            session.commit()
            return _record_to_durable_response(row)

    async def fail_or_retry_job(
        self,
        job_id: str,
        *,
        error_details: str,
        retryable: bool = True,
    ) -> DurableJobResponse | None:
        """Record failure and reschedule with exponential backoff if retries remain."""
        res = await asyncio.to_thread(
            self._fail_or_retry_sync,
            job_id,
            error_details=error_details,
            retryable=retryable,
        )
        if res is not None and res.status == DurableJobStatus.QUEUED and self._redis is not None:
            await self._redis.push_job(job_id)
        return res

    def _recover_stale_jobs_sync(self, stale_seconds: float) -> int:
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(seconds=stale_seconds)
        recovered = 0
        with self._session_factory() as session:
            stale_rows = session.execute(
                select(DurableJobRecord).where(
                    DurableJobRecord.status == DurableJobStatus.RUNNING.value,
                    DurableJobRecord.heartbeat_at.is_not(None),
                    DurableJobRecord.heartbeat_at < cutoff,
                )
            ).scalars().all()
            for row in stale_rows:
                row.locked_by = None
                row.heartbeat_at = None
                row.updated_at = now
                if (row.attempt or 0) <= row.max_retries and not row.cancel_requested:
                    row.status = DurableJobStatus.QUEUED.value
                    row.next_run_at = now
                    row.error_details = "Requeued after worker crash/heartbeat timeout."
                else:
                    row.status = DurableJobStatus.FAILED.value
                    row.completed_at = now
                    row.error_details = "Worker crashed after exhausting retry attempts."
                recovered += 1
            if recovered:
                session.commit()
        return recovered

    async def recover_stale_jobs(self, stale_seconds: float = 300.0) -> int:
        """Requeue or fail abandoned running jobs after worker crashes."""
        return await asyncio.to_thread(self._recover_stale_jobs_sync, stale_seconds)

    def _cancel_job_sync(
        self,
        job_id: str,
        *,
        owner_user_id: str | None = None,
        enforce_owner: bool = False,
    ) -> DurableJobResponse | None:
        now = datetime.now(timezone.utc)
        with self._session_factory() as session:
            stmt = select(DurableJobRecord).where(DurableJobRecord.job_id == job_id)
            if enforce_owner:
                if owner_user_id is None:
                    stmt = stmt.where(DurableJobRecord.owner_user_id.is_(None))
                else:
                    stmt = stmt.where(DurableJobRecord.owner_user_id == owner_user_id)
            row = session.execute(stmt).scalar_one_or_none()
            if row is None:
                return None

            row.cancel_requested = True
            row.updated_at = now
            if row.status == DurableJobStatus.QUEUED.value:
                row.status = DurableJobStatus.CANCELLED.value
                row.completed_at = now
                row.error_details = "Cancelled by user before execution."
            session.commit()
            return _record_to_durable_response(row)

    async def cancel_job(
        self,
        job_id: str,
        *,
        owner_user_id: str | None = None,
        enforce_owner: bool = False,
    ) -> DurableJobResponse | None:
        return await asyncio.to_thread(
            self._cancel_job_sync,
            job_id,
            owner_user_id=owner_user_id,
            enforce_owner=enforce_owner,
        )

    # ------------------------------------------------------------------
    # Backward-compatible M2 JobStoreProtocol implementation
    # ------------------------------------------------------------------
    async def create_job(
        self,
        repository_url: str,
        *,
        owner_user_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> JobStatusResponse:
        durable, _created = await self.enqueue_job(
            job_type=DurableJobType.INGEST,
            owner_user_id=owner_user_id,
            repository_url=repository_url,
            payload={"repository_url": repository_url, "owner_user_id": owner_user_id},
            idempotency_key=idempotency_key,
            max_retries=0,
            legacy_status=JobStatus.PENDING.value,
        )
        row_job = await self.get_job(durable.job_id)
        assert row_job is not None
        return row_job

    def _update_legacy_job_sync(
        self,
        job_id: str,
        *,
        status: JobStatus | None = None,
        repository_id: str | None = None,
        progress: IngestionProgress | None = None,
        error_details: str | None = None,
        summary: IngestionSummary | None = None,
    ) -> JobStatusResponse:
        now = datetime.now(timezone.utc)
        with self._session_factory() as session:
            row = session.get(DurableJobRecord, job_id)
            if row is None:
                raise KeyError(f"Unknown job_id: {job_id}")
            if status is not None:
                row.legacy_status = status.value
                mapped = _map_legacy_to_durable(status)
                if not (row.cancel_requested and mapped == DurableJobStatus.COMPLETED):
                    row.status = mapped.value
                if mapped == DurableJobStatus.RUNNING and row.started_at is None:
                    row.started_at = now
                if mapped in {DurableJobStatus.COMPLETED, DurableJobStatus.FAILED}:
                    row.completed_at = now
                    row.locked_by = None
                    row.heartbeat_at = None
            if repository_id is not None:
                row.repository_id = repository_id
            if progress is not None:
                row.progress_json = json.dumps(progress.model_dump())
            if error_details is not None:
                row.error_details = error_details
            if summary is not None:
                row.result_json = json.dumps(summary.model_dump())
            row.updated_at = now
            session.commit()
            return _record_to_legacy_job(row)

    async def update_job(
        self,
        job_id: str,
        *,
        status: JobStatus | None = None,
        repository_id: str | None = None,
        progress: IngestionProgress | None = None,
        error_details: str | None = None,
        summary: IngestionSummary | None = None,
    ) -> JobStatusResponse:
        return await asyncio.to_thread(
            self._update_legacy_job_sync,
            job_id,
            status=status,
            repository_id=repository_id,
            progress=progress,
            error_details=error_details,
            summary=summary,
        )

    def _get_legacy_job_sync(self, job_id: str) -> JobStatusResponse | None:
        with self._session_factory() as session:
            row = session.get(DurableJobRecord, job_id)
            return _record_to_legacy_job(row) if row is not None else None

    async def get_job(self, job_id: str) -> JobStatusResponse | None:
        return await asyncio.to_thread(self._get_legacy_job_sync, job_id)

    async def save_inventory(self, inventory: RepositoryInventoryResponse) -> None:
        if self._repository_store is not None:
            await self._repository_store.save_inventory(inventory)
        else:
            self._fallback_inventories[inventory.metadata.repository_id] = inventory.model_copy(
                deep=True
            )

    async def get_inventory(self, repository_id: str) -> RepositoryInventoryResponse | None:
        if self._repository_store is not None:
            inv = await self._repository_store.get_inventory(repository_id)
            if inv is not None:
                return inv
        return self._fallback_inventories.get(repository_id)
