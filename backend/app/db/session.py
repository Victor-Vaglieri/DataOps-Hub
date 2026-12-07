"""SQLAlchemy engine and session lifecycle helpers."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings

_ENGINE_CACHE: dict[str, Engine] = {}
_SESSION_FACTORY_CACHE: dict[str, sessionmaker[Session]] = {}

_SUPABASE_TRANSACTION_POOLER_PORT = 6543


def build_engine_kwargs(database_url: str, settings: Settings) -> dict[str, Any]:
    """Build dialect-aware SQLAlchemy create_engine kwargs (SQLite, direct PG, or PgBouncer)."""
    parsed_url = make_url(database_url)
    if parsed_url.get_backend_name() == "sqlite":
        return {"connect_args": {"check_same_thread": False}}

    kwargs: dict[str, Any] = {
        "pool_pre_ping": True,
        "pool_size": settings.db_pool_size,
        "max_overflow": settings.db_max_overflow,
        "pool_recycle": settings.db_pool_recycle_seconds,
    }
    if settings.db_pool_disable_prepares or parsed_url.port == _SUPABASE_TRANSACTION_POOLER_PORT:
        kwargs["connect_args"] = {"prepare_threshold": None}
    return kwargs


def get_engine(database_url: str | None = None) -> Engine:
    """Return a cached SQLAlchemy Engine for the configured database URL."""
    settings = get_settings()
    url = database_url or settings.database_url
    engine = _ENGINE_CACHE.get(url)
    if engine is None:
        engine_kwargs = build_engine_kwargs(url, settings)
        engine = create_engine(url, **engine_kwargs, future=True)
        _ENGINE_CACHE[url] = engine
    return engine


def get_session_factory(database_url: str | None = None) -> sessionmaker[Session]:
    """Return a cached SQLAlchemy sessionmaker for the configured database URL."""
    url = database_url or get_settings().database_url
    factory = _SESSION_FACTORY_CACHE.get(url)
    if factory is None:
        engine = get_engine(url)
        factory = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
        _SESSION_FACTORY_CACHE[url] = factory
    return factory


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding an isolated SQLAlchemy session per request."""
    session_factory = get_session_factory()
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
