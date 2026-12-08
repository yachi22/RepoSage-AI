"""API v1 router aggregation."""

from fastapi import APIRouter

from app.api.v1.endpoints import (
    auth,
    code_intelligence,
    code_review,
    health,
    jobs,
    repositories,
)

api_router = APIRouter()
api_router.include_router(health.router, tags=["Health"])
api_router.include_router(auth.router, prefix="/auth", tags=["Authentication"])
api_router.include_router(jobs.router, prefix="/jobs", tags=["Durable Jobs"])
api_router.include_router(
    repositories.router,
    prefix="/repositories",
    tags=["Repositories"],
)
api_router.include_router(
    code_intelligence.router,
    prefix="/repositories",
    tags=["Code Intelligence"],
)
api_router.include_router(
    code_review.router,
    prefix="/repositories",
    tags=["Code Review & Security"],
)
