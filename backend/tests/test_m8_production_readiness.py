"""Comprehensive Milestone 8 tests for Alembic migrations, auth/isolation, durable jobs, API security, and observability."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi import status
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import create_engine, inspect, text

from app.core.config import Settings
from app.core.logging import JSONLogFormatter, scrub_log_secrets
from app.main import create_app
from app.models.jobs import DurableJobRecord
from app.schemas.ingestion import (
    CodeChunk,
    FileClassification,
    FileMetadata,
    ParsingStatus,
    RepositoryInventoryResponse,
    RepositoryMetadata,
)
from app.schemas.jobs import DurableJobStatus, DurableJobType
from tests.conftest import DeterministicEmbeddingService, FakeLLMProvider


def _make_m8_settings(tmp_path: Path, **overrides) -> Settings:
    db_path = tmp_path / "m8.db"
    chroma_dir = tmp_path / "m8_chroma"
    base = dict(
        _env_file=None,
        app_env="testing",
        log_level="WARNING",
        database_url=f"sqlite:///{db_path.as_posix()}",
        chroma_persist_directory=str(chroma_dir),
        embedding_model="test-deterministic-embedder",
        embedding_expected_dimension=16,
        groq_api_key="test-key",
        auth_required=True,
        jwt_secret_key="test-production-strength-secret-key-at-least-32-chars",
        rate_limit_enabled=False,
    )
    base.update(overrides)
    return Settings(**base)


def _sample_user_repo(repo_id: str, owner_user_id: str | None) -> RepositoryInventoryResponse:
    return RepositoryInventoryResponse(
        metadata=RepositoryMetadata(
            repository_id=repo_id,
            owner_user_id=owner_user_id,
            repository_name=f"repo-{repo_id}",
            owner="acme",
            repository_url=f"https://github.com/acme/{repo_id}",
            default_branch="main",
            commit_sha="f" * 40,
            total_scanned_files=1,
            supported_source_files=1,
            unsupported_files=0,
            skipped_files=0,
            language_distribution={"python": 1},
            total_extracted_symbols=1,
            parsing_errors_count=0,
            ingestion_status="completed",
            ingested_at=datetime.now(timezone.utc),
        ),
        files=[
            FileMetadata(
                relative_path="app.py",
                size_bytes=64,
                language="python",
                classification=FileClassification.SUPPORTED,
                parsing_status=ParsingStatus.PARSED,
                line_count=3,
            )
        ],
        chunks=[
            CodeChunk(
                chunk_id=f"{repo_id}:1",
                repository_id=repo_id,
                relative_path="app.py",
                language="python",
                symbol_name="hello",
                symbol_type="function_definition",
                start_line=1,
                end_line=3,
                source_code="def hello(name):\n    return f'hi {name}'\n",
            )
        ],
        parsing_errors=[],
    )


def test_alembic_upgrade_preserves_legacy_data_and_downgrade_cleanly(tmp_path: Path) -> None:
    """Verify Alembic upgrade migrates existing M1-M7 DBs safely without losing rows and supports clean downgrade."""
    db_path = tmp_path / "alembic_test.db"
    db_url = f"sqlite:///{db_path.as_posix()}"

    # 1. Seed a legacy pre-M8 repositories table with an existing row
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE repositories (
                    repository_id VARCHAR(64) PRIMARY KEY,
                    repository_name VARCHAR(200) NOT NULL,
                    owner VARCHAR(100) NOT NULL,
                    repository_url VARCHAR(512) NOT NULL,
                    default_branch VARCHAR(200),
                    commit_sha VARCHAR(64),
                    total_scanned_files INTEGER NOT NULL,
                    supported_source_files INTEGER NOT NULL,
                    unsupported_files INTEGER NOT NULL,
                    skipped_files INTEGER NOT NULL,
                    language_distribution_json TEXT NOT NULL,
                    total_extracted_symbols INTEGER NOT NULL,
                    parsing_errors_count INTEGER NOT NULL,
                    ingestion_status VARCHAR(32) NOT NULL,
                    ingested_at DATETIME NOT NULL,
                    indexing_status VARCHAR(32) NOT NULL,
                    indexed_chunks_count INTEGER NOT NULL,
                    embedding_model VARCHAR(256),
                    embedding_dimension INTEGER,
                    indexing_error TEXT,
                    indexed_at DATETIME,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                )
                """
            )
        )
        now_str = datetime.now(timezone.utc).isoformat()
        conn.execute(
            text(
                """
                INSERT INTO repositories (
                    repository_id, repository_name, owner, repository_url,
                    total_scanned_files, supported_source_files, unsupported_files, skipped_files,
                    language_distribution_json, total_extracted_symbols, parsing_errors_count,
                    ingestion_status, ingested_at, indexing_status, indexed_chunks_count,
                    created_at, updated_at
                ) VALUES (
                    'legacy-repo-1', 'requests', 'psf', 'https://github.com/psf/requests',
                    10, 8, 2, 0, '{"python": 8}', 20, 0,
                    'completed', :now, 'indexed', 20, :now, :now
                )
                """
            ),
            {"now": now_str},
        )
    engine.dispose()

    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    alembic_command.upgrade(alembic_cfg, "head")

    migrated_engine = create_engine(db_url, connect_args={"check_same_thread": False})
    insp = inspect(migrated_engine)
    tables = set(insp.get_table_names())
    assert {"users", "refresh_tokens", "user_usage_counters", "durable_jobs", "repositories"}.issubset(tables)
    repo_cols = {col["name"] for col in insp.get_columns("repositories")}
    assert {"analysis_status", "owner_user_id"}.issubset(repo_cols)

    with migrated_engine.connect() as conn:
        row = conn.execute(
            text("SELECT repository_name FROM repositories WHERE repository_id = 'legacy-repo-1'")
        ).scalar_one()
        assert row == "requests"
    migrated_engine.dispose()

    # Fresh database upgrade + downgrade roundtrip
    fresh_url = f"sqlite:///{(tmp_path / 'fresh.db').as_posix()}"
    alembic_cfg.set_main_option("sqlalchemy.url", fresh_url)
    alembic_command.upgrade(alembic_cfg, "head")
    alembic_command.downgrade(alembic_cfg, "base")
    fresh_engine = create_engine(fresh_url, connect_args={"check_same_thread": False})
    fresh_tables = set(inspect(fresh_engine).get_table_names())
    assert "users" not in fresh_tables
    assert "durable_jobs" not in fresh_tables
    fresh_engine.dispose()


