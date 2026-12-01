"""Authentication and session schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class LoginRequest(BaseModel):
    """Credentials payload for POST /api/v1/auth/login."""

    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=255)


class UserPublic(BaseModel):
    """Public user representation (never includes password hashes)."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    full_name: str
    role: str


class LoginResponse(BaseModel):
    """Token and user payload returned on successful login."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserPublic


class AuthMeResponse(BaseModel):
    """Current session mode and optional authenticated user."""

    mode: Literal["demo", "admin"]
    user: UserPublic | None


class LogoutResponse(BaseModel):
    """Confirmation payload returned on logout."""

    mode: Literal["demo"] = "demo"
    message: str = "Session cleared; reverted to demo mode."
