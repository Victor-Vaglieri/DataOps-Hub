"""Unit tests for Slice 2 security hardening (entropy, cross-origin allowlist, deadline, migration)."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import socket
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from alembic.config import Config as AlembicConfig

from alembic import command as alembic_command
from app.core.config import Settings

_STRONG_JWT_SECRET = "k7P9mQ2xL8vR4wN1zB6tH3yF5cD0jS9uE4gA2qW8pX6nV3mK"
_STRONG_ADMIN_PASSWORD = "K9#mV2!qL7xR4wZ8"
_STRONG_AES_KEY = base64.b64encode(
    b"\x91\x4f\xc2\x7b\x18\xe5\x3a\x6d\x0c\xb4\x8e\x29\x57\xd1\xa3\x60"
    b"\xf8\x2e\x75\x9c\x41\xab\x13\x67\xde\x05\x89\x3c\xb2\x4a\xf0\x1d"
).decode("ascii")
_STRONG_AES_KEY_V2 = base64.b64encode(
    b"\x3c\x8a\x19\xe4\x71\x05\xd6\x2f\xb0\x4e\x93\xc8\x17\x6b\xa2\x5d"
    b"\xe9\x04\x7c\xf1\x28\x9b\x63\x4a\xdf\x81\x16\x54\xc7\x30\xbe\x92"
).decode("ascii")

PUBLIC_IP = "93.184.216.34"
PUBLIC_IP_ALT = "93.184.216.35"


def _make_addrinfo(ip_str: str, port: int = 443) -> tuple[Any, ...]:
    ip_obj = ipaddress.ip_address(ip_str)
    if ip_obj.version == 4:
        return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip_str, port))
    return (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip_str, port, 0, 0))


def _mock_dns(monkeypatch: pytest.MonkeyPatch, host_map: dict[str, list[str]]) -> None:
    def _fake_getaddrinfo(
        host: str,
        port: Any,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[tuple[Any, ...]]:
        normalized = str(host).strip("[]").lower()
        resolved_port = int(port) if isinstance(port, (int, str)) and str(port).isdigit() else 443
        if normalized in host_map:
            return [_make_addrinfo(ip, resolved_port) for ip in host_map[normalized]]
        raise socket.gaierror(socket.EAI_NONAME, f"Unmocked host: {normalized}")

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


def _patch_httpx_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    real_client = httpx.Client
    transport = httpx.MockTransport(handler)

    def _client_factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _client_factory)


class _SlowTrickleStream(httpx.SyncByteStream):
    """Stream that sleeps between small chunks to simulate a slow-loris / trickle response."""

    def __init__(self, chunk_delay_s: float, total_chunks: int) -> None:
        self._chunk_delay_s = chunk_delay_s
        self._total_chunks = total_chunks
        self.chunks_yielded = 0

    def __iter__(self) -> Iterator[bytes]:
        for idx in range(self._total_chunks):
            time.sleep(self._chunk_delay_s)
            self.chunks_yielded += 1
            yield b'{"chunk":' + str(idx).encode("ascii") + b"}\n"


class TestProductionEncryptionKeyEntropy:
    """Verify production guardrails enforce byte-level entropy and non-sequential 32-byte AES keys."""

    @pytest.mark.parametrize(
        "weak_raw_bytes",
        [
            b"\x00" * 32,
            b"A" * 32,
            b"AB" * 16,
            b"ABCD" * 8,
            bytes(range(32)),
            bytes(range(31, -1, -1)),
            b"abcdefghijklmnopqrstuvwxyz012345",
        ],
    )
    def test_production_rejects_low_entropy_or_sequential_32_byte_keys(self, weak_raw_bytes: bytes) -> None:
        weak_b64 = base64.b64encode(weak_raw_bytes).decode("ascii")
        with pytest.raises(ValueError, match="CREDENTIALS_ENCRYPTION_KEY"):
            Settings(
                _env_file=None,
                app_env="production",
                jwt_secret_key=_STRONG_JWT_SECRET,
                admin_password=_STRONG_ADMIN_PASSWORD,
                credentials_encryption_key=weak_b64,
                cookie_secure=True,
            )

    def test_production_rejects_low_entropy_previous_key_in_keyring(self) -> None:
        weak_prev = base64.b64encode(b"AB" * 16).decode("ascii")
        with pytest.raises(ValueError, match="CREDENTIALS_PREVIOUS_KEYS_JSON"):
            Settings(
                _env_file=None,
                app_env="production",
                jwt_secret_key=_STRONG_JWT_SECRET,
                admin_password=_STRONG_ADMIN_PASSWORD,
                credentials_encryption_key=_STRONG_AES_KEY,
                credentials_key_version=2,
                credentials_previous_keys_json=json.dumps({"1": weak_prev}),
                cookie_secure=True,
            )

    def test_production_accepts_random_high_entropy_32_byte_keys(self) -> None:
        random_key = base64.b64encode(os.urandom(32)).decode("ascii")
        settings = Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key=_STRONG_JWT_SECRET,
            admin_password=_STRONG_ADMIN_PASSWORD,
            credentials_encryption_key=random_key,
            credentials_key_version=2,
            credentials_previous_keys_json=json.dumps({"1": _STRONG_AES_KEY_V2}),
            cookie_secure=True,
        )
        assert settings.credentials_encryption_key == random_key
        assert settings.credentials_key_version == 2


class TestCrossOriginRedirectHeaderAllowlist:
    """Verify safe_fetch_rest strips ALL custom/credential headers on cross-origin redirects."""

    def test_cross_origin_redirect_strips_custom_and_secret_headers_preserving_safe_allowlist(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.ssrf import safe_fetch_rest

        _mock_dns(
            monkeypatch,
            {
                "api.example.com": [PUBLIC_IP],
                "cdn.example.com": [PUBLIC_IP_ALT],
            },
        )
        seen_headers: list[dict[str, str]] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            seen_headers.append({k.lower(): v for k, v in request.headers.items()})
            if request.url.path == "/v1/start":
                return httpx.Response(302, headers={"Location": "https://cdn.example.com/v1/final"})
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                content=b'{"ok": true}',
            )

        _patch_httpx_transport(monkeypatch, _handler)

        result = safe_fetch_rest(
            "https://api.example.com/v1/start",
            headers={
                "Authorization": "Bearer super-secret-token",
                "Cookie": "session=secret-cookie",
                "X-API-Key": "sk-api-key-123",
                "X-Auth-Token": "tok-custom-auth-456",
                "X-Custom-Secret": "custom-secret-789",
                "Accept": "application/json",
                "User-Agent": "DataOpsHub-Test/2.0",
            },
        )
        assert result.status_code == 200
        assert len(seen_headers) == 2

        first_hop, second_hop = seen_headers
        # Hop 1 (original origin) received all headers.
        assert first_hop["authorization"] == "Bearer super-secret-token"
        assert first_hop["x-api-key"] == "sk-api-key-123"
        assert first_hop["x-auth-token"] == "tok-custom-auth-456"
        assert first_hop["x-custom-secret"] == "custom-secret-789"
        assert first_hop["host"] == "api.example.com"

        # Hop 2 (cross-origin) stripped EVERY credential and custom header.
        for forbidden_header in (
            "authorization",
            "cookie",
            "x-api-key",
            "x-auth-token",
            "x-custom-secret",
        ):
            assert forbidden_header not in second_hop, (
                f"Cross-origin redirect leaked header '{forbidden_header}': {second_hop}"
            )

        # Safe allowlisted headers and updated Host are preserved.
        assert second_hop["accept"] == "application/json"
        assert second_hop["user-agent"] == "DataOpsHub-Test/2.0"
        assert second_hop["host"] == "cdn.example.com"


class TestWallClockTotalTimeout:
    """Verify safe_fetch_rest enforces total_timeout_s across streaming slow-loris responses."""

    def test_slow_streaming_response_aborts_on_wall_clock_deadline(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.ssrf import safe_fetch_rest

        _mock_dns(monkeypatch, {"api.example.com": [PUBLIC_IP]})
        # 20 chunks * 40ms = 800ms total; deadline is 120ms so stream must abort early.
        slow_stream = _SlowTrickleStream(chunk_delay_s=0.04, total_chunks=20)

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                stream=slow_stream,
            )

        _patch_httpx_transport(monkeypatch, _handler)

        started = time.monotonic()
        with pytest.raises(httpx.TimeoutException):
            safe_fetch_rest("https://api.example.com/v1/slow", total_timeout_s=0.12)
        elapsed = time.monotonic() - started

        assert slow_stream.chunks_yielded < 20, (
            f"Slow stream should abort early on deadline; yielded {slow_stream.chunks_yielded}/20 chunks."
        )
        assert elapsed < 0.6, f"Wall-clock deadline took too long to abort ({elapsed:.2f}s)."


class TestMigration0002CredentialPreservation:
    """Verify Alembic 0002 preserves encrypted_credentials on upgrade and restores it on downgrade."""

    def test_upgrade_and_downgrade_preserve_existing_credentials(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend_dir = Path(__file__).resolve().parents[2]
        db_file = tmp_path / "migration_preserve.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)

        alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
        alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
        alembic_cfg.set_main_option("sqlalchemy.url", db_url)

        # 1. Upgrade to 0001_initial_schema
        alembic_command.upgrade(alembic_cfg, "0001_initial_schema")

        engine = sa.create_engine(db_url, future=True)
        source_id = uuid.uuid4()
        now = datetime.now(UTC)
        legacy_secret = "fernet-legacy-encrypted-payload-abc123=="

        try:
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "INSERT INTO data_sources "
                        "(id, slug, name, source_type, description, config_json, "
                        "encrypted_credentials, is_active, created_at, updated_at) "
                        "VALUES (:id, :slug, :name, :source_type, :description, :config_json, "
                        ":encrypted_credentials, :is_active, :created_at, :updated_at)"
                    ),
                    {
                        "id": source_id.hex,
                        "slug": "legacy-rest-source",
                        "name": "Legacy REST Source",
                        "source_type": "rest",
                        "description": "Pre-Slice-2 row",
                        "config_json": '{"url":"https://api.example.com/v1/orders"}',
                        "encrypted_credentials": legacy_secret,
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                )

            # 2. Upgrade to head (0002_slice2_sources_crypto_csv) -> bytes preserved in credentials_encrypted
            alembic_command.upgrade(alembic_cfg, "head")

            with engine.connect() as conn:
                cols = {c["name"] for c in sa.inspect(conn).get_columns("data_sources")}
                assert "credentials_encrypted" in cols
                assert "encrypted_credentials" not in cols

                migrated_blob = conn.execute(
                    sa.text("SELECT credentials_encrypted FROM data_sources WHERE slug = :slug"),
                    {"slug": "legacy-rest-source"},
                ).scalar_one()
                assert bytes(migrated_blob) == legacy_secret.encode("utf-8")

            # 3. Downgrade back to 0001_initial_schema -> text restored in encrypted_credentials
            alembic_command.downgrade(alembic_cfg, "0001_initial_schema")

            with engine.connect() as conn:
                cols_after = {c["name"] for c in sa.inspect(conn).get_columns("data_sources")}
                assert "encrypted_credentials" in cols_after
                assert "credentials_encrypted" not in cols_after

                restored_text = conn.execute(
                    sa.text("SELECT encrypted_credentials FROM data_sources WHERE slug = :slug"),
                    {"slug": "legacy-rest-source"},
                ).scalar_one()
                assert restored_text == legacy_secret
        finally:
            engine.dispose()


class TestDnsWallClockTimeoutAndStrictContentTypes:
    """Verify DNS resolution respects total_timeout_s and Content-Type allows only JSON/CSV."""

    def test_slow_dns_on_first_hop_aborts_within_wall_clock_deadline(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.ssrf import safe_fetch_rest

        def _slow_getaddrinfo(*args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
            time.sleep(0.4)
            return [_make_addrinfo(PUBLIC_IP, 443)]

        monkeypatch.setattr(socket, "getaddrinfo", _slow_getaddrinfo)

        started = time.monotonic()
        with pytest.raises(httpx.TimeoutException):
            safe_fetch_rest("https://slow.example.com/v1/orders", total_timeout_s=0.05)
        elapsed = time.monotonic() - started

        assert elapsed < 0.25, f"First-hop DNS timeout did not abort promptly ({elapsed:.3f}s)."

    def test_slow_dns_on_redirect_hop_aborts_within_wall_clock_deadline(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.ssrf import safe_fetch_rest

        def _redirect_slow_getaddrinfo(
            host: str, port: Any, *args: Any, **kwargs: Any
        ) -> list[tuple[Any, ...]]:
            normalized = str(host).strip("[]").lower()
            if normalized == "api.example.com":
                return [_make_addrinfo(PUBLIC_IP, 443)]
            time.sleep(0.4)
            return [_make_addrinfo(PUBLIC_IP_ALT, 443)]

        monkeypatch.setattr(socket, "getaddrinfo", _redirect_slow_getaddrinfo)

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"Location": "https://slow-cdn.example.com/v1/final"})

        _patch_httpx_transport(monkeypatch, _handler)

        started = time.monotonic()
        with pytest.raises(httpx.TimeoutException):
            safe_fetch_rest("https://api.example.com/v1/start", total_timeout_s=0.06)
        elapsed = time.monotonic() - started

        assert elapsed < 0.25, f"Redirect-hop DNS timeout did not abort promptly ({elapsed:.3f}s)."

    @pytest.mark.parametrize(
        "rejected_content_type",
        [
            "application/problem+json",
            "application/problem+json; charset=utf-8",
            "application/vnd.api+json",
            "application/ld+json",
            "application/csv",
            "application/csv; charset=utf-8",
        ],
    )
    def test_strict_content_type_rejects_plus_json_and_application_csv(
        self, monkeypatch: pytest.MonkeyPatch, rejected_content_type: str
    ) -> None:
        from app.core.ssrf import SSRFBlockedError, safe_fetch_rest

        _mock_dns(monkeypatch, {"api.example.com": [PUBLIC_IP]})

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"Content-Type": rejected_content_type},
                content=b'{"ok": true}',
            )

        _patch_httpx_transport(monkeypatch, _handler)

        with pytest.raises(SSRFBlockedError):
            safe_fetch_rest("https://api.example.com/v1/data")

    @pytest.mark.parametrize(
        ("accepted_header", "expected_media_type", "body"),
        [
            ("application/json; charset=utf-8", "application/json", b'{"ok": true}'),
            ("APPLICATION/JSON", "application/json", b'[{"id": 1}]'),
            ("text/csv; charset=utf-8", "text/csv", b"a,b\n1,2\n"),
            ("Text/CSV", "text/csv", b"a,b\n1,2\n"),
        ],
    )
    def test_strict_content_type_accepts_application_json_and_text_csv(
        self,
        monkeypatch: pytest.MonkeyPatch,
        accepted_header: str,
        expected_media_type: str,
        body: bytes,
    ) -> None:
        from app.core.ssrf import safe_fetch_rest

        _mock_dns(monkeypatch, {"api.example.com": [PUBLIC_IP]})

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"Content-Type": accepted_header},
                content=body,
            )

        _patch_httpx_transport(monkeypatch, _handler)

        result = safe_fetch_rest("https://api.example.com/v1/data")
        assert result.content_type == expected_media_type
        assert result.content == body