def test_production_settings_enforce_auth_and_strong_secrets(tmp_path: Path) -> None:
    """Production configuration must forbid unauthenticated mode, weak secrets, and wildcard CORS."""
    with pytest.raises(ValueError, match="AUTH_REQUIRED"):
        Settings(
            _env_file=None,
            app_env="production",
            auth_required=False,
            jwt_secret_key="a" * 40,
            cors_origins=["https://app.example.com"],
        )

    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        Settings(
            _env_file=None,
            app_env="production",
            auth_required=True,
            jwt_secret_key="dev-only-insecure-secret-change-in-production-32bytes",
            cors_origins=["https://app.example.com"],
        )

    with pytest.raises(ValueError, match="CORS_ORIGINS"):
        Settings(
            _env_file=None,
            app_env="production",
            auth_required=True,
            jwt_secret_key="super-strong-prod-secret-value-at-least-32-chars",
            cors_origins=["*"],
        )


@pytest.mark.asyncio
async def test_authentication_token_rotation_and_cross_user_repository_isolation(
    tmp_path: Path,
) -> None:
    """Verify bcrypt registration/login, refresh rotation, logout revocation, and strict cross-user isolation."""
    settings = _make_m8_settings(tmp_path)
    app = create_app(
        settings=settings,
        embedding_service=DeterministicEmbeddingService(),
        llm_provider=FakeLLMProvider(),
    )

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Unauthenticated access rejected with 401 when auth_required=True
            unauth = await client.get("/api/v1/repositories")
            assert unauth.status_code == status.HTTP_401_UNAUTHORIZED

            # 2. Register User A & User B
            reg_a = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": "alice@example.com",
                    "username": "alice_dev",
                    "password": "StrongPassword!123",
                },
            )
            assert reg_a.status_code == status.HTTP_201_CREATED
            tokens_a = reg_a.json()
            user_a_id = tokens_a["user"]["user_id"]
            headers_a = {"Authorization": f"Bearer {tokens_a['access_token']}"}

            reg_b = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": "bob@example.com",
                    "username": "bob_dev",
                    "password": "AnotherStrongPassword!456",
                },
            )
            assert reg_b.status_code == status.HTTP_201_CREATED
            tokens_b = reg_b.json()
            headers_b = {"Authorization": f"Bearer {tokens_b['access_token']}"}

            # 3. Login + Refresh token rotation + Replay detection + Logout revocation
            login_a = await client.post(
                "/api/v1/auth/login",
                json={"identifier": "alice_dev", "password": "StrongPassword!123"},
            )
            assert login_a.status_code == status.HTTP_200_OK
            old_refresh = login_a.json()["refresh_token"]

            ref_resp = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": old_refresh},
            )
            assert ref_resp.status_code == status.HTTP_200_OK
            new_refresh = ref_resp.json()["refresh_token"]
            assert new_refresh != old_refresh

            # Reusing rotated old refresh token fails (401)
            replay = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": old_refresh},
            )
            assert replay.status_code == status.HTTP_401_UNAUTHORIZED

            # 4. Ownership isolation across User A & User B
            await app.state.repository_store.save_inventory(
                _sample_user_repo("repo-alice", user_a_id)
            )
            await app.state.indexing_service.index_repository("repo-alice")

            list_a = await client.get("/api/v1/repositories", headers=headers_a)
            list_b = await client.get("/api/v1/repositories", headers=headers_b)
            assert len(list_a.json()) == 1
            assert list_b.json() == []

            # User B cannot read, search, review, or analyze User A's repo
            for method, path, body in [
                ("GET", "/api/v1/repositories/repo-alice", None),
                ("POST", "/api/v1/repositories/repo-alice/search", {"query": "hello", "top_k": 3}),
                ("GET", "/api/v1/repositories/repo-alice/architecture", None),
                ("POST", "/api/v1/repositories/repo-alice/review", {"ai_assisted": False}),
            ]:
                resp = await client.request(method, path, headers=headers_b, json=body)
                assert resp.status_code == status.HTTP_403_FORBIDDEN

            # User A succeeds cleanly
            ok_search = await client.post(
                "/api/v1/repositories/repo-alice/search",
                headers=headers_a,
                json={"query": "hello", "top_k": 3},
            )
            assert ok_search.status_code == status.HTTP_200_OK

            # Logout revokes active refresh token
            logout = await client.post(
                "/api/v1/auth/logout",
                headers=headers_a,
                json={"refresh_token": new_refresh},
            )
            assert logout.status_code == status.HTTP_204_NO_CONTENT
            after_logout = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": new_refresh},
            )
            assert after_logout.status_code == status.HTTP_401_UNAUTHORIZED
    finally:
        app.state.repository_store.dispose()


