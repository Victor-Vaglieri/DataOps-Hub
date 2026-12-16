"""Chunked CSV and anti-SSRF REST source connectors returning Pandas DataFrames.

All yielded chunks preserve 1-based ``row_number`` indices across chunk boundaries
(``chunk.index.name == "row_number"``) to keep memory bounded within the 512 MB RAM budget.
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.encryption import decrypt_credentials
from app.core.ssrf import safe_fetch_rest
from app.db.models import DataSource, SourceCsvUpload
from app.engine.excel_reader import iter_excel_bytes_chunks
from app.engine.postgres_reader import iter_postgres_chunks
from app.services.source_service import _build_rest_headers_from_credentials

logger = logging.getLogger(__name__)

_REST_ENVELOPE_KEYS = ("items", "data", "results", "records")


class UpstreamHttpStatusError(RuntimeError):
    """Raised when an upstream REST endpoint returns a non-2xx HTTP status code."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code

    @property
    def is_transient(self) -> bool:
        """Return True for retryable upstream statuses (429, 5xx)."""
        return self.status_code == 429 or self.status_code >= 500


def _attach_row_number_index(chunk: pd.DataFrame, start_row: int) -> pd.DataFrame:
    """Attach a 1-based RangeIndex named 'row_number' to a DataFrame chunk."""
    chunk.index = pd.RangeIndex(start=start_row, stop=start_row + len(chunk), name="row_number")
    return chunk


def _iter_csv_bytes_chunks(
    content_bytes: bytes,
    *,
    delimiter: str = ",",
    encoding: str = "utf-8",
    chunksize: int = 500,
) -> Iterator[pd.DataFrame]:
    """Stream CSV bytes in fixed-size DataFrame chunks preserving 1-based row numbers."""
    if chunksize < 1:
        raise ValueError("chunksize must be >= 1.")

    reader = pd.read_csv(
        io.BytesIO(content_bytes),
        sep=delimiter,
        encoding=encoding,
        chunksize=chunksize,
    )
    row_offset = 1
    for chunk in reader:
        if len(chunk) == 0:
            continue
        _attach_row_number_index(chunk, row_offset)
        row_offset += len(chunk)
        yield chunk


def _get_active_upload(session: Session, source: DataSource, label: str) -> SourceCsvUpload:
    active_upload = session.scalar(
        select(SourceCsvUpload).where(
            SourceCsvUpload.data_source_id == source.id,
            SourceCsvUpload.is_active.is_(True),
        )
    )
    if active_upload is None:
        raise ValueError(
            f"Nenhum arquivo {label} ativo (active upload) encontrado para a fonte '{source.slug}'."
        )
    return active_upload


def extract_csv_chunks(
    session: Session,
    source: DataSource,
    *,
    chunksize: int = 500,
) -> Iterator[pd.DataFrame]:
    """Read the active CSV upload persisted in PostgreSQL ``source_csv_uploads`` in chunks."""
    if chunksize < 1:
        raise ValueError("chunksize must be >= 1.")

    active_upload = _get_active_upload(session, source, "CSV")

    config = dict(source.config_json or {})
    delimiter = str(config.get("delimiter") or ",")
    encoding = str(config.get("encoding") or "utf-8")

    logger.info(
        "Extracting CSV source in chunks",
        extra={
            "source_id": str(source.id),
            "upload_id": str(active_upload.id),
            "size_bytes": int(active_upload.size_bytes),
            "chunksize": chunksize,
        },
    )
    yield from _iter_csv_bytes_chunks(
        bytes(active_upload.content_bytes),
        delimiter=delimiter,
        encoding=encoding,
        chunksize=chunksize,
    )


def extract_excel_chunks(
    session: Session,
    source: DataSource,
    *,
    chunksize: int = 500,
) -> Iterator[pd.DataFrame]:
    """Read the active Excel (.xlsx) upload persisted in PostgreSQL ``source_csv_uploads`` in chunks."""
    if chunksize < 1:
        raise ValueError("chunksize must be >= 1.")

    active_upload = _get_active_upload(session, source, "Excel")

    config = dict(source.config_json or {})
    raw_sheet_name = config.get("sheet_name")
    sheet_name = (
        raw_sheet_name.strip() if isinstance(raw_sheet_name, str) and raw_sheet_name.strip() else None
    )
    raw_header_row = config.get("header_row", 1)
    if isinstance(raw_header_row, bool) or not isinstance(raw_header_row, int):
        raise ValueError("Configuração 'header_row' inválida para fonte Excel.")

    logger.info(
        "Extracting Excel source in chunks",
        extra={
            "source_id": str(source.id),
            "upload_id": str(active_upload.id),
            "size_bytes": int(active_upload.size_bytes),
            "chunksize": chunksize,
            "sheet_name": sheet_name,
            "header_row": raw_header_row,
        },
    )
    yield from iter_excel_bytes_chunks(
        bytes(active_upload.content_bytes),
        sheet_name=sheet_name,
        header_row=raw_header_row,
        chunksize=chunksize,
    )


