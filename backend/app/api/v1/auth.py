"""Authentication routes: login, logout, and session introspection."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db, get_optional_current_user
from app.core.config import get_settings
from app.core.security import create_access_token, verify_password
from app.db.models import User
from app.schemas.auth import (
    AuthMeResponse,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    UserPublic,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _to_public_user(user: User) -> UserPublic:
    return UserPublic(
        id=str(user.id),
        email=user.email,
        full_name=user.full_name,
        role=user.role,
    )


def _apply_no_store_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> LoginResponse:
    """Authenticate an Admin user, issuing an HS256 JWT and an HttpOnly session cookie."""
    _apply_no_store_headers(response)
    email = payload.email.strip().lower()
    user = db.scalar(select(User).where(User.email == email, User.is_active.is_(True)))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )

    settings = get_settings()
    expires_seconds = settings.jwt_expire_minutes * 60
    access_token = create_access_token(
        data={"sub": user.email, "uid": str(user.id), "role": user.role},
        expires_delta=timedelta(seconds=expires_seconds),
    )

    response.set_cookie(
        key=settings.cookie_name,
        value=access_token,
        max_age=expires_seconds,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )

    return LoginResponse(
        access_token=access_token,
        token_type="bearer",
        expires_in=expires_seconds,
        user=_to_public_user(user),
    )


@router.post("/logout", response_model=LogoutResponse)
def logout(response: Response) -> LogoutResponse:
    """Clear the HttpOnly session cookie and return to Demo Mode."""
    _apply_no_store_headers(response)
    settings = get_settings()
    response.delete_cookie(
        key=settings.cookie_name,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    return LogoutResponse()


@router.get("/me", response_model=AuthMeResponse)
def auth_me(
    response: Response,
    current_user: User | None = Depends(get_optional_current_user),
) -> AuthMeResponse:
    """Return active operating mode ('demo' or 'admin') and authenticated user if any."""
    _apply_no_store_headers(response)
    if current_user is None:
        return AuthMeResponse(mode="demo", user=None)
    return AuthMeResponse(
        mode="admin" if current_user.role == "admin" else "demo",
        user=_to_public_user(current_user),
    )
