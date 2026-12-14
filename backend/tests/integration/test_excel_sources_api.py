"""TDD RED — Slice 6 Conector Excel .xlsx Seguro (API de Fontes + Pipeline E2E).

Contratos a cober (todos ainda ausentes na implementacao de producao):
- CRUD de Fonte Excel (Admin vs Demo) com validacao de header_row.
- Upload persistente POST /api/v1/sources/{id}/upload-excel.
- Teste de conectividade POST /api/v1/sources/{id}/test em fonte Excel.
- Pipeline E2E sobre fonte Excel (Extracao -> Qualidade Pandera -> Carga + Quarentena + Incidente).
"""

from __future__ import annotations

import base64
import hashlib
import io
import uuid
from collections.abc import Generator
from typing import Any

import pytest
import sqlalchemy as sa

try:
    import openpyxl  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover
    openpyxl = None  # type: ignore[assignment]

from tests.conftest import _clear_settings_cache

TEST_ENCRYPTION_KEY = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")

ORDERS_CORE_6_SCHEMA: dict[str, Any] = {
    "columns": {
        "order_id": {"type": "str", "nullable": False, "required": True},
        "customer_email": {"type": "str", "nullable": False, "required": True},
        "amount": {"type": "float", "nullable": False, "required": True},
        "currency": {"type": "str", "nullable": False, "required": True},
        "status": {"type": "str", "nullable": False, "required": True},
        "order_date": {"type": "datetime", "nullable": False, "required": True},
    }
}

ORDERS_FULL_6_SCHEMA = ORDERS_CORE_6_SCHEMA

XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _orders_quality_rules(*, failure_policy: str = "quarantine_partial") -> dict[str, Any]:
    return {
        "not_null": ["order_id", "customer_email", "amount", "currency", "status", "order_date"],
        "unique_keys": ["order_id"],
        "formats": {"customer_email": "email", "order_date": "datetime"},
        "consistency": [
            {"column": "amount", "op": "gt", "value": 0},
            {"column": "currency", "op": "allowed_values", "values": ["BRL", "USD", "EUR"]},
            {
                "column": "status",
                "op": "allowed_values",
                "values": ["paid", "shipped", "delivered"],
            },
        ],
        "failure_policy": failure_policy,
        "max_error_ratio": 1.0,
    }


def _build_xlsx_bytes(sheets: dict[str, list[list[Any]]]) -> bytes:
    if openpyxl is None:  # pragma: no cover
        raise RuntimeError("openpyxl nao instalado")
    workbook = openpyxl.Workbook()
    first = True
    for sheet_name, rows in sheets.items():
        if first:
            worksheet = workbook.active
            worksheet.title = sheet_name
            first = False
        else:
            worksheet = workbook.create_sheet(sheet_name)
        for row in rows:
            worksheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


VALID_XLSX_BYTES = _build_xlsx_bytes(
    {
        "Orders": [
            ["order_id", "customer_email", "amount", "currency", "status", "order_date"],
            ["ORD-2001", "ana@example.com", 150.50, "BRL", "paid", "2026-11-01T10:00:00Z"],
            ["ORD-2002", "bruno@example.com", 89.90, "BRL", "shipped", "2026-11-02T11:30:00Z"],
            ["ORD-2003", "carla@example.com", 320.00, "USD", "delivered", "2026-11-03T15:45:00Z"],
        ]
    }
)

INVALID_XLSX_BYTES = _build_xlsx_bytes(
    {
        "Orders": [
            ["order_id", "customer_email", "amount", "currency", "status", "order_date"],
            ["ORD-2001", "ana@example.com", 150.50, "BRL", "paid", "2026-11-01T10:00:00Z"],
            ["ORD-2002", "invalid-email", -10.0, "XYZ", "unknown", "not-a-date"],
        ]
    }
)


@pytest.fixture(autouse=True)
def _configure_slice6_encryption_env(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)
    monkeypatch.setenv("CREDENTIALS_KEY_VERSION", "1")
    _clear_settings_cache()
    yield
    _clear_settings_cache()


