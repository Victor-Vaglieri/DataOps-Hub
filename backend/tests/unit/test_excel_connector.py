"""TDD RED — Slice 6 Conector Excel .xlsx Seguro (app.engine.excel_reader e despacho em connectors).

Contratos a cobrir (todos ainda ausentes na implementação de produção):
- pyproject.toml declara openpyxl e nao declara xlrd.
- Constantes de seguranca de app.engine.excel_reader.
- ExcelValidationError (subclasse de ValueError).
- validate_excel_bytes: aceita .xlsx valido, bloqueia payloads perigosos.
- inspect_excel_bytes: inspecao de abas, colunas, tipos, linhas; rejeita invalidos.
- iter_excel_bytes_chunks: chunks com row_number 1-based contiguo.
- extract_excel_chunks / extract_source_chunks despacho para source_type == "excel".
- Modelo SourceCsvUpload.file_format e migracao alembic 0006.
"""

from __future__ import annotations

import hashlib
import importlib
import io
import re
import tomllib
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

try:  # openpyxl pode nao estar instalado no ambiente de producao ainda
    import openpyxl  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - esperado no TDD RED antes da instalacao
    openpyxl = None  # type: ignore[assignment]

REPO_ROOT = Path(__file__).resolve().parents[3]
PYPROJECT_TOML = REPO_ROOT / "backend" / "pyproject.toml"


# ---------------------------------------------------------------------------
# Helpers de montagem de payloads .xlsx em memoria
# ---------------------------------------------------------------------------


def _build_xlsx_bytes(sheets: dict[str, list[list[Any]]]) -> bytes:
    """Cria um .xlsx OOXML valido em memoria com openpyxl.Workbook."""
    if openpyxl is None:  # pragma: no cover
        raise RuntimeError("openpyxl nao esta instalado no ambiente de teste")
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


def _single_sheet_xlsx() -> bytes:
    return _build_xlsx_bytes(
        {
            "Orders": [
                ["order_id", "customer_email", "amount", "currency", "status", "order_date"],
                ["ORD-2001", "ana@example.com", 150.50, "BRL", "paid", "2026-11-01"],
                ["ORD-2002", "bruno@example.com", 89.90, "BRL", "shipped", "2026-11-02"],
                ["ORD-2003", "carla@example.com", 320.00, "USD", "delivered", "2026-11-03"],
            ]
        }
    )


def _multi_sheet_xlsx() -> bytes:
    return _build_xlsx_bytes(
        {
            "Orders": [
                ["order_id", "amount", "status"],
                ["ORD-1", 100.0, "paid"],
                ["ORD-2", 200.0, "shipped"],
            ],
            "Clients": [
                ["client_id", "name"],
                ["C1", "Ana"],
                ["C2", "Bruno"],
            ],
        }
    )


def _csv_renamed_to_xlsx() -> bytes:
    return b"order_id,customer_email\nORD-2001,ana@example.com\n"


def _xxe_xlsx() -> bytes:
    """Monta um ZIP com extensao .xlsx contendo um arquivo .xml com XXE."""
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook/>')
        zf.writestr("xl/evil.xml", '<!DOCTYPE foo [ <!ENTITY xxe "evil"> ]><root/>')
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# 1. Dependencias pyproject.toml
# ---------------------------------------------------------------------------


def _read_pyproject_dependencies() -> list[str]:
    text = PYPROJECT_TOML.read_text(encoding="utf-8")
    return list(tomllib.loads(text)["project"]["dependencies"])


def test_pyproject_declares_openpyxl_and_not_xlrd() -> None:
    """openpyxl deve estar em dependencies e xlrd nao deve estar presente."""
    deps = _read_pyproject_dependencies()
    assert any(dep.lower().startswith("openpyxl") for dep in deps), (
        f"openpyxl nao declarado em dependencies: {deps}"
    )
    assert not any(dep.lower().startswith("xlrd") for dep in deps), (
        f"xlrd nao deve estar presente (suporte estrito a .xlsx): {deps}"
    )


