"""Password hashing and JWT helpers for API authentication."""

from __future__ import annotations

import hashlib
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from dotenv import load_dotenv

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_JWT_ISSUER = "coldchain-sentinel"
_JWT_ALGORITHM = "HS256"
_PASSWORD_HASHER = PasswordHasher()


class AuthenticationConfigurationError(RuntimeError):
    """Raised when JWT environment configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class JWTSettings:
    secret_key: str
    access_token_expire_minutes: int
    refresh_token_expire_days: int


def get_jwt_settings() -> JWTSettings:
    """Load JWT settings without logging or exposing the configured secret."""
    load_dotenv(_PROJECT_ROOT / ".env", override=False)
    secret_key = os.getenv("JWT_SECRET_KEY", "")
    if len(secret_key) < 32:
        raise AuthenticationConfigurationError(
            "JWT_SECRET_KEY must be set to at least 32 characters."
        )
    raw_expiry = os.getenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", "30")
    try:
        expiry = int(raw_expiry)
    except ValueError:
        raise AuthenticationConfigurationError(
            "JWT_ACCESS_TOKEN_EXPIRE_MINUTES must be a positive integer."
        ) from None
    if expiry < 1:
        raise AuthenticationConfigurationError(
            "JWT_ACCESS_TOKEN_EXPIRE_MINUTES must be a positive integer."
        )
    if expiry > 1440:
        raise AuthenticationConfigurationError(
            "JWT_ACCESS_TOKEN_EXPIRE_MINUTES must not exceed 1440 minutes."
        )
    raw_refresh_days = os.getenv("JWT_REFRESH_TOKEN_EXPIRE_DAYS", "7")
    try:
        refresh_days = int(raw_refresh_days)
    except ValueError:
        raise AuthenticationConfigurationError(
            "JWT_REFRESH_TOKEN_EXPIRE_DAYS must be a positive integer."
        ) from None
    if refresh_days < 1:
        raise AuthenticationConfigurationError(
            "JWT_REFRESH_TOKEN_EXPIRE_DAYS must be a positive integer."
        )
    return JWTSettings(
        secret_key=secret_key,
        access_token_expire_minutes=expiry,
        refresh_token_expire_days=refresh_days,
    )


def hash_password(password: str) -> str:
    """Hash a password using Argon2id through argon2-cffi defaults."""
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a password while treating malformed hashes as non-matches."""
    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except (InvalidHashError, VerificationError, VerifyMismatchError):
        return False


def create_access_token(user_id: int) -> str:
    """Create a signed, expiring access token with a user ID subject."""
    settings = get_jwt_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_expire_minutes),
        "iss": _JWT_ISSUER,
        "token_use": "access",
        "jti": secrets.token_urlsafe(16),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=_JWT_ALGORITHM)


def generate_refresh_token() -> str:
    """Generate an opaque 384-bit refresh credential."""
    return secrets.token_urlsafe(48)


def hash_refresh_token(token: str) -> str:
    """Return the irreversible SHA-256 digest stored for a refresh credential."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def decode_access_token(token: str) -> int:
    """Verify JWT signature, time claims, issuer, token type and numeric subject."""
    settings = get_jwt_settings()
    claims = jwt.decode(
        token,
        settings.secret_key,
        algorithms=[_JWT_ALGORITHM],
        issuer=_JWT_ISSUER,
        options={"require": ["sub", "iat", "exp", "iss", "token_use"]},
    )
    if claims.get("token_use") != "access":
        raise jwt.InvalidTokenError("Token is not an access token")
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject.isdecimal():
        raise jwt.InvalidTokenError("Token subject is invalid")
    return int(subject)
