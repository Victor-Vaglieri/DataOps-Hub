"""Unit/API tests for Slice 1 authentication, Demo/Admin mode, and admin-protected endpoints."""

from __future__ import annotations

from typing import Any

import pytest

from tests.conftest import TEST_ADMIN_EMAIL, TEST_ADMIN_PASSWORD, extract_items


class TestAuthMeAndLoginFlow:
    """Verify /api/v1/auth/me, /api/v1/auth/login, and /api/v1/auth/logout contracts."""

    def test_auth_me_returns_demo_mode_when_unauthenticated(self, seeded_client: Any) -> None:
        seeded_client.cookies.clear()
        response = seeded_client.get("/api/v1/auth/me")

        assert response.status_code == 200
        assert response.json() == {"mode": "demo", "user": None}

    def test_login_succeeds_with_valid_admin_credentials_and_sets_httponly_cookie(
        self, seeded_client: Any
    ) -> None:
        seeded_client.cookies.clear()
        response = seeded_client.post(
            "/api/v1/auth/login",
            json={"email": TEST_ADMIN_EMAIL, "password": TEST_ADMIN_PASSWORD},
        )

        assert response.status_code == 200
        payload = response.json()
        assert isinstance(payload.get("access_token"), str) and payload["access_token"]
        assert payload.get("token_type") == "bearer"
        assert isinstance(payload.get("expires_in"), int) and payload["expires_in"] > 0

        user = payload.get("user")
        assert isinstance(user, dict)
        assert user.get("id") is not None
        assert user.get("email") == TEST_ADMIN_EMAIL
        assert user.get("role") == "admin"
        assert "password" not in user and "password_hash" not in user

        set_cookie_headers = response.headers.get_list("set-cookie")
        access_cookie_headers = [header for header in set_cookie_headers if "access_token=" in header]
        assert access_cookie_headers, "Login must set an 'access_token' cookie."
        assert any("httponly" in header.lower() for header in access_cookie_headers), (
            "The 'access_token' cookie must have the HttpOnly attribute."
        )

    @pytest.mark.parametrize(
        ("email", "password"),
        [
            (TEST_ADMIN_EMAIL, "WrongPassword123!"),
            ("nonexistent@dataopshub.local", TEST_ADMIN_PASSWORD),
            ("invalid@example.com", "wrong"),
        ],
    )
    def test_login_rejects_invalid_credentials_with_401(
        self, seeded_client: Any, email: str, password: str
    ) -> None:
        seeded_client.cookies.clear()
        response = seeded_client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password},
        )

        assert response.status_code == 401
        set_cookie_headers = response.headers.get_list("set-cookie")
        assert not any("access_token=" in h for h in set_cookie_headers), (
            "Failed login must not issue an access_token cookie."
        )

    def test_auth_me_recognizes_admin_via_bearer_token(
        self, app: Any, seeded_db: Any, admin_headers: dict[str, str]
    ) -> None:
        from fastapi.testclient import TestClient

        with TestClient(app) as fresh_client:
            response = fresh_client.get("/api/v1/auth/me", headers=admin_headers)

        assert response.status_code == 200
        payload = response.json()
        assert payload["mode"] == "admin"
        assert payload["user"]["email"] == TEST_ADMIN_EMAIL
        assert payload["user"]["role"] == "admin"
        assert payload["user"]["id"] is not None

    def test_auth_me_recognizes_admin_via_httponly_cookie(self, seeded_client: Any) -> None:
        seeded_client.cookies.clear()
        login_response = seeded_client.post(
            "/api/v1/auth/login",
            json={"email": TEST_ADMIN_EMAIL, "password": TEST_ADMIN_PASSWORD},
        )
        assert login_response.status_code == 200

        # Cookie jar carries access_token; no Authorization header is sent.
        me_response = seeded_client.get("/api/v1/auth/me")
        assert me_response.status_code == 200
        payload = me_response.json()
        assert payload["mode"] == "admin"
        assert payload["user"]["email"] == TEST_ADMIN_EMAIL
        assert payload["user"]["role"] == "admin"

    def test_auth_me_never_grants_admin_for_invalid_bearer_token(self, seeded_client: Any) -> None:
        seeded_client.cookies.clear()
        response = seeded_client.get(
            "/api/v1/auth/me",
            headers={"Authorization": "Bearer invalid.token.value"},
        )
        assert response.status_code in (200, 401)
        if response.status_code == 200:
            assert response.json() == {"mode": "demo", "user": None}

    def test_logout_clears_session_cookie_and_reverts_to_demo_mode(self, seeded_client: Any) -> None:
        seeded_client.cookies.clear()
        login_response = seeded_client.post(
            "/api/v1/auth/login",
            json={"email": TEST_ADMIN_EMAIL, "password": TEST_ADMIN_PASSWORD},
        )
        assert login_response.status_code == 200

        logout_response = seeded_client.post("/api/v1/auth/logout")
        assert logout_response.status_code == 200

        me_response = seeded_client.get("/api/v1/auth/me")
        assert me_response.status_code == 200
        assert me_response.json() == {"mode": "demo", "user": None}


class TestAdminProtectionAndDemoReadAccess:
    """Verify RBAC on /api/v1/admin/seed and public Demo read access on shell endpoints."""

    def test_admin_seed_requires_authentication(self, seeded_client: Any) -> None:
        seeded_client.cookies.clear()
        unauth_response = seeded_client.post("/api/v1/admin/seed")
        assert unauth_response.status_code == 401

        invalid_token_response = seeded_client.post(
            "/api/v1/admin/seed",
            headers={"Authorization": "Bearer tampered.jwt.token"},
        )
        assert invalid_token_response.status_code == 401

    def test_admin_seed_succeeds_for_authenticated_admin_bearer_and_cookie(
        self, app: Any, seeded_db: Any, admin_headers: dict[str, str]
    ) -> None:
        from fastapi.testclient import TestClient

        with TestClient(app) as bearer_client:
            bearer_resp = bearer_client.post("/api/v1/admin/seed", headers=admin_headers)
            assert bearer_resp.status_code == 200

        with TestClient(app) as cookie_client:
            login_resp = cookie_client.post(
                "/api/v1/auth/login",
                json={"email": TEST_ADMIN_EMAIL, "password": TEST_ADMIN_PASSWORD},
            )
            assert login_resp.status_code == 200
            cookie_resp = cookie_client.post("/api/v1/admin/seed")
            assert cookie_resp.status_code == 200

    @pytest.mark.parametrize(
        "endpoint",
        [
            "/api/v1/pipelines",
            "/api/v1/runs",
            "/api/v1/incidents",
            "/api/v1/analytics/overview",
        ],
    )
    def test_shell_read_endpoints_work_in_demo_and_admin_modes(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        endpoint: str,
    ) -> None:
        seeded_client.cookies.clear()
        demo_resp = seeded_client.get(endpoint)
        assert demo_resp.status_code == 200, (
            f"Demo mode GET {endpoint} failed: {demo_resp.status_code} {demo_resp.text}"
        )

        admin_resp = seeded_client.get(endpoint, headers=admin_headers)
        assert admin_resp.status_code == 200, (
            f"Admin mode GET {endpoint} failed: {admin_resp.status_code} {admin_resp.text}"
        )

        if endpoint != "/api/v1/analytics/overview":
            assert len(extract_items(demo_resp.json())) >= 1
            assert len(extract_items(admin_resp.json())) >= 1