# ---------------------------------------------------------------------------
# 2. Modulo app.engine.excel_reader (constantes, excecao, funcoes)
# ---------------------------------------------------------------------------


def _import_excel_reader() -> Any:
    return importlib.import_module("app.engine.excel_reader")


def test_excel_reader_constants() -> None:
    module = _import_excel_reader()
    assert module.MAX_EXCEL_UPLOAD_BYTES == 2 * 1024 * 1024
    assert module.MAX_EXCEL_UNCOMPRESSED_BYTES == 15 * 1024 * 1024
    assert module.MAX_EXCEL_COMPRESSION_RATIO == 50.0
    assert module.MAX_EXCEL_ZIP_ENTRIES == 200
    assert module.MAX_EXCEL_ROWS == 50_000
    assert module.MAX_EXCEL_COLS == 200


def test_excel_validation_error_is_value_error_subclass() -> None:
    module = _import_excel_reader()
    assert issubclass(module.ExcelValidationError, ValueError)


# validate_excel_bytes
class TestValidateExcelBytes:
    def test_accepts_valid_xlsx_created_via_openpyxl(self) -> None:
        module = _import_excel_reader()
        module.validate_excel_bytes(_single_sheet_xlsx())  # nao deve levantar

    def test_rejects_empty_payload(self) -> None:
        module = _import_excel_reader()
        with pytest.raises(module.ExcelValidationError):
            module.validate_excel_bytes(b"")

    def test_rejects_non_zip_csv_renamed_to_xlsx(self) -> None:
        module = _import_excel_reader()
        with pytest.raises(module.ExcelValidationError):
            module.validate_excel_bytes(_csv_renamed_to_xlsx())

    def test_rejects_zip_without_content_types_or_workbook(self) -> None:
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("random.txt", "conteudo")
        module = _import_excel_reader()
        with pytest.raises(module.ExcelValidationError):
            module.validate_excel_bytes(buffer.getvalue())

    def test_rejects_path_traversal_entry(self) -> None:
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
            zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook/>')
            zf.writestr("../evil.xml", "<root/>")
        module = _import_excel_reader()
        with pytest.raises(module.ExcelValidationError):
            module.validate_excel_bytes(buffer.getvalue())

    def test_rejects_absolute_path_entry(self) -> None:
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
            zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook/>')
            zf.writestr("/evil.xml", "<root/>")
        module = _import_excel_reader()
        with pytest.raises(module.ExcelValidationError):
            module.validate_excel_bytes(buffer.getvalue())

    def test_rejects_encrypted_entry_flag_bits(self) -> None:
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
            info = zipfile.ZipInfo("xl/workbook.xml")
            info.flag_bits = 0x1  # encryptado
            zf.writestr(info, '<?xml version="1.0"?><workbook/>')
        buf = bytearray(buffer.getvalue())
        # No Python 3.12, writestr(info, ...) zera info.flag_bits no ZIP final;
        # força o bit 0x01 (criptografado) nos cabeçalhos local e central de xl/workbook.xml.
        target = b"xl/workbook.xml"
        # (assinatura, offset da flag_bits, offset do nlen, offset do nome)
        for sig, flag_off, nlen_off, name_off in (
            (b"PK\x03\x04", 6, 26, 30),  # cabeçalho local da entrada
            (b"PK\x01\x02", 8, 28, 46),  # cabeçalho do diretório central da entrada
        ):
            start = 0
            found = False
            while True:
                idx = buf.find(sig, start)
                if idx == -1:
                    break
                nlen = int.from_bytes(buf[idx + nlen_off : idx + nlen_off + 2], "little")
                name = bytes(buf[idx + name_off : idx + name_off + nlen])
                if name == target:
                    offset = idx + flag_off
                    current = int.from_bytes(buf[offset : offset + 2], "little")
                    buf[offset : offset + 2] = (current | 0x1).to_bytes(2, "little")
                    found = True
                    break
                start = idx + 1
            assert found, f"cabecalho {sig!r} de {target.decode()} nao encontrado"
        with zipfile.ZipFile(io.BytesIO(bytes(buf))) as zf:
            assert any(i.flag_bits & 0x1 for i in zf.infolist()), (
                "bit de criptografia nao esta setado nas entradas do ZIP"
            )
        module = _import_excel_reader()
        with pytest.raises(module.ExcelValidationError):
            module.validate_excel_bytes(bytes(buf))

    def test_rejects_excess_zip_entries(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import zipfile

        module = _import_excel_reader()
        monkeypatch.setattr(module, "MAX_EXCEL_ZIP_ENTRIES", 3)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
            zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook/>')
            zf.writestr("xl/a.xml", "<root/>")
            zf.writestr("xl/b.xml", "<root/>")
        with pytest.raises(module.ExcelValidationError):
            module.validate_excel_bytes(buffer.getvalue())

    def test_rejects_zip_bomb_uncompressed_size(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import zipfile

        module = _import_excel_reader()
        monkeypatch.setattr(module, "MAX_EXCEL_UNCOMPRESSED_BYTES", 64)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
            zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook/>')
            zf.writestr("xl/big.xml", "A" * 200)
        with pytest.raises(module.ExcelValidationError):
            module.validate_excel_bytes(buffer.getvalue())

    def test_rejects_zip_bomb_compression_ratio(self, monkeypatch: pytest.MonkeyPatch) -> None:
        module = _import_excel_reader()
        monkeypatch.setattr(module, "MAX_EXCEL_COMPRESSION_RATIO", 2.0)
        raw = b"<root>" + b"A" * 50_000 + b"</root>"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
            zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook/>')
            zf.writestr("xl/big.xml", raw)
        with pytest.raises(module.ExcelValidationError):
            module.validate_excel_bytes(buffer.getvalue())

    def test_rejects_padded_zip_with_single_bomb_member(self) -> None:
        """Membro-bomba individual diluido por padding: razao global baixa, razao por membro alta."""
        import random

        module = _import_excel_reader()
        bomb_xml = b"<root>" + b"A" * 50_000 + b"</root>"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
            zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook/>')
            info_padding = zipfile.ZipInfo("xl/padding.bin")
            info_padding.compress_type = zipfile.ZIP_STORED
            zf.writestr(info_padding, random.Random(42).randbytes(200_000))
            info_bomb = zipfile.ZipInfo("xl/bomb.xml")
            info_bomb.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info_bomb, bomb_xml)
        payload = buffer.getvalue()

        # Sanidade da montagem: razao global abaixo de 2.0x; razao do membro-bomba acima de 50x.
        with zipfile.ZipFile(io.BytesIO(payload)) as check:
            bomb_info = next(i for i in check.infolist() if i.filename == "xl/bomb.xml")
            assert bomb_info.file_size / max(bomb_info.compress_size, 1) > module.MAX_EXCEL_COMPRESSION_RATIO
            total_uncompressed = sum(i.file_size for i in check.infolist())
        assert total_uncompressed / max(len(payload), 1) < 2.0

        with pytest.raises(module.ExcelValidationError):
            module.validate_excel_bytes(payload)

    def test_rejects_xxe_in_xml_or_rels(self) -> None:
        module = _import_excel_reader()
        with pytest.raises(module.ExcelValidationError):
            module.validate_excel_bytes(_xxe_xlsx())


# inspect_excel_bytes
class TestInspectExcelBytes:
    def test_valid_single_sheet_returns_inspection_object(self) -> None:
        module = _import_excel_reader()
        result = module.inspect_excel_bytes(_single_sheet_xlsx())
        assert result.sheet_names == ["Orders"]
        assert result.active_sheet == "Orders"
        assert result.columns == [
            "order_id",
            "customer_email",
            "amount",
            "currency",
            "status",
            "order_date",
        ]
        assert isinstance(result.dtypes, dict)
        assert result.total_rows == 3
        assert result.sample_row_count == 3

    def test_multi_sheet_selects_specific_sheet(self) -> None:
        module = _import_excel_reader()
        result = module.inspect_excel_bytes(_multi_sheet_xlsx(), sheet_name="Clients")
        assert result.sheet_names == ["Orders", "Clients"]
        assert result.active_sheet == "Clients"
        assert result.columns == ["client_id", "name"]
        assert result.total_rows == 2

    def test_header_row_greater_than_one(self) -> None:
        xlsx = _build_xlsx_bytes(
            {
                "Orders": [
                    ["Titulo da Planilha"],  # linha 1 (titulo)
                    ["order_id", "amount", "status"],  # linha 2 (cabecalho)
                    ["ORD-1", 100.0, "paid"],
                ]
            }
        )
        module = _import_excel_reader()
        result = module.inspect_excel_bytes(xlsx, header_row=2)
        assert result.columns == ["order_id", "amount", "status"]
        assert result.total_rows == 1

    def test_nonexistent_sheet_raises(self) -> None:
        module = _import_excel_reader()
        with pytest.raises(module.ExcelValidationError):
            module.inspect_excel_bytes(_single_sheet_xlsx(), sheet_name="Inexistente")

    def test_header_row_less_than_one_raises(self) -> None:
        module = _import_excel_reader()
        with pytest.raises(module.ExcelValidationError):
            module.inspect_excel_bytes(_single_sheet_xlsx(), header_row=0)

    def test_empty_sheet_without_header_raises(self) -> None:
        module = _import_excel_reader()
        empty_xlsx = _build_xlsx_bytes({"Vazia": []})
        with pytest.raises(module.ExcelValidationError):
            module.inspect_excel_bytes(empty_xlsx)

    def test_excess_columns_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        module = _import_excel_reader()
        monkeypatch.setattr(module, "MAX_EXCEL_COLS", 3)
        with pytest.raises(module.ExcelValidationError):
            module.inspect_excel_bytes(_single_sheet_xlsx())

    def test_excess_rows_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        module = _import_excel_reader()
        monkeypatch.setattr(module, "MAX_EXCEL_ROWS", 2)
        with pytest.raises(module.ExcelValidationError):
            module.inspect_excel_bytes(_single_sheet_xlsx())


# iter_excel_bytes_chunks
class TestIterExcelBytesChunks:
    def test_yields_chunks_respecting_chunksize_with_continuous_row_number(self) -> None:
        module = _import_excel_reader()
        chunks = list(module.iter_excel_bytes_chunks(_single_sheet_xlsx(), chunksize=2))
        assert len(chunks) == 2
        assert [list(chunk.index) for chunk in chunks] == [[1, 2], [3]]
        for chunk in chunks:
            assert chunk.index.name == "row_number"

    def test_ignores_completely_empty_rows(self) -> None:
        xlsx = _build_xlsx_bytes(
            {
                "Orders": [
                    ["order_id", "amount"],
                    ["ORD-1", 100.0],
                    [None, None],
                    ["ORD-2", 200.0],
                ]
            }
        )
        module = _import_excel_reader()
        chunks = list(module.iter_excel_bytes_chunks(xlsx, chunksize=50))
        assert len(chunks) == 1
        assert len(chunks[0]) == 2

    def test_rejects_chunksize_less_than_one(self) -> None:
        module = _import_excel_reader()
        with pytest.raises(ValueError):
            list(module.iter_excel_bytes_chunks(_single_sheet_xlsx(), chunksize=0))


# Despacho em app.engine.connectors
class TestConnectorsDispatch:
    def _make_excel_source(self, db_session: Any, config: dict[str, Any]) -> Any:
        from app.db.models import DataSource

        source = DataSource(
            id=uuid.uuid4(),
            slug="excel-source",
            name="Excel Source",
            source_type="excel",
            config_json=config,
            is_demo_seed=False,
            is_active=True,
        )
        db_session.add(source)
        db_session.commit()
        db_session.refresh(source)
        return source

    def _make_active_upload(self, db_session: Any, source: Any, content_bytes: bytes) -> Any:
        from app.db.models import SourceCsvUpload

        upload = SourceCsvUpload(
            id=uuid.uuid4(),
            data_source_id=source.id,
            filename="orders.xlsx",
            content_sha256=hashlib.sha256(content_bytes).hexdigest(),
            size_bytes=len(content_bytes),
            row_count=3,
            content_bytes=content_bytes,
            is_active=True,
            storage_path=f"postgres://source_csv_uploads/{source.id}",
        )
        db_session.add(upload)
        db_session.commit()
        return upload

    def test_extract_excel_chunks_reads_active_xlsx_upload(self, db_session: Any) -> None:
        from app.engine.connectors import extract_excel_chunks

        source = self._make_excel_source(db_session, {"sheet_name": "Orders", "header_row": 1})
        self._make_active_upload(db_session, source, _single_sheet_xlsx())

        chunks = list(extract_excel_chunks(db_session, source, chunksize=50))
        assert len(chunks) == 1
        assert chunks[0].index.name == "row_number"
        assert list(chunks[0].index) == [1, 2, 3]

    def test_extract_source_chunks_dispatches_for_excel(self, db_session: Any) -> None:
        from app.engine.connectors import extract_source_chunks

        source = self._make_excel_source(db_session, {"sheet_name": "Orders", "header_row": 1})
        self._make_active_upload(db_session, source, _single_sheet_xlsx())

        chunks = list(extract_source_chunks(db_session, source, chunksize=50))
        assert len(chunks) == 1
        assert list(chunks[0].index) == [1, 2, 3]


# Modelo ORM & Migracao Alembic 0006
class TestOrmAndAlembic:
    def test_source_csv_upload_has_file_format_column(self, db_session: Any) -> None:
        from app.db.models import DataSource, SourceCsvUpload

        insp = sa.inspect(db_session.get_bind())
        columns = {col["name"] for col in insp.get_columns("source_csv_uploads")}
        assert "file_format" in columns, f"file_format ausente em source_csv_uploads: {columns}"
        # Default csv e aceita xlsx
        source = DataSource(
            id=uuid.uuid4(),
            slug="excel-source-fk",
            name="Excel Source FK",
            source_type="excel",
            config_json={},
            is_demo_seed=False,
            is_active=True,
        )
        db_session.add(source)
        db_session.flush()
        upload = SourceCsvUpload(
            data_source_id=source.id,
            filename="a.csv",
            content_sha256="0" * 64,
            size_bytes=1,
            content_bytes=b"a",
            is_active=True,
        )
        db_session.add(upload)
        db_session.flush()
        assert upload.file_format == "csv"
        upload.file_format = "xlsx"
        assert upload.file_format == "xlsx"

    def test_alembic_revision_0006_exists_with_correct_links(self) -> None:
        migration_path = REPO_ROOT / "backend" / "alembic" / "versions" / "0006_slice6_excel_connector.py"
        assert migration_path.exists(), f"Migracao nao encontrada: {migration_path}"
        text = migration_path.read_text(encoding="utf-8")
        assert re.search(r'revision(?:\s*:\s*[^=]+)?\s*=\s*"0006_slice6_excel_connector"', text)
        assert re.search(r'down_revision(?:\s*:\s*[^=]+)?\s*=\s*"0005_slice5_ai_audit_logs"', text)
        assert "def upgrade() -> None:" in text
        assert "def downgrade() -> None:" in text
        assert "file_format" in text
        assert "source_csv_uploads" in text
