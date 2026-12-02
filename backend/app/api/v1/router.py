"""Aggregated v1 API router."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import admin, analytics, assistant, auth, incidents, pipelines, reports, runs, sources

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(auth.router)
api_v1_router.include_router(admin.router)
api_v1_router.include_router(analytics.router)
api_v1_router.include_router(reports.router)
api_v1_router.include_router(sources.router)
api_v1_router.include_router(pipelines.router)
api_v1_router.include_router(runs.router)
api_v1_router.include_router(incidents.router)
api_v1_router.include_router(assistant.router)
