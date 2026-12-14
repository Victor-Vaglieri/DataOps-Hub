"""TDD tests for deployment readiness: Ruff pin, Supabase pooling, embedded worker, and Vercel proxy."""

from __future__ import annotations

import importlib.metadata
import os
import re
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]
from packaging.requirements import Requirement
from packaging.version import Version
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import WorkerHeartbeat
from tests.conftest import _clear_settings_cache, extract_items


def _dispose_cached_engine(database_url: str) -> None:
    """Dispose and evict a test database URL from app.db.session caches."""
    import app.db.session as session_module

    session_module._SESSION_FACTORY_CACHE.pop(database_url, None)
    engine = session_module._ENGINE_CACHE.pop(database_url, None)
    if engine is not None:
        engine.dispose()


def _find_embedded_worker_threads(before_idents: set[int | None]) -> list[threading.Thread]:
    """Return newly started threads excluding AnyIO/Starlette TestClient infrastructure threads."""
    found: list[threading.Thread] = []
    for thread in threading.enumerate():
        if thread.ident in before_idents:
            continue
        target = getattr(thread, "_target", None)
        target_name = getattr(target, "__name__", "")
        if (
            thread.name.startswith("asyncio-portal-")
            or thread.name == "AnyIO worker thread"
            or type(thread).__name__ == "WorkerThread"
            or "blocking_portal" in target_name
        ):
            continue
        found.append(thread)
    return found


class TestRuffVersionPinContract:
    """Verify backend/pyproject.toml pins Ruff to a controlled minor range (not open '<1.0')."""

    def test_ruff_dev_dependency_pins_controlled_minor_upper_bound(self, repo_root: Path) -> None:
        pyproject_path = repo_root / "backend/pyproject.toml"
        assert pyproject_path.is_file(), "backend/pyproject.toml must exist."

        parsed = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        dev_deps = parsed.get("project", {}).get("optional-dependencies", {}).get("dev", [])
        ruff_entries = [dep for dep in dev_deps if Requirement(dep).name.lower() == "ruff"]
        assert len(ruff_entries) == 1, (
            f"Expected exactly one 'ruff' entry in [project.optional-dependencies].dev, got: {ruff_entries}"
        )

        req = Requirement(ruff_entries[0])
        spec = req.specifier
        assert len(spec) > 0, f"ruff dependency must declare version constraints, got: {ruff_entries[0]!r}"

        assert Version("1.0.0") not in spec, f"ruff dependency must cap below 1.0, got: {ruff_entries[0]!r}"
        assert Version("0.99.0") not in spec, (
            f"ruff dependency must cap to a controlled minor version instead of open '<1.0', "
            f"got: {ruff_entries[0]!r}"
        )

        installed_ruff = Version(importlib.metadata.version("ruff"))
        assert installed_ruff in spec, (
            f"Installed/tested ruff version {installed_ruff} must satisfy pyproject.toml spec "
            f"{ruff_entries[0]!r}."
        )

        next_minor = Version(f"{installed_ruff.major}.{installed_ruff.minor + 1}.0")
        assert next_minor not in spec, (
            f"ruff spec {ruff_entries[0]!r} must block uncontrolled minor bumps such as {next_minor}."
        )


