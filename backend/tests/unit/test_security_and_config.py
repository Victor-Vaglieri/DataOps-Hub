"""Unit tests for Slice 1 configuration (Settings) and security primitives (Argon2id + JWT)."""

from __future__ import annotations

from datetime import timedelta

import pytest


class TestSettingsConfig:
    """Verify app.core.config.Settings and get_settings() defaults and env overrides."""

    def test_settings_defaults_match_approved_slice1_contract(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.core.config import Settings, get_settings

        monkeypatch.delenv("GEMINI_MODEL", raising=False)
        monkeypatch.delenv("AI_PROVIDER", raising=False)
        if hasattr(get_settings, "cache_clear"):
            get_settings.cache_clear()

        settings = Settings(_env_file=None)
        assert settings.gemini_model == "gemini-2.5-flash"
        assert settings.ai_provider == "mock"

        for required_attr in ("jwt_secret_key", "admin_email", "admin_password"):
            assert hasattr(settings, required_attr), f"Settings must expose '{required_attr}'."

        cached_settings = get_settings()
        assert isinstance(cached_settings, Settings)

    def test_settings_respect_environment_overrides(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.core.config import get_settings

        monkeypatch.setenv("AI_PROVIDER", "gemini")
        monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-pro")
        monkeypatch.setenv("JWT_SECRET_KEY", "override-secret-key-for-testing-32bytes")
        monkeypatch.setenv("ADMIN_EMAIL", "ops-admin@example.com")
        monkeypatch.setenv("ADMIN_PASSWORD", "SuperSecretPass!99")
        if hasattr(get_settings, "cache_clear"):
            get_settings.cache_clear()

        settings = get_settings()
        assert settings.ai_provider == "gemini"
        assert settings.gemini_model == "gemini-2.5-pro"
        assert settings.jwt_secret_key == "override-secret-key-for-testing-32bytes"
        assert settings.admin_email == "ops-admin@example.com"
        assert settings.admin_password == "SuperSecretPass!99"

        if hasattr(get_settings, "cache_clear"):
            get_settings.cache_clear()


class TestPasswordHashing:
    """Verify Argon2id password hashing and verification in app.core.security."""

    def test_hash_password_uses_argon2id_and_salts_uniquely(self) -> None:
        from app.core.security import hash_password, verify_password

        plain = "DataOps#StrongPass2026"
        hashed_first = hash_password(plain)
        hashed_second = hash_password(plain)

        assert isinstance(hashed_first, str)
        assert hashed_first.startswith("$argon2id$"), "Password hashes must use Argon2id ($argon2id$...)."
        assert hashed_first != plain
        assert hashed_first != hashed_second, "Each password hash must use a unique random salt."
        assert verify_password(plain, hashed_first) is True
        assert verify_password(plain, hashed_second) is True

    def test_verify_password_rejects_wrong_or_malformed_inputs(self) -> None:
        from app.core.security import hash_password, verify_password

        hashed = hash_password("CorrectPassword!1")
        assert verify_password("WrongPassword!1", hashed) is False
        assert verify_password("", hashed) is False
        assert verify_password("CorrectPassword!1", "not-a-valid-argon2-hash") is False


class TestJwtTokens:
    """Verify JWT creation and validation in app.core.security."""

    def test_create_and_decode_access_token_roundtrip(self, test_env: dict[str, str]) -> None:
        from app.core.security import create_access_token, decode_access_token

        token = create_access_token(
            {"sub": "admin@dataopshub.local", "role": "admin"},
            expires_delta=timedelta(minutes=30),
        )
        assert isinstance(token, str) and token.count(".") == 2

        payload = decode_access_token(token)
        assert payload["sub"] == "admin@dataopshub.local"
        assert payload["role"] == "admin"
        assert "exp" in payload

    def test_decode_access_token_rejects_expired_token(self, test_env: dict[str, str]) -> None:
        from app.core.security import create_access_token, decode_access_token

        expired_token = create_access_token(
            {"sub": "admin@dataopshub.local", "role": "admin"},
            expires_delta=timedelta(seconds=-10),
        )
        with pytest.raises(Exception):
            decode_access_token(expired_token)

    def test_decode_access_token_rejects_tampered_and_malformed_tokens(
        self, test_env: dict[str, str]
    ) -> None:
        from app.core.security import create_access_token, decode_access_token

        token = create_access_token({"sub": "admin@dataopshub.local", "role": "admin"})
        header, body, sig = token.split(".")
        tampered_sig = ("A" if sig[0] != "A" else "B") + sig[1:]
        tampered_token = f"{header}.{body}.{tampered_sig}"

        with pytest.raises(Exception):
            decode_access_token(tampered_token)

        with pytest.raises(Exception):
            decode_access_token("not.a.valid.jwt")
