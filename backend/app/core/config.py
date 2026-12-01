"""Application settings powered by pydantic-settings with production guardrails."""

from __future__ import annotations

import math
from collections import Counter
from functools import lru_cache
from typing import Annotated

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_PLACEHOLDER_MARKERS = (
    "change-me",
    "changeme",
    "dev-",
    "dev_",
    "placeholder",
    "example",
    "insecure",
    "default",
    "secret-key",
    "test-secret",
    "admin123",
    "password123",
)

_WEAK_PASSWORD_MARKERS = (
    *_PLACEHOLDER_MARKERS,
    "123456",
    "qwerty",
    "password",
    "admin",
)

_TRIVIAL_SEQUENCES = (
    "0123456789",
    "9876543210",
    "abcdefghij",
    "qwertyuiop",
)


def _contains_placeholder(value: str) -> bool:
    lowered = value.strip().lower()
    return any(marker in lowered for marker in _PLACEHOLDER_MARKERS)


def _contains_weak_password_marker(value: str) -> bool:
    lowered = value.strip().lower()
    return any(marker in lowered for marker in _WEAK_PASSWORD_MARKERS)


def _contains_trivial_sequence(value: str) -> bool:
    lowered = value.strip().lower()
    return any(seq in lowered for seq in _TRIVIAL_SEQUENCES)


def _shannon_entropy(value: str) -> float:
    """Compute Shannon entropy in bits per character."""
    if not value:
        return 0.0
    length = len(value)
    counts = Counter(value)
    return -sum((count / length) * math.log2(count / length) for count in counts.values())


def _password_class_count(value: str) -> int:
    """Count how many of the 4 character classes (lower, upper, digit, symbol) are present."""
    classes = 0
    if any(ch.islower() for ch in value):
        classes += 1
    if any(ch.isupper() for ch in value):
        classes += 1
    if any(ch.isdigit() for ch in value):
        classes += 1
    if any(not ch.isalnum() for ch in value):
        classes += 1
    return classes


class Settings(BaseSettings):
    """Typed environment settings for API and Worker processes."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    app_name: str = "DataOps Hub API"
    app_version: str = "0.1.0"
    app_env: str = Field(
        default="development",
        validation_alias=AliasChoices("app_env", "environment"),
    )

    database_url: str = (
        "postgresql+psycopg://dataops:change-me-local-postgres-password@127.0.0.1:5432/dataops_hub"
    )

    jwt_secret_key: str = "change-me-use-at-least-32-random-bytes-in-prod"
    jwt_expire_minutes: int = 60
    cookie_name: str = "access_token"
    cookie_secure: bool = False
    credentials_encryption_key: str = "change-me-fernet-key-for-source-credentials"

    admin_email: str = "admin@dataopshub.local"
    admin_password: str = "ChangeMeAdmin123!"

    ai_provider: str = "mock"
    gemini_model: str = "gemini-2.5-flash"
    gemini_api_key: str = ""

    log_level: str = "INFO"
    log_format: str = "json"
    cors_origins: Annotated[str | list[str], NoDecode] = "http://127.0.0.1:3000,http://localhost:3000"

    worker_heartbeat_stale_seconds: int = 90
    worker_poll_interval_seconds: int = 15

    @property
    def cors_origin_list(self) -> list[str]:
        """Return normalized list of allowed CORS origins."""
        if isinstance(self.cors_origins, list):
            return [str(origin).strip() for origin in self.cors_origins if str(origin).strip()]
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @model_validator(mode="after")
    def _validate_security_posture(self) -> Settings:
        """Enforce safe CORS origins always and strong non-placeholder secrets in production."""
        if any(origin == "*" for origin in self.cors_origin_list):
            raise ValueError(
                "Wildcard '*' is forbidden in cors_origins because allow_credentials=True is enabled."
            )

        if self.app_env.strip().lower() in {"production", "prod"}:
            secret = self.jwt_secret_key.strip()
            if (
                len(secret) < 32
                or _contains_placeholder(secret)
                or _contains_trivial_sequence(secret)
                or len(set(secret)) < 10
                or _shannon_entropy(secret) < 3.0
            ):
                raise ValueError(
                    "JWT_SECRET_KEY must be at least 32 characters, non-placeholder, "
                    "non-sequential, and high-entropy (>= 10 unique chars and >= 3.0 bits/char) "
                    "in production."
                )

            pwd = self.admin_password.strip()
            if (
                len(pwd) < 12
                or _contains_weak_password_marker(pwd)
                or _contains_trivial_sequence(pwd)
                or len(set(pwd)) < 8
                or _password_class_count(pwd) < 3
            ):
                raise ValueError(
                    "ADMIN_PASSWORD must be at least 12 characters, non-placeholder, "
                    "with at least 8 unique characters and 3 character classes in production."
                )

            if not self.cookie_secure:
                raise ValueError("COOKIE_SECURE must be True in production.")

        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance (supports cache_clear in tests)."""
    return Settings()
