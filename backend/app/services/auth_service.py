"""Authentication, bcrypt password hashing, JWT tokens, and FastAPI ownership guards."""

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from uuid import uuid4

import bcrypt
from fastapi import Depends, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.exceptions import AppError
from app.models.auth import RefreshTokenRecord, UserRecord
from app.schemas.auth import TokenResponse, UserProfile
from app.schemas.ingestion import RepositoryMetadata
from app.services.repository_store import RepositoryStoreProtocol

_BEARER_SCHEME = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    """Hash a plaintext password securely with bcrypt."""
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash safely."""
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except Exception:
        return False


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _user_record_to_profile(row: UserRecord) -> UserProfile:
    created = row.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return UserProfile(
        user_id=row.user_id,
        email=row.email,
        username=row.username,
        is_active=row.is_active,
        created_at=created,
    )


class AuthService:
    """User registration, authentication, JWT issuance, and refresh token rotation."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory

    def _issue_access_token(self, user: UserProfile) -> tuple[str, int]:
        now = datetime.now(timezone.utc)
        expires_delta = timedelta(minutes=self._settings.jwt_access_token_expire_minutes)
        exp = now + expires_delta
        payload = {
            "sub": user.user_id,
            "username": user.username,
            "type": "access",
            "iat": int(now.timestamp()),
            "exp": int(exp.timestamp()),
            "jti": uuid4().hex,
        }
        token = jwt.encode(
            payload,
            self._settings.jwt_secret_key.get_secret_value(),
            algorithm=self._settings.jwt_algorithm,
        )
        return token, int(expires_delta.total_seconds())

    def decode_access_token(self, token: str) -> dict:
        """Decode and validate an access JWT token."""
        try:
            payload = jwt.decode(
                token,
                self._settings.jwt_secret_key.get_secret_value(),
                algorithms=[self._settings.jwt_algorithm],
            )
            if payload.get("type") != "access" or not payload.get("sub"):
                raise AppError(
                    message="Invalid authentication token.",
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    error_code="invalid_token",
                )
            return payload
        except jwt.ExpiredSignatureError as exc:
            raise AppError(
                message="Authentication token has expired.",
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="token_expired",
            ) from exc
        except jwt.InvalidTokenError as exc:
            raise AppError(
                message="Invalid authentication token.",
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="invalid_token",
            ) from exc

    def _register_sync(self, email: str, username: str, password: str) -> TokenResponse:
        now = datetime.now(timezone.utc)
        pw_hash = hash_password(password)
        raw_refresh = secrets.token_urlsafe(48)
        refresh_hash = _hash_token(raw_refresh)

        with self._session_factory() as session:
            dup = session.execute(
                select(UserRecord).where(
                    or_(UserRecord.email == email.lower(), UserRecord.username == username)
                )
            ).scalar_one_or_none()
            if dup is not None:
                raise AppError(
                    message="An account with this email or username already exists.",
                    status_code=status.HTTP_409_CONFLICT,
                    error_code="user_already_exists",
                )

            user_row = UserRecord(
                user_id=uuid4().hex,
                email=email.lower(),
                username=username,
                password_hash=pw_hash,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            session.add(user_row)
            session.flush()

            refresh_row = RefreshTokenRecord(
                token_id=uuid4().hex,
                user_id=user_row.user_id,
                token_hash=refresh_hash,
                expires_at=now + timedelta(days=self._settings.jwt_refresh_token_expire_days),
                created_at=now,
            )
            session.add(refresh_row)
            session.commit()
            profile = _user_record_to_profile(user_row)

        access_token, expires_in = self._issue_access_token(profile)
        return TokenResponse(
            access_token=access_token,
            refresh_token=raw_refresh,
            expires_in_seconds=expires_in,
            user=profile,
        )

    async def register(self, email: str, username: str, password: str) -> TokenResponse:
        """Create a new user account when registration is enabled."""
        if not self._settings.auth_allow_registration:
            raise AppError(
                message="User registration is disabled.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="registration_disabled",
            )
        return await asyncio.to_thread(self._register_sync, email, username, password)

    def _login_sync(self, identifier: str, password: str) -> TokenResponse:
        now = datetime.now(timezone.utc)
        cleaned = identifier.strip()
        raw_refresh = secrets.token_urlsafe(48)
        refresh_hash = _hash_token(raw_refresh)

        with self._session_factory() as session:
            user_row = session.execute(
                select(UserRecord).where(
                    or_(
                        UserRecord.email == cleaned.lower(),
                        UserRecord.username == cleaned,
                    )
                )
            ).scalar_one_or_none()
            if (
                user_row is None
                or not user_row.is_active
                or not verify_password(password, user_row.password_hash)
            ):
                raise AppError(
                    message="Invalid credentials.",
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    error_code="invalid_credentials",
                )

            refresh_row = RefreshTokenRecord(
                token_id=uuid4().hex,
                user_id=user_row.user_id,
                token_hash=refresh_hash,
                expires_at=now + timedelta(days=self._settings.jwt_refresh_token_expire_days),
                created_at=now,
            )
            session.add(refresh_row)
            session.commit()
            profile = _user_record_to_profile(user_row)

        access_token, expires_in = self._issue_access_token(profile)
        return TokenResponse(
            access_token=access_token,
            refresh_token=raw_refresh,
            expires_in_seconds=expires_in,
            user=profile,
        )

    async def login(self, identifier: str, password: str) -> TokenResponse:
        """Verify user password and issue fresh access/refresh tokens."""
        return await asyncio.to_thread(self._login_sync, identifier, password)

    def _refresh_sync(self, raw_refresh: str) -> TokenResponse:
        now = datetime.now(timezone.utc)
        token_hash = _hash_token(raw_refresh)
        new_raw_refresh = secrets.token_urlsafe(48)
        new_hash = _hash_token(new_raw_refresh)

        with self._session_factory() as session:
            token_row = session.execute(
                select(RefreshTokenRecord).where(RefreshTokenRecord.token_hash == token_hash)
            ).scalar_one_or_none()
            if token_row is None or token_row.revoked_at is not None:
                raise AppError(
                    message="Refresh token is invalid or revoked.",
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    error_code="invalid_refresh_token",
                )
            expires = token_row.expires_at
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if expires <= now:
                raise AppError(
                    message="Refresh token has expired.",
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    error_code="refresh_token_expired",
                )

            user_row = session.get(UserRecord, token_row.user_id)
            if user_row is None or not user_row.is_active:
                raise AppError(
                    message="User account is inactive.",
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    error_code="inactive_user",
                )

            # Rotate refresh token atomically
            token_row.revoked_at = now
            session.add(
                RefreshTokenRecord(
                    token_id=uuid4().hex,
                    user_id=user_row.user_id,
                    token_hash=new_hash,
                    expires_at=now + timedelta(days=self._settings.jwt_refresh_token_expire_days),
                    created_at=now,
                )
            )
            session.commit()
            profile = _user_record_to_profile(user_row)

        access_token, expires_in = self._issue_access_token(profile)
        return TokenResponse(
            access_token=access_token,
            refresh_token=new_raw_refresh,
            expires_in_seconds=expires_in,
            user=profile,
        )

    async def refresh(self, raw_refresh: str) -> TokenResponse:
        """Rotate a valid refresh token for a fresh access/refresh token pair."""
        return await asyncio.to_thread(self._refresh_sync, raw_refresh)

    def _revoke_sync(self, raw_refresh: str, user_id: str) -> None:
        now = datetime.now(timezone.utc)
        token_hash = _hash_token(raw_refresh)
        with self._session_factory() as session:
            row = session.execute(
                select(RefreshTokenRecord).where(
                    RefreshTokenRecord.token_hash == token_hash,
                    RefreshTokenRecord.user_id == user_id,
                )
            ).scalar_one_or_none()
            if row is not None and row.revoked_at is None:
                row.revoked_at = now
                session.commit()

    async def logout(self, raw_refresh: str, user_id: str) -> None:
        """Revoke the supplied refresh token."""
        await asyncio.to_thread(self._revoke_sync, raw_refresh, user_id)

    def _get_user_sync(self, user_id: str) -> UserProfile | None:
        with self._session_factory() as session:
            row = session.get(UserRecord, user_id)
            if row is None or not row.is_active:
                return None
            return _user_record_to_profile(row)

    async def get_user_by_id(self, user_id: str) -> UserProfile | None:
        return await asyncio.to_thread(self._get_user_sync, user_id)


def get_auth_service(request: Request) -> AuthService:
    """Resolve AuthService from application state."""
    return request.app.state.auth_service


async def get_current_user_optional(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER_SCHEME),
) -> UserProfile | None:
    """Return authenticated user if Bearer token supplied, else None (rejects invalid tokens)."""
    settings: Settings = request.app.state.settings
    auth_service: AuthService = request.app.state.auth_service

    if credentials is None:
        if settings.auth_required:
            raise AppError(
                message="Authentication credentials were not provided.",
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="authentication_required",
            )
        return None

    payload = auth_service.decode_access_token(credentials.credentials)
    user = await auth_service.get_user_by_id(str(payload["sub"]))
    if user is None:
        raise AppError(
            message="Authenticated user no longer exists or is inactive.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_user",
        )
    request.state.user_id = user.user_id
    return user


