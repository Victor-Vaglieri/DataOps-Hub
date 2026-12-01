"""Integration tests for Slice 2 Sources API (/api/v1/sources), CSV uploads, SSRF, and encryption."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import logging
import socket
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from tests.conftest import _clear_settings_cache, extract_items

TWO_MB = 2 * 1024 * 1024
PUBLIC_IP = "93.184.216.34"
PUBLIC_IP_ALT = "93.184.216.35"
TEST_ENCRYPTION_KEY = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")

SENTINEL_API_KEY = "sk-super-secret-do-not-leak-998877"
SENTINEL_CLIENT_SECRET = "sec-ultra-private-token-445566"

SAMPLE_CSV_BYTES = (
    b"order_id,customer_email,amount,currency,status,order_date\n"
    b"ORD-2001,ana@example.com,150.50,BRL,paid,2026-11-01T10:00:00Z\n"
    b"ORD-2002,bruno@example.com,89.90,BRL,shipped,2026-11-02T11:30:00Z\n"
    b"ORD-2003,carla@example.com,320.00,USD,delivered,2026-11-03T15:45:00Z\n"
)

SECOND_CSV_BYTES = (
    b"order_id,customer_email,amount,currency,status,order_date\n"
    b"ORD-3001,diego@example.com,499.00,EUR,paid,2026-11-04T09:15:00Z\n"
)


@pytest.fixture(autouse=True)
def _configure_slice2_encryption_env(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Ensure a valid 32-byte base64 AES-256-GCM key is active for every Slice 2 integration test."""
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)
    monkeypatch.setenv("CREDENTIALS_KEY_VERSION", "1")
    _clear_settings_cache()
    yield
    _clear_settings_cache()


def _make_addrinfo(ip_str: str, port: int = 443) -> tuple[Any, ...]:
    ip_obj = ipaddress.ip_address(ip_str)
    if ip_obj.version == 4:
        return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip_str, port))
    return (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip_str, port, 0, 0))


