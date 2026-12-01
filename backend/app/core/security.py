"""Security primitives: Argon2id password hashing and fixed HS256 JWT tokens."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final

import jwt
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import get_settings

JWT_ALGORITHM: Final[str] = "HS256"

_password_hasher = PasswordHasher(type=Type.ID)


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id with a unique random salt."""
    return _password_hasher.hash(password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash without leaking errors."""
    if not plain_password or not password_hash:
        return False
    try:
        return bool(_password_hasher.verify(password_hash, plain_password))
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def create_access_token(
    data: dict[str, Any],
    expires_delta: timedelta | None = None,
) -> str:
    """Create a signed HS256 JWT access token with an explicit UTC exp claim."""
    settings = get_settings()
    to_encode = dict(data)
    now = datetime.now(UTC)
    expire = now + (
        expires_delta if expires_delta is not None else timedelta(minutes=settings.jwt_expire_minutes)
    )
    to_encode.update({"iat": int(now.timestamp()), "exp": int(expire.timestamp())})
    return str(
        jwt.encode(
            to_encode,
            settings.jwt_secret_key,
            algorithm=JWT_ALGORITHM,
        )
    )


def decode_access_token(token: str) -> dict[str, Any]:
    """Decode and validate a signed HS256 JWT access token."""
    settings = get_settings()
    decoded = jwt.decode(
        token,
        settings.jwt_secret_key,
        algorithms=[JWT_ALGORITHM],
        options={"require": ["exp"]},
    )
    return dict(decoded)
