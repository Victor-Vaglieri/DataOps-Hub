"""Unit tests for Slice 2 AES-256-GCM credentials encryption at rest and log redaction."""

from __future__ import annotations

import base64
import json
import logging
import uuid

import pytest

from tests.conftest import _clear_settings_cache

# 32-byte deterministic keys encoded in base64 (valid under both standard and urlsafe base64).
TEST_KEY_V1 = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")
TEST_KEY_V2 = base64.b64encode(b"fedcba9876543210fedcba9876543210").decode("ascii")


@pytest.fixture()
def encryption_env(monkeypatch: pytest.MonkeyPatch) -> str:
    """Configure a valid 32-byte base64 CREDENTIALS_ENCRYPTION_KEY in Settings."""
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", TEST_KEY_V1)
    monkeypatch.setenv("CREDENTIALS_KEY_VERSION", "1")
    _clear_settings_cache()
    yield TEST_KEY_V1
    _clear_settings_cache()


class TestAes256GcmCredentialsEncryption:
    """Verify AES-256-GCM roundtrip, random nonce, source_id AAD binding, and tamper detection."""

    def test_encrypt_and_decrypt_roundtrip_with_uuid_and_str_source_id(self, encryption_env: str) -> None:
        from app.core.encryption import decrypt_credentials, encrypt_credentials

        source_uuid = uuid.uuid4()
        payload = {
            "api_key": "sk-live-secret-987654",
            "bearer_token": "tok_abc_123_xyz",
            "custom_header": "valor-com-acento-çñ",
        }

        ciphertext, key_version = encrypt_credentials(payload, source_uuid)

        assert isinstance(ciphertext, bytes), "encrypt_credentials must return bytes ciphertext."
        assert isinstance(key_version, int) and key_version == 1
        # AES-GCM requires at least 12-byte nonce + 16-byte authentication tag.
        assert len(ciphertext) > 28

        # Ciphertext must never contain raw plaintext secret values.
        for secret_value in payload.values():
            assert secret_value.encode("utf-8") not in ciphertext

        # Roundtrip must succeed with both UUID and str representations of source_id.
        assert decrypt_credentials(ciphertext, source_uuid, key_version=key_version) == payload
        assert decrypt_credentials(ciphertext, str(source_uuid), key_version=key_version) == payload

    def test_encrypt_and_decrypt_empty_payload_roundtrip(self, encryption_env: str) -> None:
        from app.core.encryption import decrypt_credentials, encrypt_credentials

        source_id = uuid.uuid4()
        ciphertext, key_version = encrypt_credentials({}, source_id)

        assert isinstance(ciphertext, bytes) and len(ciphertext) >= 28
        assert key_version == 1
        assert decrypt_credentials(ciphertext, source_id, key_version=key_version) == {}

    def test_encrypt_uses_random_nonce_for_identical_payloads(self, encryption_env: str) -> None:
        from app.core.encryption import decrypt_credentials, encrypt_credentials

        source_id = uuid.uuid4()
        payload = {"api_key": "same-secret-value"}

        ct_first, ver_first = encrypt_credentials(payload, source_id)
        ct_second, ver_second = encrypt_credentials(payload, source_id)

        assert ver_first == ver_second == 1
        assert ct_first != ct_second, "Encrypting the same payload twice must produce distinct ciphertexts."
        assert ct_first[:12] != ct_second[:12], "AES-GCM must generate a fresh random nonce per encryption."
        assert decrypt_credentials(ct_first, source_id, key_version=ver_first) == payload
        assert decrypt_credentials(ct_second, source_id, key_version=ver_second) == payload

    def test_decrypt_fails_when_source_id_aad_does_not_match(self, encryption_env: str) -> None:
        from app.core.encryption import decrypt_credentials, encrypt_credentials

        source_id_a = uuid.uuid4()
        source_id_b = uuid.uuid4()
        payload = {"api_key": "bound-to-source-a"}

        ciphertext, key_version = encrypt_credentials(payload, source_id_a)

        with pytest.raises(Exception):
            decrypt_credentials(ciphertext, source_id_b, key_version=key_version)

    @pytest.mark.parametrize("tamper_position", ["nonce", "body", "tag"])
    def test_decrypt_fails_when_any_single_byte_is_tampered(
        self, encryption_env: str, tamper_position: str
    ) -> None:
        from app.core.encryption import decrypt_credentials, encrypt_credentials

        source_id = uuid.uuid4()
        payload = {"api_key": "tamper-sensitive-secret", "header": "X-API-Key"}
        ciphertext, key_version = encrypt_credentials(payload, source_id)

        mutated = bytearray(ciphertext)
        if tamper_position == "nonce":
            idx = 0
        elif tamper_position == "body":
            idx = len(mutated) // 2
        else:
            idx = len(mutated) - 1
        mutated[idx] ^= 0x01

        with pytest.raises(Exception):
            decrypt_credentials(bytes(mutated), source_id, key_version=key_version)

    @pytest.mark.parametrize("bad_ciphertext", [b"", b"short", b"0" * 12, b"0" * 27])
    def test_decrypt_rejects_empty_or_truncated_ciphertext(
        self, encryption_env: str, bad_ciphertext: bytes
    ) -> None:
        from app.core.encryption import decrypt_credentials

        with pytest.raises(Exception):
            decrypt_credentials(bad_ciphertext, uuid.uuid4(), key_version=1)


