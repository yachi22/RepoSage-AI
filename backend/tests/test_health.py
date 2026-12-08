"""Tests for root, health-check, configuration, and error-handling endpoints."""

from datetime import datetime

from fastapi import FastAPI, status
from httpx import ASGITransport, AsyncClient
import pytest

from app.core.config import Settings
from app.core.exceptions import AppError
from app.main import create_app


async def test_root_endpoint_returns_service_metadata(async_client: AsyncClient) -> None:
    """GET / should return service metadata and navigation links."""
    response = await async_client.get("/")

    assert response.status_code == status.HTTP_200_OK
    payload = response.json()
    assert payload == {
        "service": "RepoSage AI Test",
        "version": "0.1.0",
        "environment": "testing",
        "status": "operational",
        "docs_url": "/docs",
        "health_url": "/api/v1/health",
    }


async def test_root_health_endpoint_returns_ok(async_client: AsyncClient) -> None:
    """GET /health should return liveness metadata with a valid timestamp."""
    response = await async_client.get("/health")

    assert response.status_code == status.HTTP_200_OK
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "RepoSage AI Test"
    assert payload["version"] == "0.1.0"
    assert payload["environment"] == "testing"
    assert isinstance(payload["uptime_seconds"], float)
    assert payload["uptime_seconds"] >= 0.0
    parsed_ts = datetime.fromisoformat(payload["timestamp"])
    assert parsed_ts.tzinfo is not None


async def test_v1_health_endpoint_returns_ok(async_client: AsyncClient) -> None:
    """GET /api/v1/health should match the root health-check contract."""
    response = await async_client.get("/api/v1/health")

    assert response.status_code == status.HTTP_200_OK
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "RepoSage AI Test"


async def test_cors_allows_configured_origin(async_client: AsyncClient) -> None:
    """CORS middleware should return allow-origin for configured frontend origin."""
    response = await async_client.options(
        "/api/v1/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


async def test_not_found_uses_standard_http_error_shape(
    async_client: AsyncClient,
) -> None:
    """Unknown routes should return standardized error JSON."""
    response = await async_client.get("/api/v1/nonexistent")

    assert response.status_code == status.HTTP_404_NOT_FOUND
    payload = response.json()
    assert payload["error_code"] == "http_error"
    assert payload["detail"] == "Not Found"


async def test_app_error_handler_returns_structured_json(
    test_settings: Settings,
) -> None:
    """Explicit AppError exceptions should serialize via app_error_handler."""
    app: FastAPI = create_app(settings=test_settings)

    @app.get("/_test/app-error")
    async def raise_app_error() -> None:
        raise AppError(
            message="Simulated domain failure",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="simulated_error",
        )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/_test/app-error")

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json() == {
        "detail": "Simulated domain failure",
        "error_code": "simulated_error",
    }


def test_settings_parses_comma_and_json_cors_origins() -> None:
    """Settings should parse both comma-separated and JSON-array CORS_ORIGINS."""
    csv_settings = Settings(
        _env_file=None,
        cors_origins="http://localhost:5173, https://example.com",
    )
    assert csv_settings.cors_origins == [
        "http://localhost:5173",
        "https://example.com",
    ]

    json_settings = Settings(
        _env_file=None,
        cors_origins='["http://localhost:3000", "http://127.0.0.1:5173"]',
    )
    assert json_settings.cors_origins == [
        "http://localhost:3000",
        "http://127.0.0.1:5173",
    ]


def test_settings_rejects_invalid_log_level() -> None:
    """Settings should reject unsupported logging level values."""
    with pytest.raises(ValueError, match="LOG_LEVEL"):
        Settings(_env_file=None, log_level="VERBOSE")