def _create_excel_source(
    seeded_client: Any,
    admin_headers: dict[str, str],
    *,
    name: str = "Excel Orders Source",
    config: dict[str, Any] | None = None,
) -> str:
    resp = seeded_client.post(
        "/api/v1/sources",
        headers=admin_headers,
        json={
            "name": name,
            "source_type": "excel",
            "config": config or {"sheet_name": "Orders", "header_row": 1},
        },
    )
    assert resp.status_code == 201, f"Expected 201 creating excel source, got {resp.status_code}: {resp.text}"
    return str(resp.json()["id"])


def _upload_excel(
    seeded_client: Any,
    admin_headers: dict[str, str],
    source_id: str,
    *,
    filename: str = "orders.xlsx",
    content: bytes = VALID_XLSX_BYTES,
    content_type: str = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
) -> Any:
    return seeded_client.post(
        f"/api/v1/sources/{source_id}/upload-excel",
        headers=admin_headers,
        files={"file": (filename, content, content_type)},
    )


def _build_xxe_xlsx() -> bytes:
    """Monta um ZIP com extensao .xlsx contendo um arquivo .xml com XXE."""
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook/>')
        zf.writestr("xl/evil.xml", '<!DOCTYPE foo [ <!ENTITY xxe "evil"> ]><root/>')
    return buffer.getvalue()


def _build_zipbomb_xlsx() -> bytes:
    """Monta um .xlsx com taxa de compressao muito alta (zip bomb leve)."""
    import zipfile

    raw = b"<root>" + b"A" * 100_000 + b"</root>"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook/>')
        zf.writestr("xl/big.xml", raw)
    return buffer.getvalue()


class TestExcelSourceCrud:
    """CRUD de Fonte Excel (Admin vs Demo) com validacao de header_row."""

    def test_admin_creates_excel_source_returns_201(
        self, seeded_client: Any, admin_headers: dict[str, str]
    ) -> None:
        source_id = _create_excel_source(seeded_client, admin_headers)
        detail = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        assert detail["source_type"] == "excel"
        assert detail["config"] == {"sheet_name": "Orders", "header_row": 1}

    def test_admin_updates_excel_source_config_returns_200(
        self, seeded_client: Any, admin_headers: dict[str, str]
    ) -> None:
        source_id = _create_excel_source(seeded_client, admin_headers)
        resp = seeded_client.patch(
            f"/api/v1/sources/{source_id}",
            headers=admin_headers,
            json={"config": {"sheet_name": "Clients", "header_row": 2}},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["config"] == {"sheet_name": "Clients", "header_row": 2}

    @pytest.mark.parametrize("bad_header_row", [0, 101])
    def test_invalid_header_row_in_create_and_update_returns_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        bad_header_row: int,
    ) -> None:
        create_resp = seeded_client.post(
            "/api/v1/sources",
            headers=admin_headers,
            json={
                "name": "Bad Header Row",
                "source_type": "excel",
                "config": {"sheet_name": "Orders", "header_row": bad_header_row},
            },
        )
        assert create_resp.status_code == 422, create_resp.text

        source_id = _create_excel_source(seeded_client, admin_headers)
        update_resp = seeded_client.patch(
            f"/api/v1/sources/{source_id}",
            headers=admin_headers,
            json={"config": {"header_row": bad_header_row}},
        )
        assert update_resp.status_code == 422, update_resp.text

    def test_demo_mode_blocked_for_excel_post_upload_and_test(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
    ) -> None:
        source_id = _create_excel_source(seeded_client, admin_headers)
        seeded_client.cookies.clear()

        # POST /api/v1/sources (excel) -> 403 em modo demo (sem autenticacao admin)
        resp = seeded_client.post(
            "/api/v1/sources",
            json={
                "name": "Demo Excel",
                "source_type": "excel",
                "config": {"sheet_name": "Orders", "header_row": 1},
            },
        )
        assert resp.status_code == 401, resp.text

        # POST /api/v1/sources/{id}/upload-excel -> 401
        resp = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-excel",
            files={"file": ("orders.xlsx", VALID_XLSX_BYTES, XLSX_CONTENT_TYPE)},
        )
        assert resp.status_code == 401, resp.text

        # POST /api/v1/sources/{id}/test -> 401
        resp = seeded_client.post(f"/api/v1/sources/{source_id}/test")
        assert resp.status_code == 401, resp.text


