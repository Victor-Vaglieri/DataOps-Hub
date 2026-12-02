"""Strict LLM context and audit sanitizer: strips raw row snapshots, secrets, and PII."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any
from uuid import UUID

_DROP_KEYS: frozenset[str] = frozenset(
    {
        "raw_snapshot",
        "raw_payload_json",
        "raw_payload",
        "credentials_encrypted",
        "encrypted_credentials",
        "password_hash",
        "content_bytes",
    }
)

_SAFE_KEY_EXCEPTIONS: frozenset[str] = frozenset(
    {
        "token_usage",
        "token_usage_json",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "prompt_token_count",
        "candidates_token_count",
        "total_token_count",
    }
)

_REDACT_EXACT_KEYS: frozenset[str] = frozenset(
    {
        "authorization",
        "api_key",
        "apikey",
        "x_api_key",
        "x-api-key",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "auth_token",
        "bearer",
        "secret",
        "client_secret",
        "password",
        "passwd",
        "pwd",
        "credentials",
        "private_key",
        "cookie",
        "set_cookie",
        "set-cookie",
        "cpf",
        "customer_cpf",
        "ssn",
    }
)

_REDACT_KEY_MARKERS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "authorization",
    "credential",
    "private_key",
    "cookie",
    "cpf",
    "ssn",
)

_STRING_REDACTION_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # Bearer / Basic tokens (including JWTs)
    (re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+"), r"\1 [REDACTED]"),
    # Inline Authorization header without Bearer/Basic prefix
    (
        re.compile(r"(?i)\b(Authorization)\s*:\s*(?!Bearer\s+\[REDACTED\]|Basic\s+\[REDACTED\])[^\s,;\"']+"),
        r"\1: [REDACTED]",
    ),
    # Inline key=value or key: value secret assignments
    (
        re.compile(
            r"(?i)\b(api[_-]?key|x-api-key|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
            r"token|password|passwd|secret|client[_-]?secret|cpf)\s*[:=]\s*[^\s,;\"'()\[\]{}]+"
        ),
        r"\1=[REDACTED]",
    ),
    # URL userinfo credentials (https://user:pass@host)
    (re.compile(r"(?i)([a-z][a-z0-9+.-]*://)([^/\s@]+)@"), r"\1[REDACTED]@"),
    # Formatted Brazilian CPF: 123.456.789-01
    (re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b"), "[REDACTED_CPF]"),
    # Unformatted 11-digit CPF (guarded so UUID hex groups and longer IDs are preserved)
    (re.compile(r"(?<![A-Za-z0-9-])\d{11}(?![A-Za-z0-9-])"), "[REDACTED_CPF]"),
    # Email addresses
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
)


def _normalize_key(key: Any) -> str:
    return str(key).strip().lower().replace("-", "_")


def _should_drop_key(key: Any) -> bool:
    return _normalize_key(key) in _DROP_KEYS


def _should_redact_key(key: Any) -> bool:
    norm = _normalize_key(key)
    if norm in _SAFE_KEY_EXCEPTIONS:
        return False
    if norm in _REDACT_EXACT_KEYS:
        return True
    if norm.endswith("_token") or norm.startswith("token_"):
        return True
    return any(marker in norm for marker in _REDACT_KEY_MARKERS)


def _sanitize_string(value: str) -> str:
    cleaned = value
    for pattern, replacement in _STRING_REDACTION_RULES:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def sanitize_for_llm(data: Any) -> Any:
    """Recursively strip raw snapshots and redact secrets/PII without mutating caller input."""
    if data is None or isinstance(data, (bool, int, float)):
        return data
    if isinstance(data, UUID):
        return str(data)
    if isinstance(data, (datetime, date)):
        return data.isoformat()
    if isinstance(data, (bytes, bytearray, memoryview)):
        return "[REDACTED_BYTES]"
    if isinstance(data, str):
        return _sanitize_string(data)
    if isinstance(data, dict):
        sanitized_dict: dict[str, Any] = {}
        for raw_key, raw_val in data.items():
            key_str = str(raw_key)
            if _should_drop_key(key_str):
                continue
            if _should_redact_key(key_str):
                sanitized_dict[key_str] = "[REDACTED]"
            else:
                sanitized_dict[key_str] = sanitize_for_llm(raw_val)
        return sanitized_dict
    if isinstance(data, list):
        return [sanitize_for_llm(item) for item in data]
    if isinstance(data, tuple):
        return [sanitize_for_llm(item) for item in data]
    if isinstance(data, set):
        return [sanitize_for_llm(item) for item in sorted(data, key=str)]
    return _sanitize_string(str(data))


def sanitize_history(
    history: list[dict[str, Any]] | None,
    *,
    max_turns: int = 10,
    max_chars_per_message: int = 1000,
) -> list[dict[str, str]]:
    """Bound and sanitize chat history turns to respect 512 MB RAM and privacy budgets."""
    if not history:
        return []
    bounded = history[-max(1, max_turns) :]
    cleaned_turns: list[dict[str, str]] = []
    for item in bounded:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "user").strip().lower()
        if role not in {"user", "assistant"}:
            role = "user"
        raw_content = item.get("content")
        if not isinstance(raw_content, str):
            continue
        sanitized_content = str(sanitize_for_llm(raw_content)).strip()
        if not sanitized_content:
            continue
        if len(sanitized_content) > max_chars_per_message:
            sanitized_content = sanitized_content[: max_chars_per_message - 3].rstrip() + "..."
        cleaned_turns.append({"role": role, "content": sanitized_content})
    return cleaned_turns