async def get_current_user_required(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER_SCHEME),
) -> UserProfile:
    """Strictly require a valid authenticated user regardless of dev auth_required mode."""
    if credentials is None:
        raise AppError(
            message="Authentication credentials were not provided.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="authentication_required",
        )
    auth_service: AuthService = request.app.state.auth_service
    payload = auth_service.decode_access_token(credentials.credentials)
    user = await auth_service.get_user_by_id(str(payload["sub"]))
    if user is None:
        raise AppError(
            message="Authenticated user no longer exists or is inactive.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_user",
        )
    request.state.user_id = user.user_id
    return user


async def require_repository_ownership(
    repository_id: str,
    *,
    current_user: UserProfile | None,
    repository_store: RepositoryStoreProtocol,
) -> RepositoryMetadata:
    """Enforce repository existence and user-level isolation across all repository endpoints."""
    meta = await repository_store.get_repository_metadata(repository_id)
    if meta is None:
        raise AppError(
            message=f"Repository '{repository_id}' was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="repository_not_found",
        )

    owner_id = meta.owner_user_id
    caller_id = current_user.user_id if current_user is not None else None
    if owner_id != caller_id:
        raise AppError(
            message=f"Access denied for repository '{repository_id}'.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="repository_access_denied",
        )
    return meta
