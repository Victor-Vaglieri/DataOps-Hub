"""Analytical report export endpoints (JSON and CSV with strict formula-injection protection)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db
from app.services.analytics_service import build_export_report_data, iter_export_csv_chunks

router = APIRouter(prefix="/reports", tags=["reports"])


@router.get("/export")
def export_report(
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    pipeline_id: str | None = Query(default=None),
    export_format: Literal["json", "csv"] = Query(default="json", alias="format"),
    db: Session = Depends(get_db),
) -> Response:
    """Export filtered operational run analytics as a downloadable JSON or CSV attachment."""
    summary, runs = build_export_report_data(
        db,
        date_from=date_from,
        date_to=date_to,
        pipeline_id=pipeline_id,
    )
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    if export_format == "csv":
        headers = {
            "Content-Disposition": f'attachment; filename="dataops-report-{stamp}.csv"',
            "Cache-Control": "no-store",
        }
        return StreamingResponse(
            iter_export_csv_chunks(runs),
            media_type="text/csv; charset=utf-8",
            headers=headers,
        )

    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "filters": {
            "from": date_from.isoformat() if date_from is not None else None,
            "to": date_to.isoformat() if date_to is not None else None,
            "pipeline_id": pipeline_id,
        },
        "summary": summary.model_dump(mode="json"),
        "runs": [item.model_dump(mode="json") for item in runs],
    }
    return JSONResponse(
        content=jsonable_encoder(payload),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="dataops-report-{stamp}.json"',
            "Cache-Control": "no-store",
        },
    )