@pytest.fixture()
def mock_dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Deterministically mock socket.getaddrinfo for public and internal test hosts."""
    host_map: dict[str, list[str]] = {
        "api.example.com": [PUBLIC_IP],
        "partner.example.com": [PUBLIC_IP_ALT],
        "internal.evil.example": ["127.0.0.1"],
        "metadata.evil.example": ["169.254.169.254"],
        "localhost": ["127.0.0.1", "::1"],
    }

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
            ips = host_map[normalized]
            if not ips:
                raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
            return [_make_addrinfo(ip, resolved_port) for ip in ips]
        try:
            ipaddress.ip_address(normalized)
        except ValueError as exc:
            raise socket.gaierror(socket.EAI_NONAME, f"Unmocked host: {normalized}") from exc
        return [_make_addrinfo(normalized, resolved_port)]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    return host_map


def _patch_httpx_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    """Inject httpx.MockTransport into httpx.Client and httpx.AsyncClient."""
    real_client = httpx.Client
    real_async_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    def _client_factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    def _async_client_factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _client_factory)
    monkeypatch.setattr(httpx, "AsyncClient", _async_client_factory)


@contextmanager
def _capture_structured_logs() -> Generator[list[str], None, None]:
    """Capture formatted JSON log lines emitted during an API call."""
    from app.core.logging import JsonFormatter

    captured: list[str] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(self.format(record))

    handler = _ListHandler()
    handler.setFormatter(JsonFormatter())
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)
    try:
        yield captured
    finally:
        root_logger.removeHandler(handler)


@pytest.fixture()
def viewer_headers(seeded_db: Any) -> dict[str, str]:
    """Create an authenticated non-admin user and return Bearer headers for 403 RBAC checks."""
    from app.core.security import create_access_token, hash_password
    from app.db.models import User

    viewer_email = "viewer@dataopshub.local"
    viewer = seeded_db.scalar(sa.select(User).where(User.email == viewer_email))
    if viewer is None:
        viewer = User(
            email=viewer_email,
            password_hash=hash_password("ViewerPass#2026!"),
            full_name="Read-Only Viewer",
            role="viewer",
            is_active=True,
        )
        seeded_db.add(viewer)
        seeded_db.commit()

    token = create_access_token({"sub": viewer_email, "role": "viewer"})
    return {"Authorization": f"Bearer {token}"}


def _assert_active_csv_upload_shape(upload_meta: dict[str, Any]) -> None:
    """Validate active_csv_upload metadata schema and ensure raw bytes are never leaked."""
    for required_field in ("id", "filename", "size_bytes", "sha256", "uploaded_at"):
        assert required_field in upload_meta, f"active_csv_upload missing '{required_field}'."
    assert upload_meta["id"]
    assert isinstance(upload_meta["filename"], str) and upload_meta["filename"]
    assert isinstance(upload_meta["size_bytes"], int) and upload_meta["size_bytes"] > 0
    assert isinstance(upload_meta["sha256"], str) and len(upload_meta["sha256"]) == 64
    assert upload_meta["uploaded_at"] is not None
    assert "content_bytes" not in upload_meta, "API response must never expose 'content_bytes'."


class TestSourcesReadEndpoints:
    """Verify GET /api/v1/sources and GET /api/v1/sources/{id} in Demo and Admin modes."""

    def test_list_and_get_sources_accessible_in_demo_and_admin_modes(
        self, seeded_client: Any, admin_headers: dict[str, str]
    ) -> None:
        seeded_client.cookies.clear()

        demo_list_resp = seeded_client.get("/api/v1/sources")
        assert demo_list_resp.status_code == 200
        demo_items = extract_items(demo_list_resp.json())
        assert len(demo_items) >= 3, "Seeded DB must expose the demo data sources."

        admin_list_resp = seeded_client.get("/api/v1/sources", headers=admin_headers)
        assert admin_list_resp.status_code == 200
        admin_items = extract_items(admin_list_resp.json())
        assert len(admin_items) == len(demo_items)

        for item in demo_items:
            assert "id" in item and item["id"]
            assert "has_credentials" in item and isinstance(item["has_credentials"], bool)
            assert "credential_keys" in item and isinstance(item["credential_keys"], list)
            assert "active_csv_upload" in item
            assert "credentials_encrypted" not in item
            assert "encrypted_credentials" not in item
            if item["active_csv_upload"] is not None:
                _assert_active_csv_upload_shape(item["active_csv_upload"])

        first_id = demo_items[0]["id"]
        demo_detail = seeded_client.get(f"/api/v1/sources/{first_id}")
        assert demo_detail.status_code == 200
        assert demo_detail.json()["id"] == first_id

        admin_detail = seeded_client.get(f"/api/v1/sources/{first_id}", headers=admin_headers)
        assert admin_detail.status_code == 200
        assert admin_detail.json()["id"] == first_id

    def test_get_nonexistent_source_returns_404(self, seeded_client: Any) -> None:
        seeded_client.cookies.clear()
        response = seeded_client.get(f"/api/v1/sources/{uuid.uuid4()}")
        assert response.status_code == 404


class TestSourcesCreateUpdateDelete:
    """Verify RBAC, AES-256-GCM credential persistence, SSRF validation, and demo seed protection."""

    def test_create_source_blocked_in_demo_mode_and_for_non_admin_user(
        self,
        seeded_client: Any,
        viewer_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        seeded_client.cookies.clear()
        rest_payload = {
            "name": "Unauthorized REST Source",
            "source_type": "rest",
            "config": {"url": "https://api.example.com/v1/orders"},
        }
        csv_payload = {
            "name": "Unauthorized CSV Source",
            "source_type": "csv",
            "config": {"delimiter": ",", "encoding": "utf-8"},
        }

        assert seeded_client.post("/api/v1/sources", json=rest_payload).status_code == 401
        assert seeded_client.post("/api/v1/sources", json=csv_payload).status_code == 401
        assert (
            seeded_client.post("/api/v1/sources", json=rest_payload, headers=viewer_headers).status_code
            == 403
        )

    def test_admin_creates_valid_csv_source(self, seeded_client: Any, admin_headers: dict[str, str]) -> None:
        response = seeded_client.post(
            "/api/v1/sources",
            headers=admin_headers,
            json={
                "name": "Custom Orders CSV",
                "source_type": "csv",
                "description": "Upload gerenciado de pedidos customizados",
                "config": {"delimiter": ",", "encoding": "utf-8"},
            },
        )
        assert response.status_code == 201, f"Expected 201, got {response.status_code}: {response.text}"
        data = response.json()
        assert data["id"]
        assert data["name"] == "Custom Orders CSV"
        assert data["source_type"] == "csv"
        assert data["has_credentials"] is False
        assert data["credential_keys"] == []
        assert data["active_csv_upload"] is None

    def test_admin_creates_valid_rest_source_encrypts_credentials_and_never_leaks_secrets(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        db_engine: Any,
        mock_dns: dict[str, list[str]],
    ) -> None:
        with _capture_structured_logs() as log_lines:
            create_resp = seeded_client.post(
                "/api/v1/sources",
                headers=admin_headers,
                json={
                    "name": "Partner Orders REST API",
                    "source_type": "rest",
                    "description": "Connector REST autenticado",
                    "config": {"url": "https://api.example.com/v1/orders", "method": "GET"},
                    "credentials": {
                        "api_key": SENTINEL_API_KEY,
                        "x_client_secret": SENTINEL_CLIENT_SECRET,
                    },
                },
            )

        assert create_resp.status_code == 201, (
            f"Expected 201 creating valid REST source, got {create_resp.status_code}: {create_resp.text}"
        )
        created = create_resp.json()
        source_id = created["id"]

        assert created["source_type"] == "rest"
        assert created["has_credentials"] is True
        assert sorted(created["credential_keys"]) == ["api_key", "x_client_secret"]
        assert SENTINEL_API_KEY not in create_resp.text
        assert SENTINEL_CLIENT_SECRET not in create_resp.text

        # Secrets must never appear in GET list or detail responses.
        list_resp = seeded_client.get("/api/v1/sources", headers=admin_headers)
        detail_resp = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers)
        assert list_resp.status_code == 200
        assert detail_resp.status_code == 200
        for resp_text in (list_resp.text, detail_resp.text):
            assert SENTINEL_API_KEY not in resp_text
            assert SENTINEL_CLIENT_SECRET not in resp_text

        # Secrets must never appear in structured JSON logs.
        combined_logs = "\n".join(log_lines)
        assert SENTINEL_API_KEY not in combined_logs
        assert SENTINEL_CLIENT_SECRET not in combined_logs

        # Verify credentials are stored as encrypted AES-256-GCM bytes in credentials_encrypted.
        data_sources_tbl = sa.table(
            "data_sources",
            sa.column("id", sa.Uuid),
            sa.column("credentials_encrypted"),
            sa.column("credentials_key_version"),
        )
        with db_engine.connect() as conn:
            row = conn.execute(
                sa.select(
                    data_sources_tbl.c.credentials_encrypted,
                    data_sources_tbl.c.credentials_key_version,
                ).where(data_sources_tbl.c.id == uuid.UUID(source_id))
            ).one()

        encrypted_blob, key_version = row[0], row[1]
        assert isinstance(encrypted_blob, (bytes, bytearray, memoryview))
        raw_bytes = bytes(encrypted_blob)
        assert len(raw_bytes) > 28
        assert int(key_version) >= 1
        assert SENTINEL_API_KEY.encode("utf-8") not in raw_bytes
        assert SENTINEL_CLIENT_SECRET.encode("utf-8") not in raw_bytes

    @pytest.mark.parametrize(
        "blocked_url",
        [
            "http://127.0.0.1/admin",
            "https://127.0.0.1/admin",
            "https://169.254.169.254/latest/meta-data/",
            "http://169.254.169.254/latest/meta-data/",
            "https://10.0.0.1/internal",
            "https://internal.evil.example/v1/data",
            "https://user:pass@api.example.com/v1/data",
            "https://api.example.com:6379/",
        ],
    )
    def test_admin_creating_rest_source_with_internal_or_ssrf_url_is_rejected(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        blocked_url: str,
    ) -> None:
        response = seeded_client.post(
            "/api/v1/sources",
            headers=admin_headers,
            json={
                "name": "SSRF Probe Source",
                "source_type": "rest",
                "config": {"url": blocked_url},
            },
        )
        assert response.status_code in (400, 422), (
            f"SSRF URL '{blocked_url}' must be rejected with 400/422, "
            f"got {response.status_code}: {response.text}"
        )

    def test_patch_source_requires_admin_updates_fields_and_revalidates_ssrf(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        create_resp = seeded_client.post(
            "/api/v1/sources",
            headers=admin_headers,
            json={
                "name": "Patchable REST Source",
                "source_type": "rest",
                "config": {"url": "https://api.example.com/v1/items"},
                "credentials": {"api_key": SENTINEL_API_KEY},
            },
        )
        assert create_resp.status_code == 201
        source_id = create_resp.json()["id"]

        # Demo mode cannot PATCH.
        seeded_client.cookies.clear()
        unauth_resp = seeded_client.patch(f"/api/v1/sources/{source_id}", json={"name": "Hacked"})
        assert unauth_resp.status_code == 401

        # Admin can update name, status (is_active), config, and credentials.
        rotated_secret = "sk-rotated-new-secret-776655"
        update_resp = seeded_client.patch(
            f"/api/v1/sources/{source_id}",
            headers=admin_headers,
            json={
                "name": "Updated REST Source",
                "is_active": False,
                "config": {"url": "https://partner.example.com/v2/items"},
                "credentials": {"bearer_token": rotated_secret},
            },
        )
        assert update_resp.status_code == 200, update_resp.text
        updated = update_resp.json()
        assert updated["name"] == "Updated REST Source"
        assert updated["is_active"] is False
        assert updated["has_credentials"] is True
        assert updated["credential_keys"] == ["bearer_token"]
        assert rotated_secret not in update_resp.text

        # PATCH changing URL to an internal SSRF target must be rejected and preserve previous URL.
        ssrf_patch = seeded_client.patch(
            f"/api/v1/sources/{source_id}",
            headers=admin_headers,
            json={"config": {"url": "https://169.254.169.254/latest/meta-data/"}},
        )
        assert ssrf_patch.status_code in (400, 422), ssrf_patch.text

        refreshed = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        assert "169.254.169.254" not in str(refreshed)

    def test_delete_source_requires_admin_blocks_demo_seed_and_deletes_custom(
        self, seeded_client: Any, admin_headers: dict[str, str]
    ) -> None:
        # Locate a seeded demo source (is_demo_seed=True).
        sources = extract_items(seeded_client.get("/api/v1/sources", headers=admin_headers).json())
        demo_sources = [src for src in sources if src.get("is_demo_seed") is True]
        assert demo_sources, "Seeded demo sources must be flagged with is_demo_seed=True."
        demo_source_id = demo_sources[0]["id"]

        # Demo mode cannot DELETE.
        seeded_client.cookies.clear()
        assert seeded_client.delete(f"/api/v1/sources/{demo_source_id}").status_code == 401

        # Admin deleting a demo-seeded source MUST be blocked with 403.
        blocked_delete = seeded_client.delete(f"/api/v1/sources/{demo_source_id}", headers=admin_headers)
        assert blocked_delete.status_code == 403, (
            f"Deleting is_demo_seed=True source must return 403, got {blocked_delete.status_code}"
        )
        assert seeded_client.get(f"/api/v1/sources/{demo_source_id}").status_code == 200

        # Admin creates and deletes a custom source without linked pipelines.
        custom_resp = seeded_client.post(
            "/api/v1/sources",
            headers=admin_headers,
            json={"name": "Disposable CSV", "source_type": "csv", "config": {"delimiter": ","}},
        )
        assert custom_resp.status_code == 201
        custom_id = custom_resp.json()["id"]

        delete_resp = seeded_client.delete(f"/api/v1/sources/{custom_id}", headers=admin_headers)
        assert delete_resp.status_code in (200, 204)
        assert seeded_client.get(f"/api/v1/sources/{custom_id}").status_code == 404


class TestCsvUploadEndpoint:
    """Verify POST /api/v1/sources/{id}/upload-csv persistence, rotation, size limit, and validation."""

    def _create_csv_source(self, seeded_client: Any, admin_headers: dict[str, str]) -> str:
        resp = seeded_client.post(
            "/api/v1/sources",
            headers=admin_headers,
            json={"name": "Upload Target CSV", "source_type": "csv", "config": {"delimiter": ","}},
        )
        assert resp.status_code == 201
        return str(resp.json()["id"])

    def test_upload_csv_requires_admin(self, seeded_client: Any, admin_headers: dict[str, str]) -> None:
        source_id = self._create_csv_source(seeded_client, admin_headers)
        seeded_client.cookies.clear()

        response = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-csv",
            files={"file": ("orders.csv", SAMPLE_CSV_BYTES, "text/csv")},
        )
        assert response.status_code == 401

    def test_upload_valid_csv_persists_metadata_and_deactivates_previous_upload(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        db_engine: Any,
    ) -> None:
        source_id = self._create_csv_source(seeded_client, admin_headers)
        expected_sha1 = hashlib.sha256(SAMPLE_CSV_BYTES).hexdigest()
        expected_sha2 = hashlib.sha256(SECOND_CSV_BYTES).hexdigest()

        first_resp = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-csv",
            headers=admin_headers,
            files={"file": ("orders_v1.csv", SAMPLE_CSV_BYTES, "text/csv")},
        )
        assert first_resp.status_code in (200, 201), first_resp.text
        assert "content_bytes" not in first_resp.text

        detail_after_first = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        upload_v1 = detail_after_first["active_csv_upload"]
        assert upload_v1 is not None
        _assert_active_csv_upload_shape(upload_v1)
        assert upload_v1["filename"] == "orders_v1.csv"
        assert upload_v1["size_bytes"] == len(SAMPLE_CSV_BYTES)
        assert upload_v1["sha256"] == expected_sha1

        # Upload a second CSV to the same source -> must become active and deactivate v1.
        second_resp = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-csv",
            headers=admin_headers,
            files={"file": ("orders_v2.csv", SECOND_CSV_BYTES, "text/csv")},
        )
        assert second_resp.status_code in (200, 201), second_resp.text

        detail_after_second = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        upload_v2 = detail_after_second["active_csv_upload"]
        assert upload_v2 is not None
        _assert_active_csv_upload_shape(upload_v2)
        assert upload_v2["id"] != upload_v1["id"]
        assert upload_v2["filename"] == "orders_v2.csv"
        assert upload_v2["size_bytes"] == len(SECOND_CSV_BYTES)
        assert upload_v2["sha256"] == expected_sha2

        # Verify database rows in source_csv_uploads: 2 total rows, exactly 1 with is_active=True.
        uploads_tbl = sa.table(
            "source_csv_uploads",
            sa.column("id", sa.Uuid),
            sa.column("data_source_id", sa.Uuid),
            sa.column("filename"),
            sa.column("size_bytes"),
            sa.column("is_active"),
            sa.column("content_bytes"),
        )
        with db_engine.connect() as conn:
            rows = conn.execute(
                sa.select(
                    uploads_tbl.c.id,
                    uploads_tbl.c.filename,
                    uploads_tbl.c.size_bytes,
                    uploads_tbl.c.is_active,
                    uploads_tbl.c.content_bytes,
                ).where(uploads_tbl.c.data_source_id == uuid.UUID(source_id))
            ).all()

        assert len(rows) == 2
        active_rows = [r for r in rows if bool(r[3]) is True]
        inactive_rows = [r for r in rows if bool(r[3]) is False]
        assert len(active_rows) == 1
        assert len(inactive_rows) == 1
        assert active_rows[0][1] == "orders_v2.csv"
        assert bytes(active_rows[0][4]) == SECOND_CSV_BYTES
        assert inactive_rows[0][1] == "orders_v1.csv"

    def test_upload_csv_rejects_file_larger_than_2mb_with_413(
        self, seeded_client: Any, admin_headers: dict[str, str]
    ) -> None:
        source_id = self._create_csv_source(seeded_client, admin_headers)
        oversized = b"col1,col2\n" + (b"a" * (TWO_MB + 1 - len(b"col1,col2\n")))
        assert len(oversized) == TWO_MB + 1

        response = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-csv",
            headers=admin_headers,
            files={"file": ("too_large.csv", oversized, "text/csv")},
        )
        assert response.status_code == 413, (
            f"CSV > 2 MB must return 413, got {response.status_code}: {response.text}"
        )

    @pytest.mark.parametrize(
        ("filename", "raw_bytes"),
        [
            ("empty.csv", b""),
            ("whitespace.csv", b"   \n\t\n"),
            ("invalid_utf8.csv", b"order_id,amount\n\xff\xfe\x80\x81,100\n"),
        ],
    )
    def test_upload_csv_rejects_empty_or_invalid_utf8_with_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        filename: str,
        raw_bytes: bytes,
    ) -> None:
        source_id = self._create_csv_source(seeded_client, admin_headers)
        response = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-csv",
            headers=admin_headers,
            files={"file": (filename, raw_bytes, "text/csv")},
        )
        assert response.status_code == 422, (
            f"Invalid CSV '{filename}' must return 422, got {response.status_code}: {response.text}"
        )

    def test_upload_csv_to_rest_source_is_rejected(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        rest_resp = seeded_client.post(
            "/api/v1/sources",
            headers=admin_headers,
            json={
                "name": "REST Source Rejecting CSV",
                "source_type": "rest",
                "config": {"url": "https://api.example.com/v1/orders"},
            },
        )
        assert rest_resp.status_code == 201
        rest_id = rest_resp.json()["id"]

        upload_resp = seeded_client.post(
            f"/api/v1/sources/{rest_id}/upload-csv",
            headers=admin_headers,
            files={"file": ("orders.csv", SAMPLE_CSV_BYTES, "text/csv")},
        )
        assert upload_resp.status_code in (400, 422), (
            f"Uploading CSV to a REST source must return 400/422, got {upload_resp.status_code}"
        )


class TestSourceConnectivityTestEndpoint:
    """Verify POST /api/v1/sources/{id}/test for CSV and REST sources with SSRF and secret safety."""

    def test_test_source_requires_admin(self, seeded_client: Any, admin_headers: dict[str, str]) -> None:
        sources = extract_items(seeded_client.get("/api/v1/sources", headers=admin_headers).json())
        source_id = sources[0]["id"]

        seeded_client.cookies.clear()
        response = seeded_client.post(f"/api/v1/sources/{source_id}/test")
        assert response.status_code == 401

    def test_test_csv_source_reads_persisted_upload_updates_status_and_returns_schema(
        self, seeded_client: Any, admin_headers: dict[str, str]
    ) -> None:
        create_resp = seeded_client.post(
            "/api/v1/sources",
            headers=admin_headers,
            json={"name": "Testable CSV Source", "source_type": "csv", "config": {"delimiter": ","}},
        )
        assert create_resp.status_code == 201
        source_id = create_resp.json()["id"]

        upload_resp = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-csv",
            headers=admin_headers,
            files={"file": ("orders.csv", SAMPLE_CSV_BYTES, "text/csv")},
        )
        assert upload_resp.status_code in (200, 201)

        test_resp = seeded_client.post(f"/api/v1/sources/{source_id}/test", headers=admin_headers)
        assert test_resp.status_code == 200, test_resp.text
        payload = test_resp.json()

        assert payload.get("status") == "ok" or payload.get("last_test_status") == "ok"
        assert payload.get("columns") == [
            "order_id",
            "customer_email",
            "amount",
            "currency",
            "status",
            "order_date",
        ]
        sample_count = (
            payload.get("sample_row_count")
            if payload.get("sample_row_count") is not None
            else (
                payload.get("row_count")
                if payload.get("row_count") is not None
                else payload.get("sample_rows_count")
            )
        )
        assert sample_count == 3, f"Expected 3 sample rows in test response, got: {payload}"

        refreshed = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        assert refreshed["last_test_status"] == "ok"
        assert refreshed["last_tested_at"] is not None

    def test_test_rest_source_decrypts_credentials_calls_safe_client_and_never_leaks_secrets(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        create_resp = seeded_client.post(
            "/api/v1/sources",
            headers=admin_headers,
            json={
                "name": "Testable REST Source",
                "source_type": "rest",
                "config": {"url": "https://api.example.com/v1/orders"},
                "credentials": {
                    "api_key": SENTINEL_API_KEY,
                    "authorization": f"Bearer {SENTINEL_CLIENT_SECRET}",
                },
            },
        )
        assert create_resp.status_code == 201
        source_id = create_resp.json()["id"]

        seen_requests: list[httpx.Request] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            seen_requests.append(request)
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                content=b'[{"order_id": "ORD-1", "amount": 100.0}, {"order_id": "ORD-2", "amount": 250.0}]',
            )

        _patch_httpx_transport(monkeypatch, _handler)

        with _capture_structured_logs() as log_lines:
            test_resp = seeded_client.post(f"/api/v1/sources/{source_id}/test", headers=admin_headers)

        assert test_resp.status_code == 200, test_resp.text
        assert len(seen_requests) == 1, "POST /sources/{id}/test must execute the mocked safe REST call."

        # Credentials must never leak in response body or structured logs.
        assert SENTINEL_API_KEY not in test_resp.text
        assert SENTINEL_CLIENT_SECRET not in test_resp.text
        combined_logs = "\n".join(log_lines)
        assert SENTINEL_API_KEY not in combined_logs
        assert SENTINEL_CLIENT_SECRET not in combined_logs

        refreshed = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        assert refreshed["last_test_status"] == "ok"
        assert refreshed["last_tested_at"] is not None

    def test_test_rest_source_blocks_ssrf_redirect_and_never_leaks_credentials(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        create_resp = seeded_client.post(
            "/api/v1/sources",
            headers=admin_headers,
            json={
                "name": "Redirect Trap REST Source",
                "source_type": "rest",
                "config": {"url": "https://api.example.com/v1/trap"},
                "credentials": {"api_key": SENTINEL_API_KEY},
            },
        )
        assert create_resp.status_code == 201
        source_id = create_resp.json()["id"]

        visited: list[str] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            visited.append(str(request.url))
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})

        _patch_httpx_transport(monkeypatch, _handler)

        test_resp = seeded_client.post(f"/api/v1/sources/{source_id}/test", headers=admin_headers)
        assert len(visited) == 1, f"Redirect to metadata IP must be blocked; visited: {visited}"
        assert SENTINEL_API_KEY not in test_resp.text
        if test_resp.status_code == 200:
            payload = test_resp.json()
            assert payload.get("status") != "ok" and payload.get("last_test_status") != "ok"
        else:
            assert test_resp.status_code in (400, 422, 502)


class TestDemoSeedCsvUploadsIdempotency:
    """Verify seeded demo CSV sources have persisted source_csv_uploads without duplication."""

    def test_seed_demo_data_persists_csv_uploads_idempotently(
        self, db_engine: Any, db_session: Any, app: Any
    ) -> None:
        from fastapi.testclient import TestClient

        from app.services.seed_service import seed_demo_data

        seed_demo_data(db_session)
        db_session.commit()

        uploads_tbl = sa.table(
            "source_csv_uploads",
            sa.column("id", sa.Uuid),
            sa.column("data_source_id", sa.Uuid),
            sa.column("size_bytes"),
            sa.column("is_active"),
            sa.column("content_bytes"),
        )
        sources_tbl = sa.table(
            "data_sources",
            sa.column("id", sa.Uuid),
            sa.column("source_type"),
            sa.column("is_demo_seed"),
        )

        with db_engine.connect() as conn:
            demo_sources = conn.execute(
                sa.select(sources_tbl.c.id, sources_tbl.c.source_type, sources_tbl.c.is_demo_seed)
            ).all()
            uploads_first = conn.execute(
                sa.select(
                    uploads_tbl.c.id,
                    uploads_tbl.c.data_source_id,
                    uploads_tbl.c.size_bytes,
                    uploads_tbl.c.is_active,
                    uploads_tbl.c.content_bytes,
                )
            ).all()

        assert demo_sources, "seed_demo_data must create demo sources."
        assert all(bool(row[2]) is True for row in demo_sources), (
            "All seeded demo sources must have is_demo_seed=True."
        )

        csv_source_ids = {row[0] for row in demo_sources if str(row[1]).lower() == "csv"}
        assert len(csv_source_ids) >= 1
        active_upload_source_ids = {row[1] for row in uploads_first if bool(row[3]) is True}
        assert csv_source_ids.issubset(active_upload_source_ids), (
            "Every seeded CSV demo source must have an active persisted row in source_csv_uploads."
        )
        for row in uploads_first:
            assert int(row[2]) > 0
            assert isinstance(row[4], (bytes, bytearray, memoryview)) and len(bytes(row[4])) > 0

        # Running seed_demo_data a second time must NOT duplicate source_csv_uploads or data_sources.
        seed_demo_data(db_session)
        db_session.commit()

        with db_engine.connect() as conn:
            uploads_second_count = conn.execute(
                sa.select(sa.func.count()).select_from(uploads_tbl)
            ).scalar_one()
            sources_second_count = conn.execute(
                sa.select(sa.func.count()).select_from(sources_tbl)
            ).scalar_one()

        assert uploads_second_count == len(uploads_first), (
            f"seed_demo_data duplicated source_csv_uploads: {len(uploads_first)} -> {uploads_second_count}"
        )
        assert sources_second_count == len(demo_sources)

        # Demo GET /api/v1/sources must expose active_csv_upload for seeded CSV sources without content_bytes.
        with TestClient(app) as demo_client:
            resp = demo_client.get("/api/v1/sources")
            assert resp.status_code == 200
            items = extract_items(resp.json())
            csv_items = [item for item in items if item.get("source_type") == "csv"]
            assert csv_items
            for csv_item in csv_items:
                assert csv_item["active_csv_upload"] is not None
                _assert_active_csv_upload_shape(csv_item["active_csv_upload"])
