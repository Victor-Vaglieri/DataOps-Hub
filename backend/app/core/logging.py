"""Structured JSON logging with sensitive-field redaction."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

SENSITIVE_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "admin_password",
        "token",
        "access_token",
        "refresh_token",
        "bearer_token",
        "authorization",
        "cookie",
        "set-cookie",
        "secret",
        "client_secret",
        "x_client_secret",
        "jwt_secret_key",
        "api_key",
        "x_api_key",
        "x-api-key",
        "gemini_api_key",
        "private_key",
        "credentials",
        "credentials_encrypted",
        "encrypted_credentials",
        "credentials_encryption_key",
        "credentials_previous_keys_json",
    }
)

_BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_BASIC_PATTERN = re.compile(r"(Basic\s+)[A-Za-z0-9+/=]+", re.IGNORECASE)
_REDACTED = "[REDACTED]"


def redact_sensitive(value: Any) -> Any:
    """Recursively mask sensitive keys and auth tokens in structured payloads."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_lower = str(key).lower()
            if key_lower in SENSITIVE_KEYS or any(
                marker in key_lower
                for marker in ("password", "secret", "token", "api_key", "authorization", "private_key")
            ):
                sanitized[str(key)] = _REDACTED
            else:
                sanitized[str(key)] = redact_sensitive(item)
        return sanitized
    if isinstance(value, list):
        return [redact_sensitive(item) for item in value]
    if isinstance(value, str):
        masked = _BEARER_PATTERN.sub(r"\1" + _REDACTED, value)
        return _BASIC_PATTERN.sub(r"\1" + _REDACTED, masked)
    return value


class JsonFormatter(logging.Formatter):
    """Render log records as single-line JSON objects with redacted metadata."""

    _RESERVED_ATTRS = frozenset(
        {
            "args",
            "asctime",
            "created",
            "exc_info",
            "exc_text",
            "filename",
            "funcName",
            "levelname",
            "levelno",
            "lineno",
            "module",
            "msecs",
            "message",
            "msg",
            "name",
            "pathname",
            "process",
            "processName",
            "relativeCreated",
            "stack_info",
            "thread",
            "threadName",
            "taskName",
        }
    )

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive(record.getMessage()),
        }
        extras = {
            key: value
            for key, value in record.__dict__.items()
            if key not in self._RESERVED_ATTRS and not key.startswith("_")
        }
        if extras:
            payload["extra"] = redact_sensitive(extras)
        if record.exc_info:
            payload["exception"] = redact_sensitive(self.formatException(record.exc_info))
        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(level: str = "INFO", log_format: str = "json") -> None:
    """Configure root logger for structured JSON or readable text output."""
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))

    handler = logging.StreamHandler()
    if log_format.lower() == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))

    root_logger.handlers.clear()
    root_logger.addHandler(handler)
