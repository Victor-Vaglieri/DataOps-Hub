"""AES-256-GCM authenticated encryption at rest for data source credentials.

Ciphertext layout:
    [12-byte random nonce][ciphertext][16-byte GCM authentication tag]

AAD (Additional Authenticated Data) binds every ciphertext to its owning
``source_id`` and ``key_version`` so encrypted blobs cannot be replayed across
different data sources or downgraded across key versions.
"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import decode_base64_key_32, get_settings

NONCE_SIZE = 12
TAG_SIZE = 16
MIN_CIPHERTEXT_SIZE = NONCE_SIZE + TAG_SIZE


class CredentialsEncryptionError(ValueError):
    """Raised when credential encryption, decryption, or key lookup fails."""


def _normalize_source_id(source_id: uuid.UUID | str) -> str:
    raw = str(source_id).strip()
    if not raw:
        raise ValueError("source_id must not be empty for AAD binding.")
    try:
        return str(uuid.UUID(raw)).lower()
    except ValueError:
        return raw.lower()


def _build_aad(source_id: uuid.UUID | str, key_version: int) -> bytes:
    normalized = _normalize_source_id(source_id)
    return f"dataops-hub:data_source:{normalized}:v{key_version}".encode()


def _load_keyring() -> tuple[dict[int, str], int]:
    """Load active and optional historical keys indexed by integer version."""
    settings = get_settings()
    active_version = int(settings.credentials_key_version)
    if active_version < 1:
        raise ValueError("credentials_key_version must be >= 1.")

    keyring: dict[int, str] = {}
    previous_raw = settings.credentials_previous_keys_json.strip()
    if previous_raw:
        try:
            parsed = json.loads(previous_raw)
        except json.JSONDecodeError as exc:
            raise ValueError("CREDENTIALS_PREVIOUS_KEYS_JSON must be valid JSON.") from exc
        if not isinstance(parsed, dict):
            raise ValueError("CREDENTIALS_PREVIOUS_KEYS_JSON must be a JSON object mapping version -> key.")
        for ver_str, key_val in parsed.items():
            ver_int = int(ver_str)
            if ver_int < 1:
                raise ValueError("Keyring version numbers must be >= 1.")
            if not isinstance(key_val, str):
                raise ValueError("Keyring values must be base64 strings.")
            keyring[ver_int] = key_val

    keyring[active_version] = settings.credentials_encryption_key
    return keyring, active_version


def _resolve_key(key_version: int | None = None) -> tuple[bytes, int]:
    keyring, active_version = _load_keyring()
    target_version = active_version if key_version is None else int(key_version)
    if target_version < 1:
        raise ValueError("key_version must be >= 1.")

    raw_key = keyring.get(target_version)
    if raw_key is None:
        raise CredentialsEncryptionError(
            f"Credentials encryption key version {target_version} is not configured."
        )

    key_bytes = decode_base64_key_32(raw_key)
    return key_bytes, target_version


def encrypt_credentials(
    credentials: dict[str, Any],
    source_id: uuid.UUID | str,
    *,
    key_version: int | None = None,
) -> tuple[bytes, int]:
    """Encrypt a credentials mapping using AES-256-GCM bound to source_id via AAD."""
    if not isinstance(credentials, dict):
        raise ValueError("credentials must be a dictionary.")

    key_bytes, resolved_version = _resolve_key(key_version)
    plaintext = json.dumps(
        credentials,
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    nonce = os.urandom(NONCE_SIZE)
    aad = _build_aad(source_id, resolved_version)
    encrypted_body = AESGCM(key_bytes).encrypt(nonce, plaintext, aad)
    return nonce + encrypted_body, resolved_version


def decrypt_credentials(
    ciphertext: bytes | bytearray | memoryview,
    source_id: uuid.UUID | str,
    *,
    key_version: int | None = None,
) -> dict[str, Any]:
    """Decrypt AES-256-GCM credentials ciphertext and verify source_id AAD and GCM tag."""
    if not isinstance(ciphertext, (bytes, bytearray, memoryview)):
        raise CredentialsEncryptionError("Ciphertext must be bytes.")

    raw = bytes(ciphertext)
    if len(raw) < MIN_CIPHERTEXT_SIZE:
        raise CredentialsEncryptionError("Ciphertext is empty or truncated.")

    key_bytes, resolved_version = _resolve_key(key_version)
    nonce = raw[:NONCE_SIZE]
    body_and_tag = raw[NONCE_SIZE:]
    aad = _build_aad(source_id, resolved_version)

    try:
        plaintext = AESGCM(key_bytes).decrypt(nonce, body_and_tag, aad)
    except InvalidTag as exc:
        raise CredentialsEncryptionError(
            "Failed to authenticate credentials ciphertext (wrong key, AAD mismatch, or tampered bytes)."
        ) from exc

    try:
        parsed = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CredentialsEncryptionError("Decrypted credentials payload is not valid JSON.") from exc

    if not isinstance(parsed, dict):
        raise CredentialsEncryptionError("Decrypted credentials payload must be a JSON object.")

    return parsed
