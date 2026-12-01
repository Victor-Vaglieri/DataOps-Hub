"""Shared FastAPI dependencies for DB sessions and Bearer/Cookie authentication."""

from __future__ import annotations

import jwt
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import decode_access_token
from app.db.models import User
from app.db.session import get_db

__all__ = ["get_db", "get_optional_current_user", "require_admin"]


def _extract_token(request: Request) -> str | None:
    """Extract JWT from Authorization Bearer header first, then HttpOnly cookie."""
    auth_header = request.headers.get("Authorization")
    if auth_header is not None:
        parts = auth_header.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
        return ""

    settings = get_settings()
    cookie_token = request.cookies.get(settings.cookie_name)
    if cookie_token:
        return cookie_token.strip()
    return None


def get_optional_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User | None:
    """Resolve authenticated user from Bearer token or cookie; return None in Demo Mode."""
    token = _extract_token(request)
    if not token:
        return None

    try:
        payload = decode_access_token(token)
    except jwt.InvalidTokenError:
        return None

    subject = payload.get("sub")
    if not isinstance(subject, str) or not subject:
        return None

    user = db.scalar(select(User).where(User.email == subject.lower(), User.is_active.is_(True)))
    return user


def require_admin(
    current_user: User | None = Depends(get_optional_current_user),
) -> User:
    """Guard admin-only endpoints (401 if unauthenticated, 403 if non-admin)."""
    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required.",
        )
    return current_user
