"""API v1 endpoints for Milestone 8 user registration, authentication, and session lifecycle."""

from fastapi import APIRouter, Depends, status

from app.schemas.auth import (
    LoginRequest,
    RefreshTokenRequest,
    RegisterRequest,
    TokenResponse,
    UserProfile,
)
from app.services.auth_service import (
    AuthService,
    get_auth_service,
    get_current_user_required,
)

router = APIRouter()


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user account",
    description="Creates a bcrypt-hashed account and returns JWT access and refresh tokens.",
)
async def register_user(
    payload: RegisterRequest,
    auth_service: AuthService = Depends(get_auth_service),
) -> TokenResponse:
    """Register a new user account."""
    return await auth_service.register(payload.email, payload.username, payload.password)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Authenticate user credentials",
    description="Validates username/email and password and returns fresh JWT access and refresh tokens.",
)
async def login_user(
    payload: LoginRequest,
    auth_service: AuthService = Depends(get_auth_service),
) -> TokenResponse:
    """Authenticate an existing user."""
    return await auth_service.login(payload.identifier, payload.password)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    summary="Refresh JWT tokens",
    description="Rotates a valid refresh token for a fresh access/refresh token pair.",
)
async def refresh_tokens(
    payload: RefreshTokenRequest,
    auth_service: AuthService = Depends(get_auth_service),
) -> TokenResponse:
    """Rotate refresh token."""
    return await auth_service.refresh(payload.refresh_token)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke refresh token",
    description="Revokes the provided refresh token belonging to the authenticated user.",
)
async def logout_user(
    payload: RefreshTokenRequest,
    current_user: UserProfile = Depends(get_current_user_required),
    auth_service: AuthService = Depends(get_auth_service),
) -> None:
    """Revoke user refresh token."""
    await auth_service.logout(payload.refresh_token, current_user.user_id)


@router.get(
    "/me",
    response_model=UserProfile,
    summary="Get current user profile",
    description="Returns non-secret profile metadata for the authenticated Bearer JWT user.",
)
async def get_me(
    current_user: UserProfile = Depends(get_current_user_required),
) -> UserProfile:
    """Return authenticated user profile."""
    return current_user
