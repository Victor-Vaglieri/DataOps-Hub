"""Unit tests covering Slice 1 security hardening and partial queue index DDL."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateIndex

from app.core.config import Settings
from app.core.security import JWT_ALGORITHM, decode_access_token
from app.db.models import JobQueue
from app.main import create_app
from tests.conftest import TEST_ADMIN_EMAIL, TEST_ADMIN_PASSWORD, _clear_settings_cache

_STRONG_PROD_JWT_SECRET = "k7P9mQ2xL8vR4wN1zB6tH3yF5cD0jS9uE4gA2qW8pX6nV3mK"
_STRONG_PROD_ADMIN_PASSWORD = "K9#mV2!qL7xR4wZ8"
_STRONG_PROD_ENCRYPTION_KEY = base64.b64encode(
    b"\x91\x4f\xc2\x7b\x18\xe5\x3a\x6d\x0c\xb4\x8e\x29\x57\xd1\xa3\x60"
    b"\xf8\x2e\x75\x9c\x41\xab\x13\x67\xde\x05\x89\x3c\xb2\x4a\xf0\x1d"
).decode("ascii")


def _b64url(data: dict[str, Any]) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class TestJwtFixedAlgorithm:
    """Ensure JWT verification strictly enforces fixed HS256 algorithm."""

    def test_jwt_algorithm_is_fixed_to_hs256_and_not_configurable(self) -> None:
        assert JWT_ALGORITHM == "HS256"
        settings = Settings(_env_file=None)
        assert not hasattr(settings, "jwt_algorithm")

    def test_decode_rejects_hs384_and_none_algorithm_tokens(self, test_env: dict[str, str]) -> None:
        exp = int((datetime.now(UTC) + timedelta(minutes=15)).timestamp())
        hs384_token = jwt.encode(
            {"sub": TEST_ADMIN_EMAIL, "role": "admin", "exp": exp},
            test_env["JWT_SECRET_KEY"],
            algorithm="HS384",
        )
        with pytest.raises(jwt.InvalidAlgorithmError):
            decode_access_token(hs384_token)

        unsigned_token = (
            f"{_b64url({'alg': 'none', 'typ': 'JWT'})}.{_b64url({'sub': TEST_ADMIN_EMAIL, 'exp': exp})}."
        )
        with pytest.raises(jwt.InvalidTokenError):
            decode_access_token(unsigned_token)


class TestProductionSecurityGuardrails:
    """Verify Settings blocks weak/placeholder secrets, insecure cookies, and CORS '*'."""

    @pytest.mark.parametrize(
        "weak_secret",
        [
            "short-secret",
            "change-me-use-at-least-32-random-bytes-in-prod",
            "a" * 32,
            "ab" * 16,
            "0123456789abcdefghijklmnopQRSTUV",
            "abcdefghij9K8mL7nP6qR5sT4uV3wX2y",
        ],
    )
    def test_production_rejects_weak_or_low_entropy_jwt_secret(self, weak_secret: str) -> None:
        with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
            Settings(
                _env_file=None,
                app_env="production",
                jwt_secret_key=weak_secret,
                admin_password=_STRONG_PROD_ADMIN_PASSWORD,
                cookie_secure=True,
            )

    @pytest.mark.parametrize(
        "weak_password",
        [
            "ChangeMeAdmin123!",
            "short",
            "aaaaaaaaaaaa",
            "123456789012",
            "abcdefghijkl",
            "Qwerty!98765432",
            "MyPassword!98765",
            "SuperAdmin!98765",
        ],
    )
    def test_production_rejects_weak_or_placeholder_admin_password(self, weak_password: str) -> None:
        with pytest.raises(ValueError, match="ADMIN_PASSWORD"):
            Settings(
                _env_file=None,
                app_env="production",
                jwt_secret_key=_STRONG_PROD_JWT_SECRET,
                admin_password=weak_password,
                cookie_secure=True,
            )

    def test_production_rejects_cookie_secure_false(self) -> None:
        with pytest.raises(ValueError, match="COOKIE_SECURE"):
            Settings(
                _env_file=None,
                app_env="production",
                jwt_secret_key=_STRONG_PROD_JWT_SECRET,
                admin_password=_STRONG_PROD_ADMIN_PASSWORD,
                cookie_secure=False,
            )

    def test_production_accepts_high_entropy_secret_and_strong_password(self) -> None:
        settings = Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key=_STRONG_PROD_JWT_SECRET,
            admin_password=_STRONG_PROD_ADMIN_PASSWORD,
            credentials_encryption_key=_STRONG_PROD_ENCRYPTION_KEY,
            cookie_secure=True,
        )
        assert settings.app_env == "production"
        assert settings.cookie_secure is True

    def test_cors_wildcard_rejected_in_settings_and_create_app(self, monkeypatch: pytest.MonkeyPatch) -> None:
        with pytest.raises(ValueError, match="Wildcard"):
            Settings(_env_file=None, cors_origins=["*"])

        with pytest.raises(ValueError, match="Wildcard"):
            Settings(_env_file=None, cors_origins="http://localhost:3000,*")

        monkeypatch.setenv("CORS_ORIGINS", "*")
        _clear_settings_cache()
        try:
            with pytest.raises(ValueError, match="Wildcard"):
                create_app()
        finally:
            monkeypatch.delenv("CORS_ORIGINS", raising=False)
            _clear_settings_cache()


class TestAuthNoStoreHeaders:
    """Verify auth responses emit Cache-Control: no-store and Pragma: no-cache."""

    def test_auth_endpoints_set_no_store_and_no_cache_headers(self, seeded_client: Any) -> None:
        login_resp = seeded_client.post(
            "/api/v1/auth/login",
            json={"email": TEST_ADMIN_EMAIL, "password": TEST_ADMIN_PASSWORD},
        )
        assert login_resp.status_code == 200
        assert login_resp.headers.get("cache-control") == "no-store"
        assert login_resp.headers.get("pragma") == "no-cache"

        me_resp = seeded_client.get("/api/v1/auth/me")
        assert me_resp.status_code == 200
        assert me_resp.headers.get("cache-control") == "no-store"
        assert me_resp.headers.get("pragma") == "no-cache"

        logout_resp = seeded_client.post("/api/v1/auth/logout")
        assert logout_resp.status_code == 200
        assert logout_resp.headers.get("cache-control") == "no-store"
        assert logout_resp.headers.get("pragma") == "no-cache"


class TestJobQueuePartialIndex:
    """Verify job_queue defines a real partial index idx_job_queue_claim WHERE status = 'QUEUED'."""

    def test_sqlalchemy_model_emits_partial_index_ddl(self) -> None:
        indexes = {idx.name: idx for idx in JobQueue.__table__.indexes}
        assert "idx_job_queue_claim" in indexes

        claim_idx = indexes["idx_job_queue_claim"]
        pg_ddl = str(CreateIndex(claim_idx).compile(dialect=postgresql.dialect()))
        sqlite_ddl = str(CreateIndex(claim_idx).compile(dialect=sqlite.dialect()))

        for ddl in (pg_ddl, sqlite_ddl):
            assert "idx_job_queue_claim" in ddl
            assert "priority DESC" in ddl
            assert "available_at ASC" in ddl
            assert "WHERE status = 'QUEUED'" in ddl

    def test_initial_migration_defines_partial_job_queue_claim_index(self, repo_root: Path) -> None:
        migration_path = repo_root / "backend/alembic/versions/0001_initial_schema.py"
        content = migration_path.read_text(encoding="utf-8")

        assert "idx_job_queue_claim" in content
        assert "priority DESC" in content
        assert "available_at ASC" in content
        assert "postgresql_where=sa.text(\"status = 'QUEUED'\")" in content
        assert "sqlite_where=sa.text(\"status = 'QUEUED'\")" in content

    def test_sqlite_engine_persists_partial_index_sql(self, db_engine: Any) -> None:
        if not str(db_engine.url).startswith("sqlite"):
            pytest.skip("SQLite sqlite_master DDL inspection only applies to SQLite test engines.")

        with db_engine.connect() as conn:
            index_sql = conn.execute(
                sa.text("SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_job_queue_claim'")
            ).scalar_one()

        assert index_sql is not None
        assert "WHERE status = 'QUEUED'" in index_sql
