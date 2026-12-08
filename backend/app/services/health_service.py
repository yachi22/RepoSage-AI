"""Health and metadata service for the RepoSage AI backend."""

from datetime import datetime, timezone
import time

from app.core.config import Settings
from app.schemas.health import HealthResponse, RootResponse


def build_root_response(settings: Settings, docs_url: str | None) -> RootResponse:
    """Build metadata payload for the root API endpoint."""
    return RootResponse(
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        status="operational",
        docs_url=docs_url,
        health_url=f"{settings.api_v1_prefix}/health",
    )


def build_health_response(settings: Settings, started_at: float) -> HealthResponse:
    """Build liveness payload with current UTC timestamp and process uptime."""
    uptime = max(0.0, round(time.monotonic() - started_at, 3))
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        timestamp=datetime.now(timezone.utc),
        uptime_seconds=uptime,
    )
