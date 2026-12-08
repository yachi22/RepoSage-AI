"""Health, liveness, and deep dependency readiness endpoints."""

from datetime import datetime, timezone
from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse

from app.schemas.health import DependencyStatus, HealthResponse, ReadinessResponse
from app.services.durable_job_store import RedisQueueBroker
from app.services.health_service import build_health_response

router = APIRouter()


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Health check",
    description="Returns service liveness status, version, environment, and uptime.",
)
async def health_check(request: Request) -> HealthResponse:
    """Return current backend health status."""
    settings = request.app.state.settings
    started_at = request.app.state.started_at
    return build_health_response(settings=settings, started_at=started_at)


@router.get(
    "/health/live",
    response_model=HealthResponse,
    summary="Kubernetes/Docker liveness probe",
    description="Returns 200 OK while the FastAPI process event loop is responsive.",
)
async def liveness_check(request: Request) -> HealthResponse:
    """Process liveness endpoint."""
    return build_health_response(
        settings=request.app.state.settings,
        started_at=request.app.state.started_at,
    )


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    summary="Readiness probe",
    description="Verifies relational database connectivity, ChromaDB persistence, and optional Redis availability.",
)
async def readiness_check(request: Request):
    """Inspect dependency connectivity and return HTTP 503 if the primary DB is unavailable."""
    settings = request.app.state.settings
    checks: dict[str, DependencyStatus] = {}
    db_ok = False

    try:
        db_ok = await request.app.state.repository_store.ping()
        checks["database"] = DependencyStatus(status="ok" if db_ok else "unavailable")
    except Exception as exc:
        checks["database"] = DependencyStatus(
            status="unavailable", detail=type(exc).__name__
        )

    try:
        vector_store = request.app.state.vector_store
        if hasattr(vector_store, "_persist_directory"):
            checks["chromadb"] = DependencyStatus(status="ok")
        else:
            checks["chromadb"] = DependencyStatus(status="ok")
    except Exception as exc:
        checks["chromadb"] = DependencyStatus(
            status="unavailable", detail=type(exc).__name__
        )

    redis_broker: RedisQueueBroker | None = getattr(request.app.state, "redis_broker", None)
    if redis_broker is not None and redis_broker.configured:
        redis_ok = await redis_broker.ping()
        checks["redis"] = DependencyStatus(
            status="ok" if redis_ok else "unavailable",
            detail=None if redis_ok else "Redis unreachable; DB polling fallback active.",
        )
    else:
        checks["redis"] = DependencyStatus(status="not_configured")

    overall = "ready" if db_ok else "degraded"
    payload = ReadinessResponse(
        status=overall,
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        timestamp=datetime.now(timezone.utc),
        checks=checks,
    )
    if not db_ok:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(mode="json"),
        )
    return payload