def _extract_json_rows(parsed: Any, records_path: str | None = None) -> list[dict[str, Any]]:
    """Normalize a JSON array, enveloped object, or single object into a list of row dicts."""
    if isinstance(parsed, list):
        return [row if isinstance(row, dict) else {"value": row} for row in parsed]

    if isinstance(parsed, dict):
        if records_path:
            current: Any = parsed
            for segment in records_path.split("."):
                if isinstance(current, dict) and segment in current:
                    current = current[segment]
                else:
                    current = None
                    break
            if isinstance(current, list):
                return [row if isinstance(row, dict) else {"value": row} for row in current]

        for key in _REST_ENVELOPE_KEYS:
            nested = parsed.get(key)
            if isinstance(nested, list):
                return [row if isinstance(row, dict) else {"value": row} for row in nested]

        return [parsed]

    raise ValueError(f"Unsupported JSON payload root type: {type(parsed).__name__}.")


def extract_rest_chunks(
    source: DataSource,
    *,
    chunksize: int = 500,
) -> Iterator[pd.DataFrame]:
    """Fetch a REST data source via anti-SSRF ``safe_fetch_rest`` and yield DataFrame chunks."""
    if chunksize < 1:
        raise ValueError("chunksize must be >= 1.")

    config = dict(source.config_json or {})
    url = str(config.get("url") or "").strip()
    if not url:
        raise ValueError(f"Fonte REST '{source.slug}' não possui 'config.url' configurado.")

    method = str(config.get("method") or "GET").strip().upper()
    allow_http = bool(config.get("allow_http", False))
    records_path = str(config.get("records_path") or "").strip() or None

    headers: dict[str, str] = {}
    if source.credentials_encrypted:
        decrypted = decrypt_credentials(
            source.credentials_encrypted,
            source.id,
            key_version=source.credentials_key_version,
        )
        try:
            headers = _build_rest_headers_from_credentials(decrypted)
        finally:
            decrypted.clear()

    try:
        response = safe_fetch_rest(
            url,
            method=method,
            headers=dict(headers),
            allow_http=allow_http,
        )
    finally:
        headers.clear()

    logger.info(
        "Fetched REST source payload",
        extra={
            "source_id": str(source.id),
            "http_status": response.status_code,
            "content_type": response.content_type,
            "size_bytes": response.size_bytes,
            "redirect_hops": response.redirect_hops,
        },
    )

    if response.status_code >= 400:
        raise UpstreamHttpStatusError(
            status_code=response.status_code,
            message=f"Endpoint REST retornou HTTP {response.status_code}.",
        )

    content_type = response.content_type.lower()
    if "json" in content_type:
        try:
            parsed = json.loads(response.content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Resposta JSON inválida do endpoint REST: {exc}") from exc

        rows = _extract_json_rows(parsed, records_path=records_path)
        row_offset = 1
        for start in range(0, len(rows), chunksize):
            batch = rows[start : start + chunksize]
            if not batch:
                continue
            chunk = pd.DataFrame(batch)
            _attach_row_number_index(chunk, row_offset)
            row_offset += len(chunk)
            yield chunk
        return

    if "csv" in content_type:
        delimiter = str(config.get("delimiter") or ",")
        encoding = str(config.get("encoding") or "utf-8")
        yield from _iter_csv_bytes_chunks(
            response.content,
            delimiter=delimiter,
            encoding=encoding,
            chunksize=chunksize,
        )
        return

    raise ValueError(f"Tipo de conteúdo REST não suportado: '{response.content_type}'.")


def extract_postgres_chunks(
    source: DataSource,
    *,
    chunksize: int = 500,
) -> Iterator[pd.DataFrame]:
    """Stream chunks from a read-only external PostgreSQL source decrypting credentials safely."""
    if chunksize < 1:
        raise ValueError("chunksize must be >= 1.")
    if not source.credentials_encrypted:
        raise ValueError(f"Fonte PostgreSQL '{source.slug}' não possui credenciais configuradas.")

    decrypted = decrypt_credentials(
        source.credentials_encrypted,
        source.id,
        key_version=source.credentials_key_version,
    )
    try:
        logger.info(
            "Extracting PostgreSQL source in chunks",
            extra={
                "source_id": str(source.id),
                "chunksize": chunksize,
            },
        )
        yield from iter_postgres_chunks(
            dict(source.config_json or {}),
            decrypted,
            chunksize=chunksize,
        )
    finally:
        decrypted.clear()


def extract_source_chunks(
    session: Session,
    source: DataSource,
    *,
    chunksize: int = 500,
) -> Iterator[pd.DataFrame]:
    """Dispatch chunked extraction based on ``source.source_type`` ('csv', 'rest', 'excel', or 'postgres')."""
    source_type = (source.source_type or "").strip().lower()
    if source_type == "csv":
        yield from extract_csv_chunks(session, source, chunksize=chunksize)
        return
    if source_type == "rest":
        yield from extract_rest_chunks(source, chunksize=chunksize)
        return
    if source_type == "excel":
        yield from extract_excel_chunks(session, source, chunksize=chunksize)
        return
    if source_type == "postgres":
        yield from extract_postgres_chunks(source, chunksize=chunksize)
        return
    raise ValueError(f"Tipo de fonte '{source.source_type}' não suportado pelo motor de ingestão.")