class TestSupabasePoolHardening:
    """Verify DB pool settings and build_engine_kwargs() for SQLite, direct Postgres, and PgBouncer."""

    def test_settings_exposes_db_pool_defaults_and_env_overrides(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for env_key in (
            "DB_POOL_SIZE",
            "DB_MAX_OVERFLOW",
            "DB_POOL_RECYCLE_SECONDS",
            "DB_POOL_DISABLE_PREPARES",
        ):
            monkeypatch.delenv(env_key, raising=False)

        default_settings = Settings(_env_file=None)
        assert default_settings.db_pool_size == 3
        assert default_settings.db_max_overflow == 5
        assert default_settings.db_pool_recycle_seconds == 300
        assert default_settings.db_pool_disable_prepares is False

        monkeypatch.setenv("DB_POOL_SIZE", "4")
        monkeypatch.setenv("DB_MAX_OVERFLOW", "8")
        monkeypatch.setenv("DB_POOL_RECYCLE_SECONDS", "180")
        monkeypatch.setenv("DB_POOL_DISABLE_PREPARES", "true")

        override_settings = Settings(_env_file=None)
        assert override_settings.db_pool_size == 4
        assert override_settings.db_max_overflow == 8
        assert override_settings.db_pool_recycle_seconds == 180
        assert override_settings.db_pool_disable_prepares is True

    def test_build_engine_kwargs_for_sqlite_omits_postgres_pool_options(self) -> None:
        from app.db.session import build_engine_kwargs

        settings = Settings(_env_file=None, db_pool_disable_prepares=True)
        kwargs = build_engine_kwargs("sqlite:///./local_test.db", settings)

        assert kwargs.get("connect_args") == {"check_same_thread": False}
        for forbidden_pg_kwarg in ("pool_size", "max_overflow", "pool_recycle"):
            assert forbidden_pg_kwarg not in kwargs, (
                f"SQLite engine kwargs must not include PostgreSQL pool kwarg '{forbidden_pg_kwarg}'."
            )

    def test_build_engine_kwargs_for_postgres_direct_port_5432(self) -> None:
        from app.db.session import build_engine_kwargs

        settings = Settings(
            _env_file=None,
            db_pool_size=3,
            db_max_overflow=5,
            db_pool_recycle_seconds=300,
            db_pool_disable_prepares=False,
        )
        direct_url = (
            "postgresql+psycopg://postgres:secret@db.example.supabase.co:5432/postgres?sslmode=require"
        )
        kwargs = build_engine_kwargs(direct_url, settings)

        assert kwargs.get("pool_pre_ping") is True
        assert kwargs.get("pool_size") == 3
        assert kwargs.get("max_overflow") == 5
        assert kwargs.get("pool_recycle") == 300

        connect_args = kwargs.get("connect_args", {})
        assert "check_same_thread" not in connect_args
        assert "prepare_threshold" not in connect_args

    def test_build_engine_kwargs_disables_prepares_for_supabase_pooler_port_6543(self) -> None:
        from app.db.session import build_engine_kwargs

        settings = Settings(
            _env_file=None,
            db_pool_size=3,
            db_max_overflow=5,
            db_pool_recycle_seconds=300,
            db_pool_disable_prepares=False,
        )
        pooler_url = (
            "postgresql+psycopg://postgres.proj:secret@"
            "aws-0-sa-east-1.pooler.supabase.com:6543/postgres?sslmode=require"
        )
        kwargs = build_engine_kwargs(pooler_url, settings)

        assert kwargs.get("pool_pre_ping") is True
        assert kwargs.get("pool_size") == 3
        assert kwargs.get("max_overflow") == 5
        assert kwargs.get("pool_recycle") == 300
        assert "connect_args" in kwargs
        assert "prepare_threshold" in kwargs["connect_args"]
        assert kwargs["connect_args"]["prepare_threshold"] is None

    def test_build_engine_kwargs_disables_prepares_when_flag_true_on_port_5432(self) -> None:
        from app.db.session import build_engine_kwargs

        settings = Settings(
            _env_file=None,
            db_pool_size=2,
            db_max_overflow=4,
            db_pool_recycle_seconds=120,
            db_pool_disable_prepares=True,
        )
        direct_url = "postgresql+psycopg://dataops:secret@127.0.0.1:5432/dataops_hub?sslmode=require"
        kwargs = build_engine_kwargs(direct_url, settings)

        assert kwargs.get("pool_pre_ping") is True
        assert kwargs.get("pool_size") == 2
        assert kwargs.get("max_overflow") == 4
        assert kwargs.get("pool_recycle") == 120
        assert "connect_args" in kwargs
        assert "prepare_threshold" in kwargs["connect_args"]
        assert kwargs["connect_args"]["prepare_threshold"] is None

    def test_get_engine_uses_build_engine_kwargs_for_postgresql_urls(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import app.db.session as session_module

        assert hasattr(session_module, "build_engine_kwargs"), (
            "app.db.session must expose build_engine_kwargs(database_url, settings)."
        )

        captured: dict[str, Any] = {}
        sentinel_engine = object()

        def fake_create_engine(url: str, **kwargs: Any) -> Any:
            captured["url"] = url
            captured["kwargs"] = kwargs
            return sentinel_engine

        pooler_url = "postgresql+psycopg://user:pass@pooler.supabase.com:6543/postgres?sslmode=require"
        monkeypatch.setattr(session_module, "create_engine", fake_create_engine)
        monkeypatch.delenv("DB_POOL_DISABLE_PREPARES", raising=False)
        _clear_settings_cache()

        try:
            engine = session_module.get_engine(pooler_url)
            assert engine is sentinel_engine
            assert captured["url"] == pooler_url
            assert captured["kwargs"].get("pool_pre_ping") is True
            assert captured["kwargs"].get("pool_size") == 3
            assert captured["kwargs"].get("max_overflow") == 5
            assert captured["kwargs"].get("pool_recycle") == 300
            assert captured["kwargs"].get("connect_args", {}).get("prepare_threshold") is None
            assert "prepare_threshold" in captured["kwargs"].get("connect_args", {})
        finally:
            session_module._ENGINE_CACHE.pop(pooler_url, None)
            session_module._SESSION_FACTORY_CACHE.pop(pooler_url, None)
            _clear_settings_cache()


class TestEmbeddedWorkerLifespan:
    """Verify optional EMBEDDED_WORKER flag and managed daemon lifespan shutdown."""

    def test_settings_embedded_worker_defaults_false_and_supports_env_override(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("EMBEDDED_WORKER", raising=False)
        assert Settings(_env_file=None).embedded_worker is False

        monkeypatch.setenv("EMBEDDED_WORKER", "true")
        assert Settings(_env_file=None).embedded_worker is True

    def test_lifespan_does_not_start_embedded_worker_when_disabled(
        self,
        test_env: dict[str, str],
        db_engine: Any,
        db_session: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from fastapi.testclient import TestClient

        from app.main import create_app

        monkeypatch.setenv("EMBEDDED_WORKER", "false")
        monkeypatch.setenv("WORKER_POLL_INTERVAL_SECONDS", "1")
        monkeypatch.setenv("WORKER_HEARTBEAT_INTERVAL_SECONDS", "1")
        _clear_settings_cache()

        application = create_app()
        before_idents = {t.ident for t in threading.enumerate()}

        try:
            with TestClient(application) as test_client:
                new_threads = _find_embedded_worker_threads(before_idents)
                assert new_threads == [], (
                    f"EMBEDDED_WORKER=false must not spawn embedded worker threads, found: {new_threads}"
                )

                response = test_client.get("/health")
                assert response.status_code == 200
                time.sleep(0.25)

                heartbeats = db_session.scalars(select(WorkerHeartbeat)).all()
                assert heartbeats == [], (
                    "EMBEDDED_WORKER=false must not persist worker heartbeats from the API lifespan."
                )
        finally:
            _dispose_cached_engine(test_env["DATABASE_URL"])
            _clear_settings_cache()

    def test_lifespan_starts_daemon_embedded_worker_and_shuts_down_gracefully(
        self,
        test_env: dict[str, str],
        db_engine: Any,
        db_session: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from fastapi.testclient import TestClient

        from app.main import create_app

        # Long poll interval ensures shutdown proves threading.Event wakeup instead of blocking sleep.
        monkeypatch.setenv("EMBEDDED_WORKER", "true")
        monkeypatch.setenv("WORKER_POLL_INTERVAL_SECONDS", "30")
        monkeypatch.setenv("WORKER_HEARTBEAT_INTERVAL_SECONDS", "30")
        _clear_settings_cache()

        application = create_app()
        before_idents = {t.ident for t in threading.enumerate()}
        worker_thread: threading.Thread | None = None

        try:
            with TestClient(application) as test_client:
                new_threads = _find_embedded_worker_threads(before_idents)
                assert len(new_threads) == 1, (
                    f"EMBEDDED_WORKER=true must spawn exactly one managed worker thread, found: {new_threads}"
                )
                worker_thread = new_threads[0]
                assert worker_thread.daemon is True, "Embedded worker thread must be a daemon thread."
                assert worker_thread.is_alive() is True, (
                    "Embedded worker thread must be alive during lifespan."
                )

                # Confirm API stays responsive and worker cycle persists a fresh heartbeat.
                deadline = time.monotonic() + 5.0
                health_payload: dict[str, Any] = {}
                while time.monotonic() < deadline:
                    resp = test_client.get("/health")
                    assert resp.status_code == 200
                    health_payload = resp.json()
                    if health_payload.get("worker") == "ok":
                        break
                    time.sleep(0.05)

                assert health_payload.get("database") == "ok"
                assert health_payload.get("worker") == "ok", (
                    f"Embedded worker did not record a fresh heartbeat within 5s: {health_payload}"
                )
                assert health_payload.get("status") == "ok"

                db_session.expire_all()
                heartbeats = db_session.scalars(select(WorkerHeartbeat)).all()
                assert len(heartbeats) >= 1, "Embedded worker must persist at least one WorkerHeartbeat row."

                shutdown_start = time.monotonic()

            shutdown_elapsed = time.monotonic() - shutdown_start
            assert shutdown_elapsed < 5.0, (
                f"Embedded worker shutdown took {shutdown_elapsed:.2f}s despite 30s poll interval; "
                "must interrupt wait immediately via threading.Event."
            )
            assert worker_thread is not None
            assert not worker_thread.is_alive(), (
                "Embedded worker thread must be cleanly terminated upon exiting lifespan."
            )
        finally:
            _dispose_cached_engine(test_env["DATABASE_URL"])
            _clear_settings_cache()

    def test_embedded_worker_executes_queued_pipeline_job_without_blocking_api(
        self,
        test_env: dict[str, str],
        seeded_db: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from fastapi.testclient import TestClient

        from app.main import create_app

        monkeypatch.setenv("EMBEDDED_WORKER", "true")
        monkeypatch.setenv("WORKER_POLL_INTERVAL_SECONDS", "1")
        monkeypatch.setenv("WORKER_HEARTBEAT_INTERVAL_SECONDS", "1")
        _clear_settings_cache()

        application = create_app()
        before_idents = {t.ident for t in threading.enumerate()}
        worker_thread: threading.Thread | None = None

        try:
            with TestClient(application) as test_client:
                new_threads = _find_embedded_worker_threads(before_idents)
                assert len(new_threads) == 1, (
                    f"Expected one embedded worker thread when EMBEDDED_WORKER=true, got: {new_threads}"
                )
                worker_thread = new_threads[0]
                assert worker_thread.daemon is True

                pipelines_resp = test_client.get("/api/v1/pipelines")
                assert pipelines_resp.status_code == 200
                pipelines = extract_items(pipelines_resp.json())
                csv_demo_pipelines = [
                    item
                    for item in pipelines
                    if item.get("is_demo_seed") is True
                    and item.get("is_active") is True
                    and item.get("source_type") == "csv"
                ]
                assert csv_demo_pipelines, f"Expected an active seeded CSV pipeline, got: {pipelines}"
                pipeline_id = str(csv_demo_pipelines[0]["id"])

                trigger_resp = test_client.post(f"/api/v1/pipelines/{pipeline_id}/trigger")
                assert trigger_resp.status_code == 202, (
                    f"Expected 202 on demo pipeline trigger, got {trigger_resp.status_code}: "
                    f"{trigger_resp.text}"
                )
                run_id = str(trigger_resp.json()["run_id"])

                # API remains responsive while embedded worker executes the queued job.
                health_resp = test_client.get("/health")
                assert health_resp.status_code == 200

                deadline = time.monotonic() + 10.0
                run_status = ""
                while time.monotonic() < deadline:
                    run_resp = test_client.get(f"/api/v1/runs/{run_id}")
                    assert run_resp.status_code == 200
                    run_status = str(run_resp.json().get("status", ""))
                    if run_status in {"SUCCESS", "PARTIAL_SUCCESS", "FAILED"}:
                        break
                    time.sleep(0.1)

                assert run_status in {"SUCCESS", "PARTIAL_SUCCESS"}, (
                    f"Embedded worker must process triggered demo CSV job to SUCCESS/PARTIAL_SUCCESS, "
                    f"got status={run_status!r}."
                )

            assert worker_thread is not None
            assert not worker_thread.is_alive(), (
                "Embedded worker thread must terminate cleanly after lifespan exits."
            )
        finally:
            _dispose_cached_engine(test_env["DATABASE_URL"])
            _clear_settings_cache()


class TestSameOriginProxyAndDeployDocsContract:
    """Verify Vercel same-origin proxy configuration in frontend and deploy documentation."""

    def test_next_config_declares_validated_same_origin_rewrites_via_api_proxy_target(
        self, repo_root: Path
    ) -> None:
        next_config_path = repo_root / "frontend/next.config.ts"
        assert next_config_path.is_file(), "frontend/next.config.ts is required."
        content = next_config_path.read_text(encoding="utf-8")

        assert re.search(r"\basync\s+rewrites\s*\(|\brewrites\s*:", content), (
            "frontend/next.config.ts must configure Next.js 'rewrites'."
        )
        assert "API_PROXY_TARGET" in content, (
            "frontend/next.config.ts must read 'API_PROXY_TARGET' for proxy rewrites."
        )

        for required_route in ("/api/v1/:path*", "/health", "/docs", "/openapi.json"):
            assert re.search(rf"['\"]{re.escape(required_route)}['\"]", content), (
                f"frontend/next.config.ts must configure a rewrite source for '{required_route}'."
            )

        assert content.count("/api/v1/:path*") >= 2, (
            "frontend/next.config.ts must forward '/api/v1/:path*' to destination '${target}/api/v1/:path*'."
        )

        strips_trailing_slash = bool(
            re.search(r"replace\(\s*/\\/\+\$/|replace\(\s*/\\/\$/|endsWith\(\s*['\"]/['\"]\s*\)", content)
        )
        assert strips_trailing_slash, (
            "frontend/next.config.ts must strip trailing slashes from API_PROXY_TARGET."
        )

        validates_http_scheme = bool(
            re.search(r"https\?:\\/\\/|https\?://", content, flags=re.IGNORECASE)
            or ("http://" in content and "https://" in content)
            or ("http:" in content and "https:" in content and "protocol" in content)
        )
        assert validates_http_scheme, (
            "frontend/next.config.ts must validate that API_PROXY_TARGET uses an http:// or https:// scheme."
        )

    def test_frontend_api_client_supports_same_origin_proxy_flag_with_local_fallback(
        self, repo_root: Path
    ) -> None:
        api_ts_path = repo_root / "frontend/src/lib/api.ts"
        assert api_ts_path.is_file(), "frontend/src/lib/api.ts is required."
        content = api_ts_path.read_text(encoding="utf-8")

        assert re.search(
            r'NEXT_PUBLIC_USE_API_PROXY(?:\?\.trim\(\))?(?:\.toLowerCase\(\))?\s*===\s*["\']true["\']',
            content,
        ), (
            "frontend/src/lib/api.ts must check NEXT_PUBLIC_USE_API_PROXY === 'true' "
            "to enable same-origin relative API requests."
        )
        assert "export const API_BASE_URL" in content, "frontend/src/lib/api.ts must export API_BASE_URL."
        assert "NEXT_PUBLIC_API_URL" in content, (
            "frontend/src/lib/api.ts must preserve NEXT_PUBLIC_API_URL support."
        )
        assert re.search(r'["\']http://127\.0\.0\.1:8000["\']', content), (
            "frontend/src/lib/api.ts must preserve 'http://127.0.0.1:8000' as local/CI fallback."
        )
        assert re.search(r'(?:return\s+["\']["\']|\?\s*["\']["\']\s*:)', content), (
            "frontend/src/lib/api.ts must resolve API_BASE_URL to '' when proxy mode is enabled."
        )
        assert "${API_BASE_URL}/docs" in content, (
            "frontend/src/lib/api.ts must derive API_DOCS_URL from `${API_BASE_URL}/docs`."
        )

    def test_deploy_docs_cover_vercel_render_embedded_worker_and_supabase_pooling(
        self, repo_root: Path
    ) -> None:
        deploy_doc_path = repo_root / "docs/deploy.md"
        assert deploy_doc_path.is_file(), "docs/deploy.md is required."
        content = deploy_doc_path.read_text(encoding="utf-8")
        lowered = content.lower()

        for platform in ("vercel", "render", "supabase"):
            assert platform in lowered, f"docs/deploy.md must explicitly document '{platform}'."

        assert "EMBEDDED_WORKER" in content, "docs/deploy.md must document EMBEDDED_WORKER."
        assert re.search(r"EMBEDDED_WORKER\s*=\s*true|EMBEDDED_WORKER[^\n]*`true`", content, re.IGNORECASE), (
            "docs/deploy.md must document EMBEDDED_WORKER=true for Render Free Tier."
        )

        assert "API_PROXY_TARGET" in content, "docs/deploy.md must document API_PROXY_TARGET."
        assert "NEXT_PUBLIC_USE_API_PROXY" in content, (
            "docs/deploy.md must document NEXT_PUBLIC_USE_API_PROXY."
        )
        assert re.search(
            r"NEXT_PUBLIC_USE_API_PROXY\s*=\s*true|NEXT_PUBLIC_USE_API_PROXY[^\n]*`true`",
            content,
            re.IGNORECASE,
        ), "docs/deploy.md must document NEXT_PUBLIC_USE_API_PROXY=true for Vercel same-origin proxy."

        assert "5432" in content and "6543" in content, (
            "docs/deploy.md must explicitly contrast Supabase ports 5432 (direct/session) vs 6543 (pooler)."
        )
        assert "DB_POOL_DISABLE_PREPARES" in content, (
            "docs/deploy.md must document DB_POOL_DISABLE_PREPARES for Supabase PgBouncer / port 6543."
        )


class TestRenderStartEntrypointContract:
    """Verify shell-free Python entrypoint for Render dockerCommand and deploy docs."""

    def test_resolve_port_defaults_and_validates_range(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.render_start import resolve_port

        monkeypatch.delenv("PORT", raising=False)
        assert resolve_port() == 8000

        monkeypatch.setenv("PORT", "")
        assert resolve_port() == 8000

        monkeypatch.setenv("PORT", "   ")
        assert resolve_port() == 8000

        monkeypatch.setenv("PORT", "10000")
        assert resolve_port() == 10000

        for invalid_port in ("abc", "0", "-1", "65536", "1_0", "+80", "\u0661\u0660"):
            monkeypatch.setenv("PORT", invalid_port)
            with pytest.raises(ValueError):
                resolve_port()

    def test_build_uvicorn_argv_uses_single_worker_and_bound_port(self) -> None:
        from app.render_start import build_uvicorn_argv

        python_exec = sys.executable
        assert build_uvicorn_argv(10000) == [
            python_exec,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "0.0.0.0",
            "--port",
            "10000",
            "--workers",
            "1",
        ]

    def test_main_runs_alembic_then_seed_then_execs_uvicorn(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import app.render_start as render_start

        calls: list[tuple[Any, ...]] = []

        def fake_run(cmd: list[str], check: bool = False, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            calls.append(("run", list(cmd), check))
            return subprocess.CompletedProcess(args=cmd, returncode=0)

        def fake_execvp(file: str, args: list[str]) -> None:
            calls.append(("execvp", file, list(args)))

        monkeypatch.setenv("PORT", "10000")
        monkeypatch.setattr(subprocess, "run", fake_run)
        monkeypatch.setattr(os, "execvp", fake_execvp)

        render_start.main()

        assert calls == [
            ("run", [sys.executable, "-m", "alembic", "upgrade", "head"], True),
            ("run", [sys.executable, "-m", "app.services.seed_service"], True),
            (
                "execvp",
                sys.executable,
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    "0.0.0.0",
                    "--port",
                    "10000",
                    "--workers",
                    "1",
                ],
            ),
        ]

    def test_main_aborts_before_seed_and_uvicorn_when_alembic_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import app.render_start as render_start

        run_calls: list[list[str]] = []
        execvp_calls: list[tuple[str, list[str]]] = []

        def fake_run(cmd: list[str], check: bool = False, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            run_calls.append(list(cmd))
            raise subprocess.CalledProcessError(1, ["alembic"])

        def fake_execvp(file: str, args: list[str]) -> None:
            execvp_calls.append((file, list(args)))

        monkeypatch.setenv("PORT", "10000")
        monkeypatch.setattr(subprocess, "run", fake_run)
        monkeypatch.setattr(os, "execvp", fake_execvp)

        with pytest.raises(subprocess.CalledProcessError):
            render_start.main()

        assert run_calls == [[sys.executable, "-m", "alembic", "upgrade", "head"]]
        assert execvp_calls == []

    def test_render_yaml_uses_shell_free_python_entrypoint(self, repo_root: Path) -> None:
        render_yaml_path = repo_root / "render.yaml"
        assert render_yaml_path.is_file(), "render.yaml must exist."
        parsed = yaml.safe_load(render_yaml_path.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict), "render.yaml must parse to a YAML mapping."

        services = parsed.get("services")
        assert isinstance(services, list) and len(services) >= 1, (
            "render.yaml must define at least one service."
        )
        docker_command = services[0].get("dockerCommand")
        assert docker_command == "python -m app.render_start", (
            f"render.yaml services[0].dockerCommand must be 'python -m app.render_start', "
            f"got: {docker_command!r}"
        )
        for forbidden_token in ("sh -c", '"', "'", "&&", "${"):
            assert forbidden_token not in docker_command, (
                f"render.yaml dockerCommand must not contain {forbidden_token!r}: {docker_command!r}"
            )

    def test_deploy_docs_reference_render_start_module_without_quoted_sh_c(self, repo_root: Path) -> None:
        deploy_doc_path = repo_root / "docs/deploy.md"
        assert deploy_doc_path.is_file(), "docs/deploy.md must exist."
        content = deploy_doc_path.read_text(encoding="utf-8")

        assert "python -m app.render_start" in content, (
            "docs/deploy.md must reference 'python -m app.render_start'."
        )
        assert 'sh -c "alembic upgrade head' not in content, (
            "docs/deploy.md must not contain legacy 'sh -c \"alembic upgrade head'."
        )
