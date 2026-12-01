"""SQLAlchemy engine and session lifecycle helpers."""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

_ENGINE_CACHE: dict[str, Engine] = {}
_SESSION_FACTORY_CACHE: dict[str, sessionmaker[Session]] = {}


def get_engine(database_url: str | None = None) -> Engine:
    """Return a cached SQLAlchemy Engine for the configured database URL."""
    url = database_url or get_settings().database_url
    engine = _ENGINE_CACHE.get(url)
    if engine is None:
        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True, future=True)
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