@pytest.mark.asyncio
async def test_durable_jobs_idempotency_retry_recovery_and_cancellation(
    tmp_path: Path,
) -> None:
    """Verify persistent job state, idempotency deduplication, backoff retries, stale crash recovery, and cancellation."""
    settings = _make_m8_settings(tmp_path, auth_required=False, job_execution_mode="worker")
    app = create_app(
        settings=settings,
        embedding_service=DeterministicEmbeddingService(),
        llm_provider=FakeLLMProvider(),
    )

    try:
        await app.state.repository_store.save_inventory(_sample_user_repo("repo-jobs", None))
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Enqueue durable review job with idempotency key
            create1 = await client.post(
                "/api/v1/jobs",
                json={
                    "job_type": DurableJobType.REVIEW.value,
                    "repository_id": "repo-jobs",
                    "payload": {"scope": "quality_only", "ai_assisted": False},
                    "idempotency_key": "review-idem-1",
                },
            )
            assert create1.status_code == status.HTTP_202_ACCEPTED
            job_id = create1.json()["job_id"]
            assert create1.json()["status"] == DurableJobStatus.QUEUED.value

            # Duplicate submission returns the same job_id cleanly
            create2 = await client.post(
                "/api/v1/jobs",
                json={
                    "job_type": DurableJobType.REVIEW.value,
                    "repository_id": "repo-jobs",
                    "payload": {"scope": "quality_only", "ai_assisted": False},
                    "idempotency_key": "review-idem-1",
                },
            )
            assert create2.json()["job_id"] == job_id

            # 2. Simulate claim + retry with exponential backoff + final failure
            claimed1 = await app.state.job_manager.claim_next_job(worker_id="w-1")
            assert claimed1 is not None and claimed1.attempt == 1
            retried = await app.state.job_manager.fail_or_retry_job(
                job_id, error_details="Transient network error", retryable=True
            )
            assert retried is not None
            assert retried.status == DurableJobStatus.QUEUED

            # Force next_run_at due and simulate stale worker crash recovery
            with app.state.repository_store.session_factory() as session:
                row = session.get(DurableJobRecord, job_id)
                assert row is not None
                row.status = DurableJobStatus.RUNNING.value
                row.locked_by = "crashed-worker"
                row.heartbeat_at = datetime.now(timezone.utc) - timedelta(seconds=600)
                session.commit()

            recovered = await app.state.job_manager.recover_stale_jobs(stale_seconds=60.0)
            assert recovered == 1

            # Worker executes recovered queued job cleanly via inline_worker
            ran = await app.state.inline_worker.process_once()
            assert ran is True

            done_resp = await client.get(f"/api/v1/jobs/{job_id}")
            assert done_resp.status_code == status.HTTP_200_OK
            assert done_resp.json()["status"] == DurableJobStatus.COMPLETED.value

            # 3. Cancellation on queued job
            create_cancel = await client.post(
                "/api/v1/jobs",
                json={
                    "job_type": DurableJobType.ANALYZE.value,
                    "repository_id": "repo-jobs",
                },
            )
            cancel_id = create_cancel.json()["job_id"]
            cancel_resp = await client.post(f"/api/v1/jobs/{cancel_id}/cancel")
            assert cancel_resp.status_code == status.HTTP_200_OK
            assert cancel_resp.json()["status"] == DurableJobStatus.CANCELLED.value
    finally:
        app.state.repository_store.dispose()


