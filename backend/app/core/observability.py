"""Prometheus-compatible metrics registry and HTTP request correlation middleware."""

from collections import Counter
import threading
import time
from uuid import uuid4

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.core.logging import get_logger, reset_log_context, set_log_context

logger = get_logger(__name__)


class MetricsRegistry:
    """Thread-safe in-memory Prometheus exposition counter/latency store."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._http_requests: Counter[tuple[str, str, int]] = Counter()
        self._http_latency_sum_ms: dict[tuple[str, str], float] = {}
        self._http_latency_count: dict[tuple[str, str], int] = {}

    def record_http(self, method: str, path: str, status_code: int, duration_ms: float) -> None:
        with self._lock:
            self._http_requests[(method, path, status_code)] += 1
            key = (method, path)
            self._http_latency_sum_ms[key] = self._http_latency_sum_ms.get(key, 0.0) + duration_ms
            self._http_latency_count[key] = self._http_latency_count.get(key, 0) + 1

    def render_prometheus_text(self) -> str:
        """Render counters and request latency totals in Prometheus text format."""
        lines = [
            "# HELP reposage_http_requests_total Total HTTP requests handled.",
            "# TYPE reposage_http_requests_total counter",
        ]
        with self._lock:
            for (method, path, code), count in sorted(self._http_requests.items()):
                lines.append(
                    f'reposage_http_requests_total{{method="{method}",path="{path}",status="{code}"}} {count}'
                )
            lines.extend(
                [
                    "# HELP reposage_http_request_duration_ms_sum Cumulative HTTP request duration in ms.",
                    "# TYPE reposage_http_request_duration_ms_sum counter",
                ]
            )
            for (method, path), total_ms in sorted(self._http_latency_sum_ms.items()):
                lines.append(
                    f'reposage_http_request_duration_ms_sum{{method="{method}",path="{path}"}} {total_ms:.2f}'
                )
        return "\n".join(lines) + "\n"


class ObservabilityMiddleware(BaseHTTPMiddleware):
    """Assigns/propagates X-Request-ID, records Prometheus metrics, and logs structured access."""

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        request_id = request.headers.get("X-Request-ID") or uuid4().hex
        request.state.request_id = request_id
        token = set_log_context(request_id=request_id)
        started = time.perf_counter()

        try:
            response: Response = await call_next(request)
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000.0, 2)

        response.headers.setdefault("X-Request-ID", request_id)
        route = request.scope.get("route")
        route_path = getattr(route, "path", request.url.path)

        metrics: MetricsRegistry | None = getattr(request.app.state, "metrics", None)
        if metrics is not None:
            metrics.record_http(request.method, route_path, response.status_code, duration_ms)

        logger.info(
            "%s %s -> %s (%.2fms)",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
        )
        reset_log_context(token)
        return response
