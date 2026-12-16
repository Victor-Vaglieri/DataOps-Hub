"""Shared pytest fixtures and helpers for DataOps Hub Slice 1 TDD suite."""

from __future__ import annotations

import importlib
import inspect
import os
import pkgutil
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

TEST_ADMIN_EMAIL = "admin@dataopshub.local"
TEST_ADMIN_PASSWORD = "AdminTestPassword123!"
TEST_JWT_SECRET = "slice1-test-jwt-secret-key-at-least-32-bytes"


def extract_items(payload: Any) -> list[dict[str, Any]]:
    """Normalize list or paginated dict responses ({items: [...]}) into a list."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "data", "results"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    raise AssertionError(
        f"Expected a JSON list or dict with 'items'/'data'/'results' list, got: {type(payload).__name__}"
    )


def _clear_settings_cache() -> None:
    """Clear LRU cache on app.core.config.get_settings if loaded."""
    try:
        config_module = importlib.import_module("app.core.config")
    except ModuleNotFoundError:
        return
    get_settings = getattr(config_module, "get_settings", None)
    if get_settings is not None and hasattr(get_settings, "cache_clear"):
        get_settings.cache_clear()


def _import_submodules(package_name: str) -> None:
    """Import submodules under a package so SQLAlchemy models register on Base.metadata."""
    try:
        package = importlib.import_module(package_name)
    except ModuleNotFoundError:
        return
    package_path = getattr(package, "__path__", None)
    if not package_path:
        return
    for module_info in pkgutil.walk_packages(package_path, prefix=f"{package_name}."):
        importlib.import_module(module_info.name)


def _discover_sqlalchemy_base() -> Any:
    """Locate the declarative SQLAlchemy Base and ensure ORM models are imported."""
    for pkg in ("app.models", "app.db"):
        _import_submodules(pkg)

    candidate_modules = (
        "app.db.base",
        "app.db.base_class",
        "app.db.models",
        "app.models.base",
        "app.models",
        "app.db.session",
        "app.db",
    )
    for mod_name in candidate_modules:
        try:
            mod = importlib.import_module(mod_name)
        except ModuleNotFoundError:
            continue
        base = getattr(mod, "Base", None)
        if base is not None and hasattr(base, "metadata"):
            return base

    raise AssertionError(
        "Could not find SQLAlchemy declarative 'Base' in app.db.base, app.db.models, or app.models."
    )


def _find_db_dependencies(fastapi_app: Any) -> list[Any]:
    """Discover FastAPI route dependencies that provide a SQLAlchemy session."""
    found: list[Any] = []
    seen: set[Any] = set()

    def _walk(dependant: Any) -> None:
        if dependant is None:
            return
        call = getattr(dependant, "call", None)
        if call is not None and call not in seen:
            name = getattr(call, "__name__", "")
            if name in {"get_db", "get_session", "get_db_session", "db_session"}:
                seen.add(call)
                found.append(call)
        for sub in getattr(dependant, "dependencies", ()) or ():
            _walk(sub)

    for route in getattr(fastapi_app, "routes", ()):
        _walk(getattr(route, "dependant", None))

    for mod_name in ("app.db.session", "app.api.deps", "app.core.database", "app.db"):
        try:
            mod = importlib.import_module(mod_name)
        except ModuleNotFoundError:
            continue
        for attr in ("get_db", "get_session", "get_db_session"):
            fn = getattr(mod, attr, None)
            if callable(fn) and fn not in seen:
                seen.add(fn)
                found.append(fn)

    return found


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Return the repository root directory."""
    return REPO_ROOT


@pytest.fixture()
def test_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, str]:
    """Configure deterministic Slice 1 environment variables and isolated database URL."""
    db_url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{(tmp_path / 'test_dataops.db').as_posix()}"
    env_values = {
        "DATABASE_URL": db_url,
        "AI_PROVIDER": "mock",
        "GEMINI_MODEL": "gemini-2.5-flash",
        "JWT_SECRET_KEY": TEST_JWT_SECRET,
        "ADMIN_EMAIL": TEST_ADMIN_EMAIL,
        "ADMIN_PASSWORD": TEST_ADMIN_PASSWORD,
        "SEED_ANCHOR_TIME": "2026-11-28T12:00:00Z",
    }
    for key, value in env_values.items():
        monkeypatch.setenv(key, value)

    _clear_settings_cache()
    yield env_values
    _clear_settings_cache()


@pytest.fixture()
def db_engine(test_env: dict[str, str]) -> Generator[Any, None, None]:
    """Create an isolated SQLAlchemy engine with Slice 1 tables initialized."""
    from sqlalchemy import create_engine

    db_url = test_env["DATABASE_URL"]
    connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
    engine = create_engine(db_url, connect_args=connect_args, future=True)

    base = _discover_sqlalchemy_base()
    if not db_url.startswith("sqlite"):
        base.metadata.drop_all(bind=engine)
    base.metadata.create_all(bind=engine)

    try:
        yield engine
    finally:
        if not db_url.startswith("sqlite"):
            base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def db_session_factory(db_engine: Any) -> Any:
    """Return a SQLAlchemy sessionmaker bound to the isolated test engine."""
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(autocommit=False, autoflush=False, bind=db_engine, future=True)


@pytest.fixture()
def db_session(db_session_factory: Any) -> Generator[Any, None, None]:
    """Yield an isolated SQLAlchemy Session for direct service/integration tests."""
    session = db_session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def app(test_env: dict[str, str], db_engine: Any, db_session_factory: Any) -> Generator[Any, None, None]:
    """Instantiate the FastAPI application via create_app() wired to the test DB."""
    from app.main import create_app

    fastapi_app = create_app()

    def _override_get_db() -> Generator[Any, None, None]:
        session = db_session_factory()
        try:
            yield session
        finally:
            session.close()

    for dep in _find_db_dependencies(fastapi_app):
        if inspect.isgeneratorfunction(dep) or callable(dep):
            fastapi_app.dependency_overrides[dep] = _override_get_db

    try:
        yield fastapi_app
    finally:
        fastapi_app.dependency_overrides.clear()


@pytest.fixture()
def client(app: Any) -> Generator[Any, None, None]:
    """Yield a FastAPI TestClient against an unseeded (or app-initialized) test DB."""
    from fastapi.testclient import TestClient

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def seeded_db(db_session: Any) -> Any:
    """Seed deterministic demo data into the isolated test database."""
    from app.services.seed_service import seed_demo_data

    seed_demo_data(db_session)
    db_session.commit()
    return db_session


@pytest.fixture()
def seeded_client(app: Any, seeded_db: Any) -> Generator[Any, None, None]:
    """Yield a FastAPI TestClient backed by a seeded test database."""
    from fastapi.testclient import TestClient

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def admin_token(seeded_client: Any) -> str:
    """Authenticate as the seeded Admin user and return the JWT access token."""
    response = seeded_client.post(
        "/api/v1/auth/login",
        json={"email": TEST_ADMIN_EMAIL, "password": TEST_ADMIN_PASSWORD},
    )
    assert response.status_code == 200, (
        f"Expected 200 on admin login, got {response.status_code}: {response.text}"
    )
    payload = response.json()
    assert "access_token" in payload and payload["access_token"], "Login response missing access_token"
    return payload["access_token"]


@pytest.fixture()
def admin_headers(admin_token: str) -> dict[str, str]:
    """Return Authorization Bearer headers for the seeded Admin user."""
    return {"Authorization": f"Bearer {admin_token}"}
