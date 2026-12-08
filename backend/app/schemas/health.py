"""Response schemas for root and health-check endpoints."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class RootResponse(BaseModel):
    """Metadata returned by the root API endpoint."""

    service: str = Field(..., description="Human-readable service name.")
    version: str = Field(..., description="Current application semantic version.")
    environment: str = Field(..., description="Active runtime environment.")
    status: Literal["operational"] = Field(
        default="operational",
        description="Service operational indicator.",
    )
    docs_url: str | None = Field(
        default=None,
        description="Relative URL to interactive OpenAPI documentation.",
    )
    health_url: str = Field(..., description="Relative URL to the health check endpoint.")


class HealthResponse(BaseModel):
    """Health check payload returned by the backend service."""

    status: Literal["ok"] = Field(default="ok", description="Liveness indicator.")
    service: str = Field(..., description="Human-readable service name.")
    version: str = Field(..., description="Current application semantic version.")
    environment: str = Field(..., description="Active runtime environment.")
    timestamp: datetime = Field(..., description="Current UTC timestamp.")
    uptime_seconds: float = Field(
        ...,
        ge=0.0,
        description="Seconds elapsed since application startup.",
    )


class DependencyStatus(BaseModel):
    """Readiness check status for an external or local infrastructure dependency."""

    status: Literal["ok", "unavailable", "not_configured"]
    detail: str | None = None


class ReadinessResponse(BaseModel):
    """Deep readiness probe inspecting database, vector database, and optional Redis."""

    status: Literal["ready", "degraded"]
    service: str
    version: str
    environment: str
    timestamp: datetime
    checks: dict[str, DependencyStatus] = Field(default_factory=dict)