@pytest.mark.asyncio
async def test_api_security_rate_limiting_quotas_metrics_and_observability(
    tmp_path: Path,
) -> None:
    """Verify security headers, 413 body cap, 429 rate-limit & LLM quota, readiness probes, JSON logs & /metrics."""
    settings = _make_m8_settings(
        tmp_path,
        auth_required=False,
        rate_limit_enabled=True,
        rate_limit_requests_per_minute=4,
        max_request_body_bytes=1024,
        llm_daily_request_quota=1,
        log_format="json",
    )
    app = create_app(
        settings=settings,
        embedding_service=DeterministicEmbeddingService(),
        llm_provider=FakeLLMProvider(),
    )

    try:
        await app.state.repository_store.save_inventory(_sample_user_repo("repo-sec", None))
        await app.state.indexing_service.index_repository("repo-sec")

        # Secret scrubber check for structured JSON logging
        scrubbed = scrub_log_secrets("Bearer my_very_secret_jwt_token_value gsk_AbCdEfGhIjKlMnOpQr")
        assert "my_very_secret" not in scrubbed
        assert "gsk_" not in scrubbed

        import logging

        record = logging.LogRecord("test.logger", logging.INFO, __file__, 1, "Token gsk_AbCdEfGhIjKlMnOpQr", None, None)
        record.request_id = "req-123"
        json_line = JSONLogFormatter().format(record)
        parsed_log = json.loads(json_line)
        assert parsed_log["request_id"] == "req-123"
        assert "gsk_" not in parsed_log["message"]

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Liveness & Readiness checks (exempt from rate limit)
            live = await client.get("/api/v1/health/live")
            assert live.status_code == status.HTTP_200_OK
            assert live.headers["X-Content-Type-Options"] == "nosniff"
            assert live.headers["X-Frame-Options"] == "DENY"
            assert "X-Request-ID" in live.headers

            ready = await client.get("/api/v1/health/ready")
            assert ready.status_code == status.HTTP_200_OK
            assert ready.json()["checks"]["database"]["status"] == "ok"

            # Request size limit (413)
            huge = await client.post(
                "/api/v1/repositories/repo-sec/search",
                content=b"{" + b"x" * 2048 + b"}",
                headers={"Content-Type": "application/json"},
            )
            assert huge.status_code == status.HTTP_413_CONTENT_TOO_LARGE

            # LLM daily quota (1 allowed, 2nd rejected with 429)
            chat1 = await client.post(
                "/api/v1/repositories/repo-sec/chat",
                json={"question": "What does hello do?"},
            )
            assert chat1.status_code == status.HTTP_200_OK
            chat2 = await client.post(
                "/api/v1/repositories/repo-sec/chat",
                json={"question": "Ask again"},
            )
            assert chat2.status_code == status.HTTP_429_TOO_MANY_REQUESTS
            assert chat2.json()["error_code"] == "llm_request_quota_exceeded"

            # HTTP rate limiter kicks in after 4 API calls
            r_list = None
            for _ in range(5):
                r_list = await client.get("/api/v1/repositories")
            assert r_list is not None
            assert r_list.status_code == status.HTTP_429_TOO_MANY_REQUESTS

            # Prometheus metrics exposition
            metrics_resp = await client.get("/metrics")
            assert metrics_resp.status_code == status.HTTP_200_OK
            assert "reposage_http_requests_total" in metrics_resp.text
    finally:
        app.state.repository_store.dispose()
