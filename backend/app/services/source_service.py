"""Domain service for Data Sources CRUD, AES-256-GCM credentials, CSV uploads, and safe testing."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pandas as pd
from fastapi import HTTPException, UploadFile, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.encryption import CredentialsEncryptionError, decrypt_credentials, encrypt_credentials
from app.core.ssrf import SSRFBlockedError, safe_fetch_rest, validate_rest_url, validate_tcp_target
from app.db.models import DataSource, Pipeline, SourceCsvUpload, User
from app.engine.excel_reader import ExcelValidationError, inspect_excel_bytes
from app.engine.postgres_reader import (
    ALLOWED_POSTGRES_PORTS,
    PostgresConnectorError,
    PostgresValidationError,
    assert_not_internal_database,
    extract_postgres_credentials,
    inspect_postgres_source,
    parse_postgres_config,
)
from app.schemas.sources import (
    ActiveCsvUploadResponse,
    DataSourceCreateRequest,
    DataSourceResponse,
    DataSourceUpdateRequest,
    SourceTestResponse,
)

logger = logging.getLogger(__name__)

TWO_MB = 2 * 1024 * 1024
CSV_TEST_PREVIEW_ROWS = 50
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_FORBIDDEN_CUSTOM_HEADERS = frozenset({"host", "content-length", "transfer-encoding", "connection"})


def _slugify(value: str) -> str:
    cleaned = _SLUG_RE.sub("-", value.strip().lower()).strip("-")
    return (cleaned or "source")[:100]


def _generate_unique_slug(db: Session, requested_slug: str | None, name: str) -> str:
    base = _slugify(requested_slug or name)
    candidate = base
    suffix = 2
    while db.scalar(select(DataSource.id).where(DataSource.slug == candidate)) is not None:
        candidate = f"{base[:100]}-{suffix}"
        suffix += 1
    return candidate


def _parse_source_uuid(source_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(source_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Fonte de dados não encontrada.",
        ) from exc


def _get_source_or_404(db: Session, source_id: str) -> DataSource:
    parsed_id = _parse_source_uuid(source_id)
    source = db.scalar(select(DataSource).where(DataSource.id == parsed_id))
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Fonte de dados não encontrada.",
        )
    return source


def _serialize_active_upload(upload: SourceCsvUpload) -> ActiveCsvUploadResponse:
    return ActiveCsvUploadResponse(
        id=str(upload.id),
        filename=upload.filename,
        size_bytes=int(upload.size_bytes),
        sha256=upload.content_sha256,
        row_count=int(upload.row_count),
        file_format=upload.file_format or "csv",
        uploaded_at=upload.uploaded_at,
    )


def _serialize_upload(upload: SourceCsvUpload | None) -> ActiveCsvUploadResponse | None:
    if upload is None:
        return None
    return _serialize_active_upload(upload)


def _serialize_source(source: DataSource, active_upload: SourceCsvUpload | None) -> DataSourceResponse:
    has_creds = source.credentials_encrypted is not None and len(source.credentials_encrypted) > 0
    cred_keys = sorted(str(k) for k in (source.credential_keys_json or [])) if has_creds else []
    return DataSourceResponse(
        id=str(source.id),
        slug=source.slug,
        name=source.name,
        source_type=source.source_type,
        description=source.description,
        config=dict(source.config_json or {}),
        is_active=bool(source.is_active),
        is_demo_seed=bool(source.is_demo_seed),
        has_credentials=has_creds,
        credential_keys=cred_keys,
        credentials_key_version=int(source.credentials_key_version) if has_creds else None,
        last_tested_at=source.last_tested_at,
        last_test_status=source.last_test_status,
        active_csv_upload=_serialize_upload(active_upload),
        created_at=source.created_at,
        updated_at=source.updated_at,
    )


def _validate_rest_config(config: dict[str, Any]) -> None:
    url = config.get("url")
    if not isinstance(url, str) or not url.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Fontes do tipo 'rest' exigem 'config.url' preenchido.",
        )
    allow_http = bool(config.get("allow_http", False))
    try:
        validate_rest_url(url, allow_http=allow_http)
    except SSRFBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"URL REST bloqueada por proteção anti-SSRF: {exc}",
        ) from exc


def _validate_excel_config(config: dict[str, Any]) -> None:
    if "sheet_name" in config and config["sheet_name"] is not None:
        sheet_name = config["sheet_name"]
        if not isinstance(sheet_name, str) or not sheet_name.strip() or len(sheet_name.strip()) > 128:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Configuração 'sheet_name' deve ser uma string não vazia com até 128 caracteres.",
            )

    header_row = config.get("header_row", 1)
    if isinstance(header_row, bool) or not isinstance(header_row, int) or not (1 <= header_row <= 100):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Configuração 'header_row' deve ser um número inteiro entre 1 e 100.",
        )


def _extract_excel_params(config: dict[str, Any] | None) -> tuple[str | None, int]:
    cfg = dict(config or {})
    raw_sheet = cfg.get("sheet_name")
    sheet_name = raw_sheet.strip() if isinstance(raw_sheet, str) and raw_sheet.strip() else None
    raw_header = cfg.get("header_row", 1)
    header_row = raw_header if isinstance(raw_header, int) and not isinstance(raw_header, bool) else 1
    return sheet_name, header_row


def _validate_postgres_config(config: dict[str, Any]) -> None:
    try:
        parsed = parse_postgres_config(config)
        target = validate_tcp_target(
            parsed.host,
            parsed.port,
            allowed_ports=ALLOWED_POSTGRES_PORTS,
        )
        assert_not_internal_database(target)
    except (PostgresValidationError, SSRFBlockedError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except TimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Tempo limite excedido ao resolver DNS do host PostgreSQL.",
        ) from exc


def _validate_postgres_credentials(credentials: dict[str, str] | None) -> dict[str, str]:
    try:
        return extract_postgres_credentials(credentials)
    except PostgresValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc


def _build_rest_headers_from_credentials(credentials: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {}
    normalized_lower: dict[str, str] = {}
    for key, val in credentials.items():
        if val is None:
            continue
        str_val = str(val).strip()
        if not str_val:
            continue
        normalized_lower[str(key).strip().lower()] = str_val

    if "authorization" in normalized_lower:
        headers["Authorization"] = normalized_lower["authorization"]
    elif "bearer_token" in normalized_lower:
        token = normalized_lower["bearer_token"]
        headers["Authorization"] = token if token.lower().startswith("bearer ") else f"Bearer {token}"

    if "api_key" in normalized_lower:
        headers["X-API-Key"] = normalized_lower["api_key"]
    if "x_api_key" in normalized_lower:
        headers["X-API-Key"] = normalized_lower["x_api_key"]
    if "x-api-key" in normalized_lower:
        headers["X-API-Key"] = normalized_lower["x-api-key"]

    handled = {"authorization", "bearer_token", "api_key", "x_api_key", "x-api-key"}
    for key_lower, str_val in normalized_lower.items():
        if key_lower in handled:
            continue
        header_name = key_lower.replace("_", "-")
        if header_name in _FORBIDDEN_CUSTOM_HEADERS or not header_name:
            continue
        headers[header_name] = str_val

    return headers


def list_sources(db: Session, *, limit: int = 50, offset: int = 0) -> tuple[list[DataSourceResponse], int]:
    """List data sources with their active CSV upload metadata (Demo + Admin)."""
    total = int(db.scalar(select(func.count(DataSource.id))) or 0)
    sources = list(
        db.scalars(
            select(DataSource).order_by(DataSource.created_at.desc()).offset(offset).limit(limit)
        ).all()
    )
    source_ids = [s.id for s in sources]
    uploads_by_source: dict[uuid.UUID, SourceCsvUpload] = {}
    if source_ids:
        active_uploads = db.scalars(
            select(SourceCsvUpload).where(
                SourceCsvUpload.data_source_id.in_(source_ids),
                SourceCsvUpload.is_active.is_(True),
            )
        ).all()
        for upload in active_uploads:
            uploads_by_source[upload.data_source_id] = upload

    items = [_serialize_source(src, uploads_by_source.get(src.id)) for src in sources]
    return items, total


def get_source(db: Session, source_id: str) -> DataSourceResponse:
    """Return a single data source with sanitized metadata and active CSV upload."""
    source = _get_source_or_404(db, source_id)
    active_upload = db.scalar(
        select(SourceCsvUpload).where(
            SourceCsvUpload.data_source_id == source.id,
            SourceCsvUpload.is_active.is_(True),
        )
    )
    return _serialize_source(source, active_upload)


def create_source(db: Session, payload: DataSourceCreateRequest) -> DataSourceResponse:
    """Create a CSV, Excel, REST, or PostgreSQL data source with SSRF checks and AES-256-GCM credentials."""
    config = dict(payload.config or {})
    if payload.source_type == "rest":
        _validate_rest_config(config)
    elif payload.source_type == "excel":
        _validate_excel_config(config)
    elif payload.source_type == "postgres":
        _validate_postgres_config(config)

    source_uuid = uuid.uuid4()
    slug = _generate_unique_slug(db, payload.slug, payload.name)

    encrypted_blob: bytes | None = None
    key_version = 1
    credential_keys: list[str] = []

    if payload.source_type == "postgres":
        cleaned_creds = _validate_postgres_credentials(payload.credentials)
        try:
            encrypted_blob, key_version = encrypt_credentials(cleaned_creds, source_uuid)
            credential_keys = sorted(cleaned_creds.keys())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Erro de configuração da chave de criptografia de credenciais.",
            ) from exc
        finally:
            cleaned_creds.clear()
    elif payload.credentials:
        cleaned_creds = {str(k).strip(): str(v) for k, v in payload.credentials.items() if str(k).strip()}
        if cleaned_creds:
            try:
                encrypted_blob, key_version = encrypt_credentials(cleaned_creds, source_uuid)
                credential_keys = sorted(cleaned_creds.keys())
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Erro de configuração da chave de criptografia de credenciais.",
                ) from exc
            finally:
                cleaned_creds.clear()

    now = datetime.now(UTC)
    source = DataSource(
        id=source_uuid,
        slug=slug,
        name=payload.name.strip(),
        source_type=payload.source_type,
        description=payload.description,
        config_json=config,
        credentials_encrypted=encrypted_blob,
        credentials_key_version=key_version,
        credential_keys_json=credential_keys,
        is_demo_seed=False,
        is_active=payload.is_active,
        created_at=now,
        updated_at=now,
    )
    db.add(source)
    db.commit()
    db.refresh(source)

    logger.info(
        "Created data source",
        extra={
            "source_id": str(source.id),
            "source_type": source.source_type,
            "has_credentials": bool(encrypted_blob),
            "credential_keys": credential_keys,
        },
    )
    return _serialize_source(source, None)


def update_source(db: Session, source_id: str, payload: DataSourceUpdateRequest) -> DataSourceResponse:
    """Partially update a data source, revalidating SSRF and re-encrypting rotated credentials."""
    source = _get_source_or_404(db, source_id)

    if payload.config is not None:
        merged_config = {**(source.config_json or {}), **payload.config}
        if source.source_type == "rest":
            _validate_rest_config(merged_config)
        elif source.source_type == "excel":
            _validate_excel_config(merged_config)
        elif source.source_type == "postgres":
            _validate_postgres_config(merged_config)
        source.config_json = merged_config

    if payload.name is not None:
        source.name = payload.name.strip()
    if payload.description is not None:
        source.description = payload.description
    if payload.is_active is not None:
        source.is_active = payload.is_active

    if payload.credentials is not None:
        if source.source_type == "postgres":
            cleaned_creds = _validate_postgres_credentials(payload.credentials)
            try:
                encrypted_blob, key_version = encrypt_credentials(cleaned_creds, source.id)
                source.credentials_encrypted = encrypted_blob
                source.credentials_key_version = key_version
                source.credential_keys_json = sorted(cleaned_creds.keys())
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Erro de configuração da chave de criptografia de credenciais.",
                ) from exc
            finally:
                cleaned_creds.clear()
        else:
            cleaned_creds = {str(k).strip(): str(v) for k, v in payload.credentials.items() if str(k).strip()}
            if cleaned_creds:
                try:
                    encrypted_blob, key_version = encrypt_credentials(cleaned_creds, source.id)
                    source.credentials_encrypted = encrypted_blob
                    source.credentials_key_version = key_version
                    source.credential_keys_json = sorted(cleaned_creds.keys())
                except ValueError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        detail="Erro de configuração da chave de criptografia de credenciais.",
                    ) from exc
                finally:
                    cleaned_creds.clear()
            else:
                source.credentials_encrypted = None
                source.credential_keys_json = []

    source.updated_at = datetime.now(UTC)
    db.commit()
    db.refresh(source)

    active_upload = db.scalar(
        select(SourceCsvUpload).where(
            SourceCsvUpload.data_source_id == source.id,
            SourceCsvUpload.is_active.is_(True),
        )
    )
    logger.info(
        "Updated data source",
        extra={
            "source_id": str(source.id),
            "source_type": source.source_type,
            "has_credentials": bool(source.credentials_encrypted),
        },
    )
    return _serialize_source(source, active_upload)


def delete_source(db: Session, source_id: str) -> None:
    """Delete a custom data source if not demo-seeded and not linked to any pipelines."""
    source = _get_source_or_404(db, source_id)
    if source.is_demo_seed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Fontes de demonstração (is_demo_seed=True) não podem ser excluídas.",
        )

    linked_pipelines = int(
        db.scalar(select(func.count(Pipeline.id)).where(Pipeline.data_source_id == source.id)) or 0
    )
    if linked_pipelines > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Fonte vinculada a {linked_pipelines} pipeline(s). "
                "Remova ou reatribua os pipelines antes de excluir a fonte."
            ),
        )

    db.delete(source)
    db.commit()
    logger.info("Deleted custom data source", extra={"source_id": str(source.id)})


def _read_bounded_upload(file: UploadFile, *, label: str) -> bytes:
    """Read an uploaded file in streaming chunks up to TWO_MB, raising HTTP 413 if exceeded."""
    chunks = bytearray()
    chunk_size = 64 * 1024
    while True:
        chunk = file.file.read(chunk_size)
        if not chunk:
            break
        chunks.extend(chunk)
        if len(chunks) > TWO_MB:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Arquivo {label} excede o limite máximo permitido de 2 MB.",
            )
    return bytes(chunks)


def _persist_active_upload(
    db: Session,
    source: DataSource,
    *,
    filename: str,
    raw_bytes: bytes,
    row_count: int,
    file_format: str,
    uploaded_by: User,
) -> ActiveCsvUploadResponse:
    content_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    now = datetime.now(UTC)

    # Atomically deactivate previous active upload before inserting the new active version.
    db.execute(
        update(SourceCsvUpload)
        .where(
            SourceCsvUpload.data_source_id == source.id,
            SourceCsvUpload.is_active.is_(True),
        )
        .values(is_active=False)
    )
    db.flush()

    upload = SourceCsvUpload(
        data_source_id=source.id,
        filename=filename,
        content_sha256=content_sha256,
        size_bytes=len(raw_bytes),
        row_count=row_count,
        file_format=file_format,
        content_bytes=raw_bytes,
        is_active=True,
        storage_path=f"postgres://source_csv_uploads/{source.id}",
        uploaded_by=uploaded_by.id,
        uploaded_at=now,
        created_at=now,
    )
    db.add(upload)
    source.updated_at = now
    db.commit()
    db.refresh(upload)

    logger.info(
        "Persisted active source upload",
        extra={
            "source_id": str(source.id),
            "upload_id": str(upload.id),
            "file_format": file_format,
            "size_bytes": upload.size_bytes,
            "sha256": content_sha256[:12],
        },
    )
    return _serialize_active_upload(upload)


def upload_csv_to_source(
    db: Session,
    source_id: str,
    file: UploadFile,
    uploaded_by: User,
) -> ActiveCsvUploadResponse:
    """Validate and persist a CSV upload (<= 2 MB) directly into PostgreSQL source_csv_uploads."""
    source = _get_source_or_404(db, source_id)
    if source.source_type != "csv":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Upload CSV é permitido apenas para fontes do tipo 'csv'.",
        )

    raw_bytes = _read_bounded_upload(file, label="CSV")
    if not raw_bytes or not raw_bytes.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Arquivo CSV está vazio.",
        )

    try:
        decoded_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Arquivo CSV deve estar codificado em UTF-8 válido.",
        ) from exc

    if not decoded_text.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Arquivo CSV não contém dados válidos.",
        )

    delimiter = str((source.config_json or {}).get("delimiter") or ",")
    try:
        df = pd.read_csv(io.StringIO(decoded_text), sep=delimiter)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"CSV malformado ou ilegível: {exc}",
        ) from exc

    if len(df.columns) == 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Arquivo CSV não possui cabeçalho/colunas válidas.",
        )

    filename = (file.filename or "upload.csv").strip()[:255] or "upload.csv"
    return _persist_active_upload(
        db,
        source,
        filename=filename,
        raw_bytes=raw_bytes,
        row_count=int(len(df)),
        file_format="csv",
        uploaded_by=uploaded_by,
    )


def upload_excel_to_source(
    db: Session,
    source_id: str,
    file: UploadFile,
    uploaded_by: User,
) -> ActiveCsvUploadResponse:
    """Validate and persist a safe .xlsx upload (<= 2 MB) directly into PostgreSQL source_csv_uploads."""
    source = _get_source_or_404(db, source_id)
    if source.source_type != "excel":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Upload Excel é permitido apenas para fontes do tipo 'excel'.",
        )

    raw_bytes = _read_bounded_upload(file, label="Excel")
    sheet_name, header_row = _extract_excel_params(source.config_json)
    try:
        inspection = inspect_excel_bytes(
            raw_bytes,
            sheet_name=sheet_name,
            header_row=header_row,
            preview_rows=CSV_TEST_PREVIEW_ROWS,
        )
    except ExcelValidationError as exc:
        logger.warning(
            "Rejected invalid Excel upload",
            extra={"source_id": str(source.id), "error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.warning(
            "Failed to parse Excel upload",
            extra={"source_id": str(source.id), "error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Arquivo Excel .xlsx malformado ou ilegível.",
        ) from exc

    filename = (file.filename or "upload.xlsx").strip()[:255] or "upload.xlsx"
    return _persist_active_upload(
        db,
        source,
        filename=filename,
        raw_bytes=raw_bytes,
        row_count=inspection.total_rows,
        file_format="xlsx",
        uploaded_by=uploaded_by,
    )


def _inspect_rest_payload(content: bytes, content_type: str) -> tuple[list[str], int, dict[str, str]]:
    if "json" in content_type:
        try:
            parsed = json.loads(content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return [], 0, {}
        if isinstance(parsed, list):
            sample = parsed[:CSV_TEST_PREVIEW_ROWS]
            if sample and isinstance(sample[0], dict):
                cols = [str(k) for k in sample[0].keys()]
                dtypes = {str(k): type(v).__name__ for k, v in sample[0].items()}
                return cols, len(sample), dtypes
            return [], len(sample), {}
        if isinstance(parsed, dict):
            # Common REST envelope: {"items": [...]} or {"data": [...]}
            for envelope_key in ("items", "data", "results", "records"):
                nested = parsed.get(envelope_key)
                if isinstance(nested, list):
                    sample = nested[:CSV_TEST_PREVIEW_ROWS]
                    if sample and isinstance(sample[0], dict):
                        cols = [str(k) for k in sample[0].keys()]
                        dtypes = {str(k): type(v).__name__ for k, v in sample[0].items()}
                        return cols, len(sample), dtypes
                    return [], len(sample), {}
            cols = [str(k) for k in parsed.keys()]
            dtypes = {str(k): type(v).__name__ for k, v in parsed.items()}
            return cols, 1, dtypes
        return [], 0, {}

    if "csv" in content_type:
        try:
            df = pd.read_csv(io.BytesIO(content), nrows=CSV_TEST_PREVIEW_ROWS)
        except Exception:
            return [], 0, {}
        cols = [str(c) for c in df.columns]
        dtypes = {str(col): str(dtype) for col, dtype in df.dtypes.items()}
        return cols, int(len(df)), dtypes

    return [], 0, {}


def test_source_connection(db: Session, source_id: str) -> SourceTestResponse:
    """Run a lightweight connectivity & schema test for a CSV or REST data source."""
    source = _get_source_or_404(db, source_id)
    started = time.perf_counter()
    now = datetime.now(UTC)

    if source.source_type == "csv":
        active_upload = db.scalar(
            select(SourceCsvUpload).where(
                SourceCsvUpload.data_source_id == source.id,
                SourceCsvUpload.is_active.is_(True),
            )
        )
        if active_upload is None:
            source.last_tested_at = now
            source.last_test_status = "error"
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Nenhum arquivo CSV ativo encontrado para esta fonte. Faça upload antes de testar.",
            )

        delimiter = str((source.config_json or {}).get("delimiter") or ",")
        try:
            df = pd.read_csv(
                io.BytesIO(active_upload.content_bytes),
                sep=delimiter,
                nrows=CSV_TEST_PREVIEW_ROWS,
            )
        except Exception as exc:
            source.last_tested_at = now
            source.last_test_status = "error"
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Falha ao ler CSV persistido: {exc}",
            ) from exc

        columns = [str(col) for col in df.columns]
        dtypes = {str(col): str(dtype) for col, dtype in df.dtypes.items()}
        sample_row_count = int(len(df))
        latency_ms = max(int((time.perf_counter() - started) * 1000), 1)

        source.last_tested_at = now
        source.last_test_status = "ok"
        db.commit()

        logger.info(
            "Tested CSV data source",
            extra={
                "source_id": str(source.id),
                "status": "ok",
                "columns_count": len(columns),
                "sample_row_count": sample_row_count,
            },
        )
        return SourceTestResponse(
            source_id=str(source.id),
            source_type="csv",
            status="ok",
            last_test_status="ok",
            tested_at=now,
            message=(
                f"CSV '{active_upload.filename}' lido com sucesso "
                f"({len(columns)} colunas, {sample_row_count} linhas na amostra)."
            ),
            latency_ms=latency_ms,
            columns=columns,
            sample_row_count=sample_row_count,
            dtypes=dtypes,
            size_bytes=int(active_upload.size_bytes),
        )

    if source.source_type == "excel":
        active_upload = db.scalar(
            select(SourceCsvUpload).where(
                SourceCsvUpload.data_source_id == source.id,
                SourceCsvUpload.is_active.is_(True),
            )
        )
        if active_upload is None:
            source.last_tested_at = now
            source.last_test_status = "error"
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Nenhum arquivo Excel ativo encontrado para esta fonte. Faça upload antes de testar.",
            )

        sheet_name, header_row = _extract_excel_params(source.config_json)
        try:
            inspection = inspect_excel_bytes(
                bytes(active_upload.content_bytes),
                sheet_name=sheet_name,
                header_row=header_row,
                preview_rows=CSV_TEST_PREVIEW_ROWS,
            )
        except ExcelValidationError as exc:
            source.last_tested_at = now
            source.last_test_status = "error"
            db.commit()
            logger.warning(
                "Excel source validation failed during test",
                extra={"source_id": str(source.id), "error_type": type(exc).__name__},
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc
        except Exception as exc:
            source.last_tested_at = now
            source.last_test_status = "error"
            db.commit()
            logger.warning(
                "Failed to test Excel source",
                extra={"source_id": str(source.id), "error_type": type(exc).__name__},
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Falha ao ler arquivo Excel persistido.",
            ) from exc

        latency_ms = max(int((time.perf_counter() - started) * 1000), 1)
        source.last_tested_at = now
        source.last_test_status = "ok"
        db.commit()

        logger.info(
            "Tested Excel data source",
            extra={
                "source_id": str(source.id),
                "status": "ok",
                "active_sheet": inspection.active_sheet,
                "columns_count": len(inspection.columns),
                "sample_row_count": inspection.sample_row_count,
            },
        )
        return SourceTestResponse(
            source_id=str(source.id),
            source_type="excel",
            status="ok",
            last_test_status="ok",
            tested_at=now,
            message=(
                f"Excel '{active_upload.filename}' (aba '{inspection.active_sheet}') lido com sucesso "
                f"({len(inspection.columns)} colunas, {inspection.sample_row_count} linhas na amostra)."
            ),
            latency_ms=latency_ms,
            columns=inspection.columns,
            sample_row_count=inspection.sample_row_count,
            dtypes=inspection.dtypes,
            size_bytes=int(active_upload.size_bytes),
            sheet_names=inspection.sheet_names,
            active_sheet=inspection.active_sheet,
        )

    if source.source_type == "rest":
        config = dict(source.config_json or {})
        url = str(config.get("url") or "").strip()
        method = str(config.get("method") or "GET").strip().upper()
        allow_http = bool(config.get("allow_http", False))
        if not url:
            source.last_tested_at = now
            source.last_test_status = "error"
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Fonte REST não possui 'config.url' configurado.",
            )

        headers: dict[str, str] = {}
        if source.credentials_encrypted:
            try:
                decrypted = decrypt_credentials(
                    source.credentials_encrypted,
                    source.id,
                    key_version=source.credentials_key_version,
                )
            except CredentialsEncryptionError as exc:
                source.last_tested_at = now
                source.last_test_status = "error"
                db.commit()
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Não foi possível descriptografar as credenciais da fonte.",
                ) from exc
            headers = _build_rest_headers_from_credentials(decrypted)
            decrypted.clear()

        try:
            rest_response = safe_fetch_rest(
                url,
                method=method,
                headers=headers,
                allow_http=allow_http,
            )
        except SSRFBlockedError as exc:
            source.last_tested_at = now
            source.last_test_status = "blocked"
            db.commit()
            logger.warning(
                "Blocked SSRF attempt during REST source test",
                extra={"source_id": str(source.id), "status": "blocked"},
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Requisição bloqueada por proteção anti-SSRF: {exc}",
            ) from exc
        except httpx.HTTPError as exc:
            source.last_tested_at = now
            source.last_test_status = "error"
            db.commit()
            logger.warning(
                "Upstream HTTP error during REST source test",
                extra={"source_id": str(source.id), "status": "error", "error_type": type(exc).__name__},
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Falha de rede ao consultar endpoint REST ({type(exc).__name__}).",
            ) from exc
        finally:
            headers.clear()

        latency_ms = max(int((time.perf_counter() - started) * 1000), 1)
        is_ok = 200 <= rest_response.status_code < 400
        test_status = "ok" if is_ok else "error"
        columns, sample_row_count, dtypes = (
            _inspect_rest_payload(rest_response.content, rest_response.content_type) if is_ok else ([], 0, {})
        )

        source.last_tested_at = now
        source.last_test_status = test_status
        db.commit()

        logger.info(
            "Tested REST data source",
            extra={
                "source_id": str(source.id),
                "status": test_status,
                "http_status": rest_response.status_code,
                "redirect_hops": rest_response.redirect_hops,
                "size_bytes": rest_response.size_bytes,
            },
        )
        return SourceTestResponse(
            source_id=str(source.id),
            source_type="rest",
            status=test_status,
            last_test_status=test_status,
            tested_at=now,
            message=(
                f"Endpoint REST respondeu HTTP {rest_response.status_code} ({rest_response.content_type})."
                if is_ok
                else f"Endpoint REST retornou HTTP {rest_response.status_code}."
            ),
            latency_ms=latency_ms,
            columns=columns,
            sample_row_count=sample_row_count,
            dtypes=dtypes,
            http_status=rest_response.status_code,
            content_type=rest_response.content_type,
            size_bytes=rest_response.size_bytes,
            redirect_hops=rest_response.redirect_hops,
        )

    if source.source_type == "postgres":
        if not source.credentials_encrypted:
            source.last_tested_at = now
            source.last_test_status = "error"
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Fonte PostgreSQL não possui credenciais configuradas.",
            )

        try:
            decrypted = decrypt_credentials(
                source.credentials_encrypted,
                source.id,
                key_version=source.credentials_key_version,
            )
        except CredentialsEncryptionError as exc:
            source.last_tested_at = now
            source.last_test_status = "error"
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Não foi possível descriptografar as credenciais da fonte.",
            ) from exc

        try:
            pg_inspection = inspect_postgres_source(
                dict(source.config_json or {}),
                decrypted,
                preview_rows=CSV_TEST_PREVIEW_ROWS,
            )
        except SSRFBlockedError as exc:
            source.last_tested_at = now
            source.last_test_status = "blocked"
            db.commit()
            logger.warning(
                "Blocked SSRF attempt during PostgreSQL source test",
                extra={"source_id": str(source.id), "status": "blocked"},
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Conexão PostgreSQL bloqueada por proteção anti-SSRF: {exc}",
            ) from exc
        except PostgresValidationError as exc:
            source.last_tested_at = now
            source.last_test_status = "error"
            db.commit()
            logger.warning(
                "PostgreSQL source validation failed during test",
                extra={"source_id": str(source.id), "error_type": type(exc).__name__},
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc
        except PostgresConnectorError as exc:
            source.last_tested_at = now
            source.last_test_status = "error"
            db.commit()
            logger.warning(
                "PostgreSQL connector error during source test",
                extra={
                    "source_id": str(source.id),
                    "error_type": type(exc).__name__,
                    "category": exc.category,
                    "is_transient": exc.is_transient,
                },
            )
            http_status = (
                status.HTTP_502_BAD_GATEWAY if exc.is_transient else status.HTTP_422_UNPROCESSABLE_CONTENT
            )
            raise HTTPException(status_code=http_status, detail=str(exc)) from exc
        except Exception as exc:
            source.last_tested_at = now
            source.last_test_status = "error"
            db.commit()
            logger.warning(
                "Unexpected error during PostgreSQL source test",
                extra={"source_id": str(source.id), "error_type": type(exc).__name__},
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Falha ao conectar ou inspecionar PostgreSQL externo ({type(exc).__name__}).",
            ) from exc
        finally:
            decrypted.clear()

        latency_ms = max(int((time.perf_counter() - started) * 1000), 1)
        source.last_tested_at = now
        source.last_test_status = "ok"
        db.commit()

        logger.info(
            "Tested PostgreSQL data source",
            extra={
                "source_id": str(source.id),
                "status": "ok",
                "schema": pg_inspection.schema,
                "table": pg_inspection.table,
                "columns_count": len(pg_inspection.columns),
                "sample_row_count": pg_inspection.sample_row_count,
            },
        )
        return SourceTestResponse(
            source_id=str(source.id),
            source_type="postgres",
            status="ok",
            last_test_status="ok",
            tested_at=now,
            message=(
                f"PostgreSQL '{pg_inspection.schema}.{pg_inspection.table}' conectado com sucesso "
                f"({len(pg_inspection.columns)} colunas, {pg_inspection.sample_row_count} linhas na amostra)."
            ),
            latency_ms=latency_ms,
            columns=pg_inspection.columns,
            sample_row_count=pg_inspection.sample_row_count,
            dtypes=pg_inspection.dtypes,
            schema_name=pg_inspection.schema,
            table_name=pg_inspection.table,
        )

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Tipo de fonte '{source.source_type}' não suportado para teste.",
    )
