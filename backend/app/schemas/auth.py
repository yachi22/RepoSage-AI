"""Pydantic schemas for Milestone 8 authentication and user identity."""

from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class RegisterRequest(BaseModel):
    """Account registration request with password strength and format validation."""

    email: str = Field(..., min_length=5, max_length=255)
    username: str = Field(..., min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    password: str = Field(..., min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def validate_email_shape(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if "@" not in cleaned or "." not in cleaned.split("@")[-1]:
            raise ValueError("Must provide a valid email address.")
        return cleaned


class LoginRequest(BaseModel):
    """Account login credentials supporting username or email."""

    identifier: str = Field(..., min_length=1, max_length=255)
    password: str = Field(..., min_length=1, max_length=128)


class RefreshTokenRequest(BaseModel):
    """Refresh token rotation payload."""

    refresh_token: str = Field(..., min_length=16, max_length=512)


class UserProfile(BaseModel):
    """Public non-secret user profile."""

    user_id: str
    email: str
    username: str
    is_active: bool
    created_at: datetime


class TokenResponse(BaseModel):
    """JWT access + refresh token pair returned on registration, login, or refresh."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in_seconds: int
    user: UserProfile
