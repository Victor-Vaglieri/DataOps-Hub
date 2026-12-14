"""Secure Excel (.xlsx OOXML) validation, inspection, and chunked extraction."""

from __future__ import annotations

import io
import zipfile
import zlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import openpyxl
import pandas as pd

MAX_EXCEL_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_EXCEL_UNCOMPRESSED_BYTES = 15 * 1024 * 1024
MAX_EXCEL_COMPRESSION_RATIO = 50.0
MAX_EXCEL_ZIP_ENTRIES = 200
MAX_EXCEL_ROWS = 50_000
MAX_EXCEL_COLS = 200

_ZIP_READ_CHUNK_BYTES = 64 * 1024
_XML_SCAN_OVERLAP_BYTES = 16


class ExcelValidationError(ValueError):
    """Raised when an Excel .xlsx payload fails security, structure, or size validation."""


@dataclass(frozen=True, slots=True)
class ExcelInspectionResult:
    """Metadata and lightweight preview extracted from a validated .xlsx workbook."""

    sheet_names: list[str]
    active_sheet: str
    columns: list[str]
    dtypes: dict[str, str]
    total_rows: int
    sample_row_count: int


def _is_empty_cell(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _is_empty_row(row: Sequence[Any]) -> bool:
    return all(_is_empty_cell(v) for v in row)


def _validate_header_row_arg(header_row: int) -> None:
    if isinstance(header_row, bool) or not isinstance(header_row, int) or header_row < 1:
        raise ExcelValidationError("header_row deve ser um inteiro maior ou igual a 1.")


def _normalize_header(raw_header: Sequence[Any]) -> list[str]:
    end = len(raw_header)
    while end > 0 and _is_empty_cell(raw_header[end - 1]):
        end -= 1
    trimmed = raw_header[:end]

    if not trimmed or all(_is_empty_cell(v) for v in trimmed):
        raise ExcelValidationError("Linha de cabeçalho vazia ou sem colunas válidas.")

    if len(trimmed) > MAX_EXCEL_COLS:
        raise ExcelValidationError(
            f"Planilha excede o limite máximo de {MAX_EXCEL_COLS} colunas ({len(trimmed)})."
        )

    columns: list[str] = []
    used: set[str] = set()
    for idx, cell in enumerate(trimmed):
        base_name = str(cell).strip() if not _is_empty_cell(cell) else f"unnamed_{idx + 1}"
        candidate = base_name
        suffix = 2
        while candidate in used:
            candidate = f"{base_name}_{suffix}"
            suffix += 1
        used.add(candidate)
        columns.append(candidate)
    return columns


def _align_row(row: Sequence[Any], col_count: int) -> list[Any]:
    if len(row) < col_count:
        return [*row, *([None] * (col_count - len(row)))]
    return list(row[:col_count])


def _open_and_select_sheet(
    raw_bytes: bytes,
    sheet_name: str | None,
) -> tuple[Any, list[str], str, Any]:
    try:
        workbook = openpyxl.load_workbook(
            io.BytesIO(raw_bytes),
            read_only=True,
            data_only=True,
        )
    except Exception as exc:
        raise ExcelValidationError("Arquivo Excel .xlsx inválido ou ilegível.") from exc

    try:
        sheet_names = [str(name) for name in workbook.sheetnames]
        if not sheet_names:
            raise ExcelValidationError("Planilha Excel não possui nenhuma aba.")

        if sheet_name is not None:
            if sheet_name not in sheet_names:
                available = ", ".join(sheet_names)
                raise ExcelValidationError(
                    f"Aba '{sheet_name}' não encontrada na planilha (abas disponíveis: {available})."
                )
            active_sheet = sheet_name
        else:
            active_sheet = sheet_names[0]

        worksheet = workbook[active_sheet]
        return workbook, sheet_names, active_sheet, worksheet
    except Exception:
        workbook.close()
        raise


def _iter_aligned_rows(
    worksheet: Any,
    *,
    header_row: int,
) -> tuple[list[str], Iterator[list[Any]]]:
    row_iter = worksheet.iter_rows(min_row=header_row, values_only=True)
    raw_header = next(row_iter, None)
    if raw_header is None:
        raise ExcelValidationError(f"Aba selecionada não possui linha de cabeçalho na posição {header_row}.")
    columns = _normalize_header(raw_header)
    col_count = len(columns)

    def _rows() -> Iterator[list[Any]]:
        total_rows = 0
        for raw_row in row_iter:
            if _is_empty_row(raw_row):
                continue
            if len(raw_row) > MAX_EXCEL_COLS and any(
                not _is_empty_cell(cell) for cell in raw_row[MAX_EXCEL_COLS:]
            ):
                raise ExcelValidationError(
                    f"Linha de dados excede o limite máximo de {MAX_EXCEL_COLS} colunas."
                )
            total_rows += 1
            if total_rows > MAX_EXCEL_ROWS:
                raise ExcelValidationError(
                    f"Planilha excede o limite máximo de {MAX_EXCEL_ROWS} linhas de dados."
                )
            yield _align_row(raw_row, col_count)

    return columns, _rows()


def validate_excel_bytes(raw_bytes: bytes) -> None:
    """Validate OOXML ZIP structure against empty payloads, spoofing, path traversal, zip bombs, and XXE."""
    if not raw_bytes:
        raise ExcelValidationError("Arquivo Excel está vazio.")
    if len(raw_bytes) > MAX_EXCEL_UPLOAD_BYTES:
        raise ExcelValidationError(f"Arquivo Excel excede o limite máximo de {MAX_EXCEL_UPLOAD_BYTES} bytes.")
    if len(raw_bytes) < 4 or raw_bytes[:4] != b"PK\x03\x04":
        raise ExcelValidationError("Arquivo inválido: assinatura ZIP/OOXML (.xlsx) ausente.")

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise ExcelValidationError("Arquivo .xlsx corrompido ou não é um ZIP válido.") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_EXCEL_ZIP_ENTRIES:
            raise ExcelValidationError(
                f"Arquivo .xlsx excede o limite máximo de {MAX_EXCEL_ZIP_ENTRIES} entradas ZIP."
            )

        entry_names: set[str] = set()
        for info in infos:
            if info.flag_bits & 0x1:
                raise ExcelValidationError("Entradas criptografadas não são permitidas no arquivo .xlsx.")
            name = info.filename
            if name.startswith(("/", "\\")) or ":" in name or ".." in name:
                raise ExcelValidationError("Caminho ZIP inseguro detectado no arquivo .xlsx.")
            entry_names.add(name)

        if "[Content_Types].xml" not in entry_names or "xl/workbook.xml" not in entry_names:
            raise ExcelValidationError(
                "Arquivo ZIP não possui estrutura OOXML válida ([Content_Types].xml e xl/workbook.xml)."
            )

        total_uncompressed = 0
        total_compressed_members = 0
        raw_len = len(raw_bytes)
        for info in infos:
            is_xml_or_rels = info.filename.lower().endswith((".xml", ".rels"))
            is_stored = info.compress_type == zipfile.ZIP_STORED
            member_uncompressed = 0
            member_compressed = 0 if is_stored else min(info.compress_size, raw_len)
            tail = b""
            try:
                with zf.open(info, "r") as member:
                    while True:
                        chunk = member.read(_ZIP_READ_CHUNK_BYTES)
                        if not chunk:
                            break
                        chunk_len = len(chunk)
                        member_uncompressed += chunk_len
                        total_uncompressed += chunk_len
                        if total_uncompressed > MAX_EXCEL_UNCOMPRESSED_BYTES:
                            raise ExcelValidationError(
                                "Conteúdo descomprimido do arquivo .xlsx excede o limite de segurança."
                            )
                        if (
                            not is_stored
                            and member_uncompressed > 0
                            and (
                                member_compressed <= 0
                                or (member_uncompressed / member_compressed) > MAX_EXCEL_COMPRESSION_RATIO
                            )
                        ):
                            raise ExcelValidationError(
                                "Taxa de compressão de entrada do arquivo .xlsx "
                                "excede o limite anti-zip-bomb."
                            )
                        if is_xml_or_rels:
                            window = (tail + chunk).lower()
                            if b"<!doctype" in window or b"<!entity" in window:
                                raise ExcelValidationError(
                                    "Declaração XML DTD/ENTITY (risco XXE) bloqueada no arquivo .xlsx."
                                )
                            tail = chunk[-_XML_SCAN_OVERLAP_BYTES:]
            except ExcelValidationError:
                raise
            except (zipfile.BadZipFile, RuntimeError, zlib.error, EOFError, NotImplementedError) as exc:
                raise ExcelValidationError("Falha ao descomprimir entrada do arquivo .xlsx.") from exc

            if is_stored:
                member_compressed = member_uncompressed
            total_compressed_members += member_compressed
            if total_uncompressed > 0 and (
                total_compressed_members <= 0
                or (total_uncompressed / total_compressed_members) > MAX_EXCEL_COMPRESSION_RATIO
            ):
                raise ExcelValidationError(
                    "Taxa de compressão do arquivo .xlsx excede o limite anti-zip-bomb."
                )


def inspect_excel_bytes(
    raw_bytes: bytes,
    *,
    sheet_name: str | None = None,
    header_row: int = 1,
    preview_rows: int = 50,
) -> ExcelInspectionResult:
    """Validate and inspect sheet names, header columns, inferred dtypes, and row count of an .xlsx file."""
    _validate_header_row_arg(header_row)
    validate_excel_bytes(raw_bytes)

    workbook, sheet_names, active_sheet, worksheet = _open_and_select_sheet(raw_bytes, sheet_name)
    try:
        columns, rows = _iter_aligned_rows(worksheet, header_row=header_row)
        total_rows = 0
        preview_limit = max(preview_rows, 0)
        preview_data: list[list[Any]] = []
        for aligned_row in rows:
            total_rows += 1
            if len(preview_data) < preview_limit:
                preview_data.append(aligned_row)

        preview_df = pd.DataFrame(preview_data, columns=columns)
        dtypes = {str(col): str(dtype) for col, dtype in preview_df.dtypes.items()}
        return ExcelInspectionResult(
            sheet_names=sheet_names,
            active_sheet=active_sheet,
            columns=columns,
            dtypes=dtypes,
            total_rows=total_rows,
            sample_row_count=int(len(preview_df)),
        )
    except ExcelValidationError:
        raise
    except Exception as exc:
        raise ExcelValidationError("Falha ao inspecionar arquivo Excel.") from exc
    finally:
        workbook.close()


def iter_excel_bytes_chunks(
    raw_bytes: bytes,
    *,
    sheet_name: str | None = None,
    header_row: int = 1,
    chunksize: int = 500,
) -> Iterator[pd.DataFrame]:
    """Stream validated .xlsx rows as DataFrame chunks with continuous 1-based row_number index."""
    if chunksize < 1:
        raise ValueError("chunksize must be >= 1.")
    _validate_header_row_arg(header_row)
    validate_excel_bytes(raw_bytes)

    def _iter_chunks() -> Iterator[pd.DataFrame]:
        workbook, _sheet_names, _active_sheet, worksheet = _open_and_select_sheet(raw_bytes, sheet_name)
        try:
            columns, rows = _iter_aligned_rows(worksheet, header_row=header_row)
            batch: list[list[Any]] = []
            row_offset = 1
            for aligned_row in rows:
                batch.append(aligned_row)
                if len(batch) >= chunksize:
                    chunk = pd.DataFrame(batch, columns=columns)
                    chunk.index = pd.RangeIndex(
                        start=row_offset,
                        stop=row_offset + len(chunk),
                        name="row_number",
                    )
                    row_offset += len(chunk)
                    batch = []
                    yield chunk

            if batch:
                chunk = pd.DataFrame(batch, columns=columns)
                chunk.index = pd.RangeIndex(
                    start=row_offset,
                    stop=row_offset + len(chunk),
                    name="row_number",
                )
                yield chunk
        except ExcelValidationError:
            raise
        except Exception as exc:
            raise ExcelValidationError("Falha ao ler arquivo Excel em chunks.") from exc
        finally:
            workbook.close()

    return _iter_chunks()