class TestExcelUploadEndpoint:
    """Upload persistente POST /api/v1/sources/{id}/upload-excel."""

    def test_upload_valid_xlsx_returns_201_and_metadata(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        db_engine: Any,
    ) -> None:
        source_id = _create_excel_source(seeded_client, admin_headers)
        resp = _upload_excel(seeded_client, admin_headers, source_id)
        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["file_format"] == "xlsx"
        assert isinstance(data["row_count"], int) and data["row_count"] > 0
        assert isinstance(data["sha256"], str) and len(data["sha256"]) == 64
        assert isinstance(data["size_bytes"], int) and data["size_bytes"] > 0
        assert data["sha256"] == hashlib.sha256(VALID_XLSX_BYTES).hexdigest()
        assert data["size_bytes"] == len(VALID_XLSX_BYTES)

        detail = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        upload = detail["active_csv_upload"]
        assert upload is not None
        assert upload["file_format"] == "xlsx"
        assert upload["filename"] == "orders.xlsx"
        assert upload["sha256"] == data["sha256"]

    def test_second_upload_replaces_previous_keeps_single_active(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        db_engine: Any,
    ) -> None:
        source_id = _create_excel_source(seeded_client, admin_headers)
        first = _upload_excel(seeded_client, admin_headers, source_id, filename="orders_v1.xlsx")
        assert first.status_code == 201
        second = _upload_excel(seeded_client, admin_headers, source_id, filename="orders_v2.xlsx")
        assert second.status_code == 201

        detail = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        upload = detail["active_csv_upload"]
        assert upload["filename"] == "orders_v2.xlsx"

        uploads_tbl = sa.table(
            "source_csv_uploads",
            sa.column("id", sa.Uuid),
            sa.column("data_source_id", sa.Uuid),
            sa.column("filename"),
            sa.column("is_active"),
        )
        with db_engine.connect() as conn:
            rows = conn.execute(
                sa.select(
                    uploads_tbl.c.id,
                    uploads_tbl.c.filename,
                    uploads_tbl.c.is_active,
                ).where(uploads_tbl.c.data_source_id == uuid.UUID(source_id))
            ).all()
        active_rows = [r for r in rows if bool(r[2]) is True]
        inactive_rows = [r for r in rows if bool(r[2]) is False]
        assert len(rows) == 2
        assert len(active_rows) == 1
        assert len(inactive_rows) == 1
        assert active_rows[0][1] == "orders_v2.xlsx"
        assert inactive_rows[0][1] == "orders_v1.xlsx"

    def test_upload_excel_to_csv_source_returns_400(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
    ) -> None:
        csv_resp = seeded_client.post(
            "/api/v1/sources",
            headers=admin_headers,
            json={"name": "CSV Source", "source_type": "csv", "config": {"delimiter": ","}},
        )
        assert csv_resp.status_code == 201
        csv_id = str(csv_resp.json()["id"])

        resp = _upload_excel(seeded_client, admin_headers, csv_id)
        assert resp.status_code == 400, resp.text

    def test_upload_file_larger_than_2mb_returns_413(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
    ) -> None:
        source_id = _create_excel_source(seeded_client, admin_headers)
        oversized = b"PK" + (b"\x00" * (2 * 1024 * 1024 + 1))
        resp = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-excel",
            headers=admin_headers,
            files={"file": ("too_large.xlsx", oversized, XLSX_CONTENT_TYPE)},
        )
        assert resp.status_code == 413, resp.text

    @pytest.mark.parametrize(
        ("filename", "content"),
        [
            ("corrupt.xlsx", b"not a zip at all"),
            ("csv_renamed.xlsx", b"order_id,customer_email\nORD-1,ana@example.com\n"),
            ("xxe.xlsx", _build_xxe_xlsx()),
            ("zipbomb.xlsx", _build_zipbomb_xlsx()),
        ],
    )
    def test_upload_invalid_xlsx_returns_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        filename: str,
        content: bytes,
    ) -> None:
        source_id = _create_excel_source(seeded_client, admin_headers)
        resp = _upload_excel(
            seeded_client,
            admin_headers,
            source_id,
            filename=filename,
            content=content,
        )
        assert resp.status_code == 422, f"{filename}: expected 422, got {resp.status_code}: {resp.text}"

    def test_upload_xlsx_missing_sheet_name_returns_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
    ) -> None:
        source_id = _create_excel_source(seeded_client, admin_headers)
        xlsx = _build_xlsx_bytes({"Orders": [["order_id"], ["ORD-1"]]})
        resp = _upload_excel(seeded_client, admin_headers, source_id, content=xlsx)
        # sheet_name "Orders" existe, mas configuracao aponta para aba ausente
        resp = seeded_client.patch(
            f"/api/v1/sources/{source_id}",
            headers=admin_headers,
            json={"config": {"sheet_name": "Inexistente", "header_row": 1}},
        )
        assert resp.status_code == 200, resp.text
        test_resp = _upload_excel(seeded_client, admin_headers, source_id, content=xlsx)
        assert test_resp.status_code == 422, test_resp.text

    def test_upload_and_test_do_not_leak_internal_exception_or_zip_entry_names(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Erro interno e entrada ZIP perigosa nao vazam detalhes internos nem nomes de entradas."""
        import zipfile

        source_id = _create_excel_source(seeded_client, admin_headers)

        # (a) Entrada ZIP com traversal de caminho: 422 sem vazar o nome da entrada interna.
        malicious_zip = io.BytesIO()
        with zipfile.ZipFile(malicious_zip, "w") as zf:
            zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
            zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook/>')
            zf.writestr("../sentinel_secret_entry_999.xml", "<root/>")
        resp = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-excel",
            headers=admin_headers,
            files={"file": ("malicious.xlsx", malicious_zip.getvalue(), XLSX_CONTENT_TYPE)},
        )
        assert resp.status_code == 422, resp.text
        assert "sentinel_secret_entry_999" not in resp.text

        # (b) Excecao interna generica: upload valido ativo, depois falha em inspect_excel_bytes.
        upload_resp = _upload_excel(seeded_client, admin_headers, source_id)
        assert upload_resp.status_code == 201, upload_resp.text

        def _boom(raw_bytes: bytes) -> None:
            raise RuntimeError("sentinel-internal-exc-detail-777")

        monkeypatch.setattr("app.services.source_service.inspect_excel_bytes", _boom)

        upload_err = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-excel",
            headers=admin_headers,
            files={"file": ("orders.xlsx", VALID_XLSX_BYTES, XLSX_CONTENT_TYPE)},
        )
        assert upload_err.status_code == 422, upload_err.text
        assert "sentinel-internal-exc-detail-777" not in upload_err.text

        test_err = seeded_client.post(f"/api/v1/sources/{source_id}/test", headers=admin_headers)
        assert test_err.status_code == 422, test_err.text
        assert "sentinel-internal-exc-detail-777" not in test_err.text


class TestExcelConnectivityTest:
    """Teste de conectividade POST /api/v1/sources/{id}/test em fonte Excel."""

    def test_test_excel_without_active_upload_returns_422_and_persists_error(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
    ) -> None:
        source_id = _create_excel_source(seeded_client, admin_headers)
        resp = seeded_client.post(f"/api/v1/sources/{source_id}/test", headers=admin_headers)
        assert resp.status_code == 422, resp.text
        refreshed = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        assert refreshed["last_test_status"] == "error"

    def test_test_excel_with_valid_upload_returns_ok(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
    ) -> None:
        source_id = _create_excel_source(seeded_client, admin_headers)
        upload_resp = _upload_excel(seeded_client, admin_headers, source_id)
        assert upload_resp.status_code == 201

        test_resp = seeded_client.post(f"/api/v1/sources/{source_id}/test", headers=admin_headers)
        assert test_resp.status_code == 200, test_resp.text
        payload = test_resp.json()
        assert payload["status"] == "ok"
        assert payload["source_type"] == "excel"
        assert "Orders" in payload["sheet_names"]
        assert payload["active_sheet"] == "Orders"
        assert payload["columns"] == [
            "order_id",
            "customer_email",
            "amount",
            "currency",
            "status",
            "order_date",
        ]
        assert isinstance(payload["dtypes"], dict)
        assert payload["sample_row_count"] == 3
        assert payload["size_bytes"] == len(VALID_XLSX_BYTES)

        refreshed = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        assert refreshed["last_test_status"] == "ok"

    def test_test_excel_multi_sheet_returns_sheet_names(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
    ) -> None:
        source_id = _create_excel_source(
            seeded_client,
            admin_headers,
            config={"sheet_name": "Clients", "header_row": 1},
        )
        multi_xlsx = _build_xlsx_bytes(
            {
                "Orders": [["order_id", "amount"], ["ORD-1", 100.0]],
                "Clients": [["client_id", "name"], ["C1", "Ana"]],
            }
        )
        upload_resp = _upload_excel(seeded_client, admin_headers, source_id, content=multi_xlsx)
        assert upload_resp.status_code == 201

        test_resp = seeded_client.post(f"/api/v1/sources/{source_id}/test", headers=admin_headers)
        assert test_resp.status_code == 200, test_resp.text
        payload = test_resp.json()
        assert "Orders" in payload["sheet_names"]
        assert "Clients" in payload["sheet_names"]
        assert payload["active_sheet"] == "Clients"
        assert payload["columns"] == ["client_id", "name"]


class TestExcelPipelineE2E:
    """Pipeline E2E sobre fonte Excel (Extracao -> Qualidade Pandera -> Carga + Quarentena + Incidente)."""

    def test_excel_e2e_partial_success_quarantine_and_incident(
        self,
        seeded_client: Any,
        seeded_db: Any,
        admin_headers: dict[str, str],
    ) -> None:
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        # Xlsx com linhas validas e invalidas (mesma qualidade do Slice 4)
        row_2006 = [
            "ORD-2006",
            "felipe.lima@example.com",
            175.25,
            "BRL",
            "unknown_status",
            "2026-11-06T16:10:00Z",
        ]
        row_2010 = [
            "ORD-2010",
            "joao.pereira@example.com",
            815.40,
            "BRL",
            "shipped",
            "2026-11-10T15:20:00Z",
        ]
        e2e_xlsx = _build_xlsx_bytes(
            {
                "Orders": [
                    ["order_id", "customer_email", "amount", "currency", "status", "order_date"],
                    ["ORD-2001", "ana.silva@example.com", 249.90, "BRL", "paid", "2026-11-01T10:15:00Z"],
                    ["ORD-2002", "invalid-email-format", 89.50, "BRL", "paid", "2026-11-02T14:22:00Z"],
                    ["ORD-2003", "carla.mendes@example.com", -150.00, "BRL", "paid", "2026-11-03T09:05:00Z"],
                    ["ORD-2004", "diego.alves@example.com", 45.00, "XYZ", "paid", "2026-11-04T18:40:00Z"],
                    ["ORD-2005", "", 520.75, "BRL", "delivered", "2026-11-05T11:30:00Z"],
                    row_2006,
                    ["ORD-2007", "gabriela.nunes@example.com", 640.00, "BRL", "delivered", "invalid-date"],
                    ["ORD-2001", "duplicate@example.com", 300.00, "BRL", "paid", "2026-11-09T12:45:00Z"],
                    row_2010,
                ]
            }
        )

        # 1. Criar fonte excel + upload
        source_id = _create_excel_source(seeded_client, admin_headers)
        upload_resp = _upload_excel(seeded_client, admin_headers, source_id, content=e2e_xlsx)
        assert upload_resp.status_code == 201, upload_resp.text

        # 2. Criar pipeline vinculado à fonte Excel
        pipe_resp = seeded_client.post(
            "/api/v1/pipelines",
            headers=admin_headers,
            json={
                "name": "Excel Orders E2E Pipeline",
                "description": "Slice 6 Excel E2E quality pipeline",
                "source_id": source_id,
                "target_dataset": "excel_orders_e2e_ds",
                "expected_schema_json": ORDERS_FULL_6_SCHEMA,
                "transform_rules_json": {"record_key_fields": ["order_id"]},
                "quality_rules_json": _orders_quality_rules(failure_policy="quarantine_partial"),
                "schedule_type": "manual",
                "is_active": True,
            },
        )
        assert pipe_resp.status_code == 201, pipe_resp.text
        pipeline_id = pipe_resp.json()["id"]

        # 3. Disparar execucao via API /trigger
        trig = seeded_client.post(
            f"/api/v1/pipelines/{pipeline_id}/trigger",
            headers=admin_headers,
        )
        assert trig.status_code == 202, trig.text
        run_id = str(trig.json()["run_id"])
        job_id = str(trig.json()["job_id"])

        # 4. Executar o job via worker/executor (padrao de test_pipelines_and_worker.py)
        claimed = claim_next_job(seeded_db, "worker-excel-e2e", lease_seconds=60)
        assert claimed is not None and str(claimed.id) == job_id
        execute_job(seeded_db, claimed, "worker-excel-e2e")
        seeded_db.commit()

        # 5. Verificar status PARTIAL_SUCCESS
        from app.db.models import JobQueue, PipelineRun

        run_row = seeded_db.get(PipelineRun, uuid.UUID(run_id))
        job_row = seeded_db.get(JobQueue, uuid.UUID(job_id))
        assert run_row is not None and job_row is not None
        assert run_row.status == "PARTIAL_SUCCESS", f"Expected PARTIAL_SUCCESS, got {run_row.status}"
        assert job_row.status == "COMPLETED"

        # 6. Registros validos persistidos em dataset_processed_records
        from app.db.models import (
            DatasetProcessedRecord,
            Incident,
            QualityReport,
            QuarantineRecord,
        )

        run_uuid = uuid.UUID(run_id)
        proc_rows = list(
            seeded_db.scalars(
                sa.select(DatasetProcessedRecord)
                .where(DatasetProcessedRecord.pipeline_run_id == run_uuid)
                .order_by(DatasetProcessedRecord.row_number.asc())
            ).all()
        )
        assert len(proc_rows) >= 1

        # 7. Linhas invalidas isoladas em quarantine_records
        quarantine_rows = list(
            seeded_db.scalars(
                sa.select(QuarantineRecord)
                .where(QuarantineRecord.pipeline_run_id == run_uuid)
                .order_by(QuarantineRecord.row_number.asc())
            ).all()
        )
        assert len(quarantine_rows) >= 1

        # 8. quality_reports gravado
        quality_row = seeded_db.scalar(
            sa.select(QualityReport).where(QualityReport.pipeline_run_id == run_uuid)
        )
        assert quality_row is not None

        # 9. Incident gerado idempotentemente
        incidents = list(
            seeded_db.scalars(sa.select(Incident).where(Incident.pipeline_run_id == run_uuid)).all()
        )
        assert len(incidents) >= 1
        assert all(inc.status == "open" for inc in incidents)

        # Idempotencia: re-executar nao duplica incidentes
        execute_job(seeded_db, claimed, "worker-excel-e2e-idem", chunksize=50)
        seeded_db.commit()
        incidents_second = list(
            seeded_db.scalars(sa.select(Incident).where(Incident.pipeline_run_id == run_uuid)).all()
        )
        assert len(incidents_second) == len(incidents)
        assert {inc.id for inc in incidents_second} == {inc.id for inc in incidents}
