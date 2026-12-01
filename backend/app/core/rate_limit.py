"""Stateless database-backed rate limiting using PostgreSQL rate_limit_windows (no Redis)."""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, Request, status
from sqlalchemy import case, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.models import RateLimitWindow


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def extract_client_identifier(request: Request) -> str:
    """Derive a stable client identifier from the incoming request."""
    if request.client and request.client.host:
        return str(request.client.host).strip()[:120]
    return "unknown"


def check_and_increment_rate_limit(
    db: Session,
    *,
    bucket_key: str,
    max_requests: int,
    window_seconds: int,
) -> tuple[bool, int, int]:
    """Atomically increment the persistent rate-limit bucket and return (allowed, count, retry_after)."""
    if max_requests < 1:
        raise ValueError("max_requests must be >= 1.")
    if window_seconds < 1:
        raise ValueError("window_seconds must be >= 1.")

    now = utcnow()
    cutoff = now - timedelta(seconds=window_seconds)
    bind = db.get_bind()
    is_postgres = bind is not None and bind.dialect.name == "postgresql"

    if is_postgres:
        tbl = RateLimitWindow.__table__
        insert_stmt = pg_insert(RateLimitWindow).values(
            id=uuid.uuid4(),
            bucket_key=bucket_key,
            window_start=now,
            window_seconds=window_seconds,
            request_count=1,
            updated_at=now,
        )
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[tbl.c.bucket_key],
            set_={
                "request_count": case(
                    (tbl.c.window_start <= cutoff, 1),
                    else_=tbl.c.request_count + 1,
                ),
                "window_start": case(
                    (tbl.c.window_start <= cutoff, now),
                    else_=tbl.c.window_start,
                ),
                "window_seconds": window_seconds,
                "updated_at": now,
            },
        ).returning(tbl.c.request_count, tbl.c.window_start)
        row = db.execute(upsert_stmt).one()
        count = int(row.request_count)
        window_start = _ensure_utc(row.window_start)
        db.commit()
    else:
        existing = db.scalar(select(RateLimitWindow).where(RateLimitWindow.bucket_key == bucket_key))
        if existing is None:
            existing = RateLimitWindow(
                bucket_key=bucket_key,
                window_start=now,
                window_seconds=window_seconds,
                request_count=1,
                updated_at=now,
            )
            db.add(existing)
            count = 1
            window_start = now
        else:
            existing_start = _ensure_utc(existing.window_start)
            if existing_start <= cutoff:
                existing.window_start = now
                existing.window_seconds = window_seconds
                existing.request_count = 1
                existing.updated_at = now
                count = 1
                window_start = now
            else:
                existing.request_count = int(existing.request_count or 0) + 1
                existing.window_seconds = window_seconds
                existing.updated_at = now
                count = existing.request_count
                window_start = existing_start
        db.commit()

    allowed = count <= max_requests
    remaining_seconds = (window_start + timedelta(seconds=window_seconds) - now).total_seconds()
    retry_after = max(int(math.ceil(remaining_seconds)), 1)
    return allowed, count, retry_after


def enforce_rate_limit(
    db: Session,
    *,
    bucket_key: str,
    max_requests: int,
    window_seconds: int,
) -> None:
    """Enforce a persistent database rate limit, raising HTTP 429 with Retry-After when exceeded."""
    allowed, _count, retry_after = check_and_increment_rate_limit(
        db,
        bucket_key=bucket_key,
        max_requests=max_requests,
        window_seconds=window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Limite de requisições excedido ({max_requests} por {window_seconds}s). "
                f"Tente novamente em {retry_after}s."
            ),
            headers={"Retry-After": str(retry_after)},
        )
