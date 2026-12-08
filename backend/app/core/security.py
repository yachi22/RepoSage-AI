"""API security middleware, rate limiting, concurrency semaphores, and LLM quota enforcement."""

import asyncio
from collections import deque
from datetime import datetime, timezone
import threading
import time

from fastapi import Depends, Request, status
from redis import asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.models.auth import UserUsageCounterRecord
from app.schemas.auth import UserProfile
from app.services.auth_service import get_current_user_optional, require_repository_ownership

logger = get_logger(__name__)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach standard defensive HTTP security headers to all API responses."""

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
        )
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response


class RequestSizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject oversized HTTP request bodies with HTTP 413 Payload Too Large."""

    def __init__(self, app, *, max_body_bytes: int) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self._max_body_bytes = max_body_bytes

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        content_len = request.headers.get("content-length")
        if content_len:
            try:
                if int(content_len) > self._max_body_bytes:
                    return JSONResponse(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        content={
                            "detail": f"Request body exceeds maximum size limit ({self._max_body_bytes} bytes).",
                            "error_code": "payload_too_large",
                        },
                    )
            except ValueError:
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content={
                        "detail": "Invalid Content-Length header.",
                        "error_code": "invalid_content_length",
                    },
                )
        return await call_next(request)


class SlidingWindowRateLimiter:
    """Rate limiter supporting Redis fixed-minute buckets with thread-safe local fallback."""

    def __init__(
        self,
        *,
        enabled: bool,
        requests_per_minute: int,
        redis_url: str | None = None,
    ) -> None:
        self._enabled = enabled
        self._limit = max(1, requests_per_minute)
        self._redis_url = (redis_url or "").strip() or None
        self._redis_client: aioredis.Redis | None = None
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def _get_redis(self) -> aioredis.Redis | None:
        if self._redis_url is None:
            return None
        if self._redis_client is None:
            self._redis_client = aioredis.from_url(
                self._redis_url,
                decode_responses=True,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
            )
        return self._redis_client

    async def check_allowed(self, client_key: str) -> tuple[bool, int]:
        """Return (allowed, remaining_requests) for client_key."""
        if not self._enabled:
            return True, self._limit

        client = self._get_redis()
        if client is not None:
            try:
                minute_bucket = int(time.time() // 60)
                key = f"reposage:ratelimit:{client_key}:{minute_bucket}"
                count = await client.incr(key)
                if count == 1:
                    await client.expire(key, 65)
                remaining = max(0, self._limit - int(count))
                return int(count) <= self._limit, remaining
            except Exception:
                pass

        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            dq = self._buckets.setdefault(client_key, deque())
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= self._limit:
                return False, 0
            dq.append(now)
            return True, max(0, self._limit - len(dq))

    async def close(self) -> None:
        if self._redis_client is not None:
            try:
                await self._redis_client.aclose()
            except Exception:
                pass
            self._redis_client = None


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Apply per-user/IP rate limits on `/api/` endpoints (exempting health probes)."""

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        path = request.url.path
        if not path.startswith("/api/") or "/health" in path:
            return await call_next(request)

        limiter: SlidingWindowRateLimiter | None = getattr(
            request.app.state, "rate_limiter", None
        )
        if limiter is None:
            return await call_next(request)

        user_id = getattr(request.state, "user_id", None)
        client_host = request.client.host if request.client else "unknown"
        key = f"user:{user_id}" if user_id else f"ip:{client_host}"
        allowed, remaining = await limiter.check_allowed(key)
        if not allowed:
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={
                    "detail": "API rate limit exceeded. Please retry later.",
                    "error_code": "rate_limit_exceeded",
                },
                headers={"Retry-After": "60", "X-RateLimit-Remaining": "0"},
            )

        response: Response = await call_next(request)
        response.headers.setdefault("X-RateLimit-Remaining", str(remaining))
        return response


class UsageQuotaService:
    """Enforces daily per-user LLM request/token quotas and operation concurrency."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._quota_lock = threading.Lock()
        self.investigation_semaphore = asyncio.Semaphore(
            settings.max_concurrent_investigations
        )
        self.review_semaphore = asyncio.Semaphore(settings.max_concurrent_reviews)

    def _today_key(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _check_and_reserve_sync(self, user_key: str) -> None:
        today = self._today_key()
        with self._quota_lock:
            for attempt in range(3):
                now = datetime.now(timezone.utc)
                with self._session_factory() as session:
                    row = session.execute(
                        select(UserUsageCounterRecord).where(
                            UserUsageCounterRecord.user_key == user_key,
                            UserUsageCounterRecord.usage_date == today,
                        )
                    ).scalar_one_or_none()
                    if row is not None:
                        if row.llm_requests >= self._settings.llm_daily_request_quota:
                            raise AppError(
                                message="Daily LLM request quota exceeded.",
                                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                                error_code="llm_request_quota_exceeded",
                            )
                        if row.llm_tokens >= self._settings.llm_daily_token_quota:
                            raise AppError(
                                message="Daily LLM token quota exceeded.",
                                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                                error_code="llm_token_quota_exceeded",
                            )
                        row.llm_requests += 1
                        row.updated_at = now
                    else:
                        session.add(
                            UserUsageCounterRecord(
                                user_key=user_key,
                                usage_date=today,
                                llm_requests=1,
                                llm_tokens=0,
                                updated_at=now,
                            )
                        )
                    try:
                        session.commit()
                        return
                    except IntegrityError:
                        session.rollback()
                        if attempt == 2:
                            raise

    def _record_tokens_sync(self, user_key: str, total_tokens: int) -> None:
        if total_tokens <= 0:
            return
        today = self._today_key()
        with self._quota_lock:
            now = datetime.now(timezone.utc)
            with self._session_factory() as session:
                row = session.execute(
                    select(UserUsageCounterRecord).where(
                        UserUsageCounterRecord.user_key == user_key,
                        UserUsageCounterRecord.usage_date == today,
                    )
                ).scalar_one_or_none()
                if row is not None:
                    row.llm_tokens += int(total_tokens)
                    row.updated_at = now
                    session.commit()

    async def check_and_reserve_llm_request(self, user: UserProfile | None) -> str:
        """Reserve 1 LLM quota unit or raise HTTP 429 if daily request/token quota exceeded."""
        user_key = user.user_id if user is not None else "anonymous"
        await asyncio.to_thread(self._check_and_reserve_sync, user_key)
        return user_key

    async def record_llm_tokens(self, user_key: str, usage: dict[str, int] | None) -> None:
        """Record consumed tokens against user_key daily budget."""
        if not usage:
            return
        tokens = int(usage.get("total_tokens", 0))
        if tokens > 0:
            await asyncio.to_thread(self._record_tokens_sync, user_key, tokens)


async def verify_repository_access(
    repository_id: str,
    request: Request,
    current_user: UserProfile | None = Depends(get_current_user_optional),
) -> UserProfile | None:
    """FastAPI dependency enforcing authentication & user ownership for any repository_id route."""
    await require_repository_ownership(
        repository_id,
        current_user=current_user,
        repository_store=request.app.state.repository_store,
    )
    return current_user
