"""Application settings powered by pydantic-settings with production guardrails."""

from __future__ import annotations

import base64
import binascii
import json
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

# 32-byte development-only key ("dev-only-change-me-32-byte-key!!").
# Valid length for local Docker Compose dev, strictly rejected in production.
_DEV_DEFAULT_CREDENTIALS_KEY = "ZGV2LW9ubHktY2hhbmdlLW1lLTMyLWJ5dGUta2V5ISE="

_MIN_KEY_UNIQUE_BYTES = 12
_MIN_KEY_BYTE_ENTROPY = 3.5
_MAX_MONOTONIC_BYTE_RUN = 8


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


def _bytes_shannon_entropy(data: bytes) -> float:
    """Compute Shannon entropy in bits per byte over raw key material."""
    if not data:
        return 0.0
    length = len(data)
    counts = Counter(data)
    return -sum((count / length) * math.log2(count / length) for count in counts.values())


def _has_trivial_byte_sequence(data: bytes) -> bool:
    """Detect ascending/descending/constant byte runs (e.g., range(32), range(31,-1,-1), ASCII runs)."""
    if len(data) < _MAX_MONOTONIC_BYTE_RUN:
        return False

    run_len = 1
    prev_diff: int | None = None
    for idx in range(1, len(data)):
        diff = data[idx] - data[idx - 1]
        if diff in (-1, 0, 1) and (prev_diff is None or diff == prev_diff):
            run_len += 1
            prev_diff = diff
            if run_len >= _MAX_MONOTONIC_BYTE_RUN:
                return True
        else:
            prev_diff = diff if diff in (-1, 0, 1) else None
            run_len = 2 if prev_diff is not None else 1
    return False


def _validate_production_aes_key(raw_key: str, label: str) -> bytes:
    """Enforce non-placeholder, 32-byte base64, high byte-entropy, non-sequential AES-256 key."""
    cleaned = raw_key.strip()
    if not cleaned or _contains_placeholder(cleaned):
        raise ValueError(f"{label} must be a valid non-placeholder 32-byte base64 key in production.")

    key_bytes = decode_base64_key_32(cleaned)

    try:
        decoded_text = key_bytes.decode("utf-8")
    except UnicodeDecodeError:
        decoded_text = ""

    if decoded_text and (_contains_placeholder(decoded_text) or _contains_trivial_sequence(decoded_text)):
        raise ValueError(f"{label} must not use placeholder or trivial ASCII sequences in production.")

    unique_bytes = len(set(key_bytes))
    byte_entropy = _bytes_shannon_entropy(key_bytes)
    if (
        unique_bytes < _MIN_KEY_UNIQUE_BYTES
        or byte_entropy < _MIN_KEY_BYTE_ENTROPY
        or _has_trivial_byte_sequence(key_bytes)
    ):
        raise ValueError(
            f"{label} must contain high-entropy non-sequential 32-byte key material "
            f"(>= {_MIN_KEY_UNIQUE_BYTES} distinct byte values and >= {_MIN_KEY_BYTE_ENTROPY} bits/byte) "
            "in production."
        )
    return key_bytes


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


def decode_base64_key_32(raw_key: str) -> bytes:
    """Decode a standard or urlsafe base64 string and enforce exact 32-byte AES-256 length."""
    cleaned = raw_key.strip()
    if not cleaned:
        raise ValueError("CREDENTIALS_ENCRYPTION_KEY must not be empty.")

    try:
        if "-" in cleaned or "_" in cleaned:
            normalized = cleaned.replace("-", "+").replace("_", "/")
            key_bytes = base64.b64decode(normalized, validate=True)
        else:
            key_bytes = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("CREDENTIALS_ENCRYPTION_KEY must be valid base64.") from exc

    if len(key_bytes) != 32:
        raise ValueError(
            f"CREDENTIALS_ENCRYPTION_KEY must decode to exactly 32 bytes (got {len(key_bytes)} bytes)."
        )
    return key_bytes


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
    app_version: str = "0.5.0"
    app_env: str = Field(
        default="development",
        validation_alias=AliasChoices("app_env", "environment"),
    )

    database_url: str = (
        "postgresql+psycopg://dataops:change-me-local-postgres-password@127.0.0.1:5432/dataops_hub"
    )
    db_pool_size: int = Field(default=3, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    db_pool_recycle_seconds: int = Field(default=300, ge=30)
    db_pool_disable_prepares: bool = False

    jwt_secret_key: str = "change-me-use-at-least-32-random-bytes-in-prod"
    jwt_expire_minutes: int = 60
    cookie_name: str = "access_token"
    cookie_secure: bool = False

    credentials_encryption_key: str = _DEV_DEFAULT_CREDENTIALS_KEY
    credentials_key_version: int = 1
    credentials_previous_keys_json: str = Field(
        default="",
        validation_alias=AliasChoices(
            "credentials_previous_keys_json",
            "credentials_encryption_previous_keys",
        ),
    )

    admin_email: str = "admin@dataopshub.local"
    admin_password: str = "ChangeMeAdmin123!"
    seed_anchor_time: str | None = None

    ai_provider: str = "mock"
    gemini_model: str = "gemini-2.5-flash"
    gemini_api_key: str = ""

    log_level: str = "INFO"
    log_format: str = "json"
    cors_origins: Annotated[str | list[str], NoDecode] = "http://127.0.0.1:3000,http://localhost:3000"

    embedded_worker: bool = False
    worker_heartbeat_stale_seconds: int = 90
    worker_poll_interval_seconds: int = 3
    worker_heartbeat_interval_seconds: int = 15
    worker_lease_seconds: int = 60
    worker_chunk_size: int = 500
    worker_load_batch_size: int = 200

    demo_trigger_rate_limit_max_requests: int = 10
    demo_trigger_rate_limit_window_seconds: int = 60
    admin_trigger_rate_limit_max_requests: int = 60
    admin_trigger_rate_limit_window_seconds: int = 60

    demo_assistant_rate_limit_max_requests: int = 15
    demo_assistant_rate_limit_window_seconds: int = 60
    admin_assistant_rate_limit_max_requests: int = 60
    admin_assistant_rate_limit_window_seconds: int = 60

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

        if self.credentials_key_version < 1:
            raise ValueError("CREDENTIALS_KEY_VERSION must be >= 1.")

        normalized_provider = self.ai_provider.strip().lower()
        if normalized_provider not in {"mock", "gemini"}:
            raise ValueError("AI_PROVIDER must be 'mock' or 'gemini'.")
        self.ai_provider = normalized_provider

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

            _validate_production_aes_key(self.credentials_encryption_key, "CREDENTIALS_ENCRYPTION_KEY")

            previous_raw = self.credentials_previous_keys_json.strip()
            if previous_raw:
                try:
                    parsed_prev = json.loads(previous_raw)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        "CREDENTIALS_PREVIOUS_KEYS_JSON must be valid JSON in production."
                    ) from exc
                if not isinstance(parsed_prev, dict):
                    raise ValueError(
                        "CREDENTIALS_PREVIOUS_KEYS_JSON must map version -> base64 key in production."
                    )
                for ver_label, prev_key in parsed_prev.items():
                    if not isinstance(prev_key, str):
                        raise ValueError(
                            f"CREDENTIALS_PREVIOUS_KEYS_JSON[{ver_label!r}] must be a base64 string."
                        )
                    _validate_production_aes_key(
                        prev_key,
                        f"CREDENTIALS_PREVIOUS_KEYS_JSON[{ver_label!r}]",
                    )

        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance (supports cache_clear in tests)."""
    return Settings()