class TestEncryptionKeyConfigAndRotation:
    """Verify key length validation, key version support, and key mismatch detection."""

    def test_settings_exposes_credentials_encryption_key_and_version(self, encryption_env: str) -> None:
        from app.core.config import get_settings

        settings = get_settings()
        assert settings.credentials_encryption_key == TEST_KEY_V1
        assert hasattr(settings, "credentials_key_version"), (
            "Settings must expose 'credentials_key_version' for versioned key rotation."
        )
        assert settings.credentials_key_version == 1

    def test_decrypt_fails_with_wrong_key_after_unmatched_rotation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.encryption import decrypt_credentials, encrypt_credentials

        monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", TEST_KEY_V1)
        monkeypatch.setenv("CREDENTIALS_KEY_VERSION", "1")
        _clear_settings_cache()

        source_id = uuid.uuid4()
        ciphertext, key_version = encrypt_credentials({"api_key": "rotated-secret"}, source_id)

        # Rotate key without keeping old key active for the same version.
        monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", TEST_KEY_V2)
        _clear_settings_cache()
        try:
            with pytest.raises(Exception):
                decrypt_credentials(ciphertext, source_id, key_version=key_version)
        finally:
            _clear_settings_cache()

    @pytest.mark.parametrize(
        "invalid_key",
        [
            "",
            "not-valid-base64!!!",
            base64.b64encode(b"only-16-bytes!!!").decode("ascii"),
            base64.b64encode(b"too-long-" + b"x" * 40).decode("ascii"),
        ],
    )
    def test_encrypt_rejects_invalid_or_non_32_byte_key(
        self, monkeypatch: pytest.MonkeyPatch, invalid_key: str
    ) -> None:
        from app.core.encryption import encrypt_credentials

        monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", invalid_key)
        _clear_settings_cache()
        try:
            with pytest.raises(ValueError):
                encrypt_credentials({"api_key": "secret"}, uuid.uuid4())
        finally:
            _clear_settings_cache()

    def test_explicit_key_version_mismatch_fails_decryption(self, encryption_env: str) -> None:
        from app.core.encryption import decrypt_credentials, encrypt_credentials

        source_id = uuid.uuid4()
        ciphertext, _ = encrypt_credentials({"api_key": "versioned-secret"}, source_id, key_version=1)

        with pytest.raises(Exception):
            decrypt_credentials(ciphertext, source_id, key_version=99)


class TestStructuredLogCredentialRedaction:
    """Verify structured JSON logs never emit plaintext credentials or encrypted blobs."""

    def test_json_formatter_redacts_source_credentials_and_tokens(self) -> None:
        from app.core.logging import JsonFormatter

        formatter = JsonFormatter()
        sentinel_secret = "sk-never-log-this-secret-12345"
        sentinel_token = "tok_never_log_bearer_99999"

        record = logging.LogRecord(
            name="app.api.v1.sources",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg=f"Testing REST source with Authorization: Bearer {sentinel_token}",
            args=(),
            exc_info=None,
        )
        record.credentials = {"api_key": sentinel_secret}
        record.credentials_encrypted = b"raw-encrypted-bytes-should-be-redacted"
        record.api_key = sentinel_secret

        formatted = formatter.format(record)
        parsed = json.loads(formatted)

        assert sentinel_secret not in formatted
        assert sentinel_token not in formatted
        assert "raw-encrypted-bytes-should-be-redacted" not in formatted
        assert parsed["extra"]["credentials"] == "[REDACTED]"
        assert parsed["extra"]["credentials_encrypted"] == "[REDACTED]"
        assert parsed["extra"]["api_key"] == "[REDACTED]"
