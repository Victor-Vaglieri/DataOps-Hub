"""FastAPI application factory, /health check, and Prometheus /metrics endpoint."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.v1.deps import get_db
from app.api.v1.router import api_v1_router
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.models import AiAuditLog, Incident, JobQueue, PipelineRun, WorkerHeartbeat
from app.schemas.analytics import HealthResponse
from app.worker.runner import EmbeddedWorker

logger = logging.getLogger(__name__)

ASSISTANT_CHAT_MAX_BODY_BYTES = 65_536
_ASSISTANT_CHAT_PATH = "/api/v1/assistant/chat"


class AssistantChatBodyLimitMiddleware:
    """Pure ASGI body-size guard enforcing a hard 64 KB cap before JSON/Pydantic parsing."""

    def __init__(self, app: ASGIApp, *, max_bytes: int = ASSISTANT_CHAT_MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or str(scope.get("method", "")).upper() != "POST"
            or str(scope.get("path", "")).rstrip("/") != _ASSISTANT_CHAT_PATH
        ):
            await self.app(scope, receive, send)
            return

        for header_name, header_value in scope.get("headers") or ():
            if header_name.lower() == b"content-length":
                try:
                    declared_length = int(header_value.decode("ascii").strip())
                except (UnicodeDecodeError, ValueError):
                    declared_length = -1
                if declared_length > self.max_bytes:
                    response = self._too_large_response()
                    await response(scope, receive, send)
                    return
                break

        chunks: list[bytes] = []
        total_bytes = 0
        while True:
            message = await receive()
            msg_type = message.get("type")
            if msg_type == "http.disconnect":
                return
            if msg_type != "http.request":
                continue

            body_part = message.get("body", b"")
            if body_part:
                total_bytes += len(body_part)
                if total_bytes > self.max_bytes:
                    response = self._too_large_response()
                    await response(scope, receive, send)
                    return
                chunks.append(body_part)

            if not message.get("more_body", False):
                break

        buffered_body = b"".join(chunks)
        body_replayed = False

        async def _replay_receive() -> Message:
            nonlocal body_replayed
            if not body_replayed:
                body_replayed = True
                return {"type": "http.request", "body": buffered_body, "more_body": False}
            return await receive()

        await self.app(scope, _replay_receive, send)

    def _too_large_response(self) -> JSONResponse:
        return JSONResponse(
            status_code=413,
            content={
                "detail": (f"Payload da requisição excede o limite máximo de {self.max_bytes} bytes (64 KB).")
            },
        )


def _escape_prometheus_label(value: str) -> str:
    """Escape a Prometheus text exposition label value (\\, \", \\n, \\r)."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")


def _check_worker_status(db: Session, stale_seconds: int) -> str:
    """Inspect latest worker heartbeat and classify as ok, stale, or unknown."""
    latest_seen = db.scalar(select(func.max(WorkerHeartbeat.last_seen_at)))
    if latest_seen is None:
        return "unknown"
    if latest_seen.tzinfo is None:
        latest_seen = latest_seen.replace(tzinfo=UTC)
    threshold = datetime.now(UTC) - timedelta(seconds=stale_seconds)
    return "ok" if latest_seen >= threshold else "stale"


def create_app() -> FastAPI:
    """Instantiate and configure the DataOps Hub FastAPI application."""
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        current_settings = get_settings()
        embedded_worker: EmbeddedWorker | None = None
        if current_settings.embedded_worker:
            embedded_worker = EmbeddedWorker(settings=current_settings)
            embedded_worker.start()
        try:
            yield
        finally:
            if embedded_worker is not None:
                embedded_worker.stop(timeout=5.0)

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "DataOps Hub — Observabilidade, Qualidade de Dados Pandera, Quarentena, "
            "Incidentes e Assistente IA Read-Only (Slice 5)."
        ),
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    cors_origins = settings.cors_origin_list
    if any(origin == "*" for origin in cors_origins):
        raise ValueError(
            "Wildcard '*' is forbidden in cors_origins because allow_credentials=True is enabled."
        )

    application.add_middleware(
        AssistantChatBodyLimitMiddleware,
        max_bytes=ASSISTANT_CHAT_MAX_BODY_BYTES,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.get("/health", response_model=HealthResponse, tags=["observability"])
    def health_check(db: Session = Depends(get_db)) -> JSONResponse:
        """Report database reachability (503 on DB error) and worker heartbeat state."""
        current_settings = get_settings()
        try:
            db.execute(text("SELECT 1"))
        except Exception:
            logger.warning("Health check failed: database unreachable", exc_info=True)
            return JSONResponse(
                status_code=503,
                content={
                    "status": "degraded",
                    "database": "error",
                    "worker": "unknown",
                },
            )

        try:
            worker_state = _check_worker_status(
                db, stale_seconds=current_settings.worker_heartbeat_stale_seconds
            )
        except Exception:
            db.rollback()
            worker_state = "unknown"

        overall = "ok" if worker_state == "ok" else "degraded"
        return JSONResponse(
            status_code=200,
            content={
                "status": overall,
                "database": "ok",
                "worker": worker_state,
            },
        )

    @application.get("/metrics", response_class=PlainTextResponse, tags=["observability"])
    def prometheus_metrics(db: Session = Depends(get_db)) -> PlainTextResponse:
        """Expose operational and quality telemetry metrics in Prometheus text exposition format."""
        status_rows = db.execute(
            select(PipelineRun.status, func.count(PipelineRun.id)).group_by(PipelineRun.status)
        ).all()
        run_agg = db.execute(
            select(
                func.coalesce(func.sum(PipelineRun.rows_loaded), 0),
                func.coalesce(func.sum(PipelineRun.rows_quarantined), 0),
                func.coalesce(func.sum(PipelineRun.duration_ms), 0),
                func.count(PipelineRun.id),
            )
        ).one()
        rows_loaded_total = int(run_agg[0] or 0)
        rows_quarantined_total = int(run_agg[1] or 0)
        run_duration_seconds_sum = round(float(run_agg[2] or 0) / 1000.0, 6)
        run_duration_seconds_count = int(run_agg[3] or 0)

        open_incidents = int(db.scalar(select(func.count(Incident.id)).where(Incident.status == "open")) or 0)
        queue_depth = int(
            db.scalar(select(func.count(JobQueue.id)).where(JobQueue.status.in_(["QUEUED", "LEASED"]))) or 0
        )
        ai_request_rows = db.execute(
            select(AiAuditLog.provider, AiAuditLog.actor_type, func.count(AiAuditLog.id)).group_by(
                AiAuditLog.provider, AiAuditLog.actor_type
            )
        ).all()

        lines: list[str] = [
            "# HELP dataops_runs_total Total number of pipeline runs by execution status.",
            "# TYPE dataops_runs_total counter",
        ]
        if status_rows:
            for run_status, count in sorted(status_rows, key=lambda item: str(item[0])):
                safe_status = _escape_prometheus_label(str(run_status))
                lines.append(f'dataops_runs_total{{status="{safe_status}"}} {int(count)}')
        else:
            lines.append('dataops_runs_total{status="SUCCESS"} 0')

        lines.extend(
            [
                "# HELP dataops_open_incidents Current number of open operational incidents.",
                "# TYPE dataops_open_incidents gauge",
                f"dataops_open_incidents {open_incidents}",
                "# HELP dataops_queue_depth Current number of pending or locked jobs in PostgreSQL queue.",
                "# TYPE dataops_queue_depth gauge",
                f"dataops_queue_depth {queue_depth}",
                "# HELP dataops_rows_loaded_total Total validated rows loaded across pipeline runs.",
                "# TYPE dataops_rows_loaded_total counter",
                f"dataops_rows_loaded_total {rows_loaded_total}",
                "# HELP dataops_rows_quarantined_total Total invalid rows isolated in quarantine.",
                "# TYPE dataops_rows_quarantined_total counter",
                f"dataops_rows_quarantined_total {rows_quarantined_total}",
                "# HELP dataops_run_duration_seconds Cumulative pipeline run duration in seconds.",
                "# TYPE dataops_run_duration_seconds summary",
                f"dataops_run_duration_seconds_sum {run_duration_seconds_sum}",
                f"dataops_run_duration_seconds_count {run_duration_seconds_count}",
                "# HELP dataops_ai_requests_total Total AI Assistant requests by provider and actor.",
                "# TYPE dataops_ai_requests_total counter",
            ]
        )
        if ai_request_rows:
            for provider_val, actor_val, count in sorted(
                ai_request_rows, key=lambda item: (str(item[0]), str(item[1]))
            ):
                safe_provider = _escape_prometheus_label(str(provider_val))
                safe_actor = _escape_prometheus_label(str(actor_val))
                lines.append(
                    f'dataops_ai_requests_total{{provider="{safe_provider}",actor_type="{safe_actor}"}} '
                    f"{int(count)}"
                )
        else:
            lines.append('dataops_ai_requests_total{provider="mock",actor_type="demo"} 0')
        lines.append("")
        return PlainTextResponse(
            content="\n".join(lines),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    application.include_router(api_v1_router)
    return application


app = create_app()
