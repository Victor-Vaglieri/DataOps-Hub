"""Unit tests for Slice 3 Pandas + Pandera engine (connectors, transformer, JSONB serialization, loader).

Approved Slice 3 Engine Contract:
- ``app.engine.connectors``:
  - ``extract_csv_chunks(session, source, *, chunksize=500) -> Iterator[pd.DataFrame]``
  - ``extract_rest_chunks(source, *, chunksize=500) -> Iterator[pd.DataFrame]``
  - ``extract_source_chunks(session, source, *, chunksize=500) -> Iterator[pd.DataFrame]``
  Every yielded chunk is a ``pandas.DataFrame`` whose ``index`` preserves original 1-based
  ``row_number`` values across chunks (``chunk.index.name == "row_number"``).
- ``app.engine.transformer``:
  - ``transform_dataframe(df, *, transform_rules=None, expected_schema=None) -> pd.DataFrame``
  - ``compute_record_key(payload, *, key_fields=None, row_number=None) -> str``
  - ``serialize_jsonb_payload(record) -> dict[str, Any]``
  - ``dataframe_to_jsonb_records(df) -> list[dict[str, Any]]``
- ``app.engine.loader``:
  - ``clear_run_records(session, pipeline_run_id) -> None``
  - ``load_run_records(session, pipeline_run_id, *, raw_records, processed_records,
    batch_size=200, clear_existing=True) -> dict[str, int]``
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import sys
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd
import pytest
import sqlalchemy as sa

from app.core.encryption import encrypt_credentials
from app.core.ssrf import SafeRestResponse, SSRFBlockedError
from app.db.models import (
    DatasetProcessedRecord,
    DatasetRawRecord,
    DataSource,
    Pipeline,
    PipelineRun,
    SourceCsvUpload,
)
from tests.conftest import _clear_settings_cache

TEST_ENCRYPTION_KEY = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")
SENTINEL_API_KEY = "sk-slice3-rest-secret-do-not-leak-774411"
SENTINEL_BEARER = "tok-slice3-bearer-secret-998822"


@pytest.fixture(autouse=True)
def _configure_encryption_env(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Ensure a valid 32-byte base64 AES-256-GCM key is active for connector tests."""
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)
    monkeypatch.setenv("CREDENTIALS_KEY_VERSION", "1")
    _clear_settings_cache()
    yield
    _clear_settings_cache()


@contextmanager
def _capture_structured_logs() -> Generator[list[str], None, None]:
    """Capture formatted JSON log lines emitted during connector execution."""
    from app.core.logging import JsonFormatter

    captured: list[str] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(self.format(record))

    handler = _ListHandler()
    handler.setFormatter(JsonFormatter())
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)
    try:
        yield captured
    finally:
        root_logger.removeHandler(handler)


def _create_csv_source_with_uploads(
    db_session: Any,
    *,
    active_csv: bytes,
    inactive_csv: bytes | None = None,
    delimiter: str = ",",
) -> DataSource:
    """Persist a CSV DataSource with an active (and optional older inactive) SourceCsvUpload."""
    source = DataSource(
        id=uuid.uuid4(),
        slug=f"csv-src-{uuid.uuid4().hex[:8]}",
        name="Test CSV Source",
        source_type="csv",
        description="Unit test CSV source",
        config_json={"delimiter": delimiter, "encoding": "utf-8"},
        is_demo_seed=False,
        is_active=True,
    )
    db_session.add(source)
    db_session.flush()

    if inactive_csv is not None:
        db_session.add(
            SourceCsvUpload(
                data_source_id=source.id,
                filename="older.csv",
                content_sha256=hashlib.sha256(inactive_csv).hexdigest(),
                size_bytes=len(inactive_csv),
                row_count=max(len(inactive_csv.decode("utf-8").splitlines()) - 1, 0),
                content_bytes=inactive_csv,
                is_active=False,
            )
        )

    db_session.add(
        SourceCsvUpload(
            data_source_id=source.id,
            filename="active.csv",
            content_sha256=hashlib.sha256(active_csv).hexdigest(),
            size_bytes=len(active_csv),
            row_count=max(len(active_csv.decode("utf-8").splitlines()) - 1, 0),
            content_bytes=active_csv,
            is_active=True,
        )
    )
    db_session.commit()
    return source


def _create_run_for_loader(db_session: Any, *, slug_suffix: str | None = None) -> PipelineRun:
    """Create minimal DataSource -> Pipeline -> PipelineRun rows for loader tests."""
    suffix = slug_suffix or uuid.uuid4().hex[:8]
    source = DataSource(
        id=uuid.uuid4(),
        slug=f"loader-src-{suffix}",
        name=f"Loader Source {suffix}",
        source_type="csv",
        config_json={"delimiter": ","},
        is_demo_seed=False,
        is_active=True,
    )
    db_session.add(source)
    db_session.flush()

    pipeline = Pipeline(
        id=uuid.uuid4(),
        slug=f"loader-pipe-{suffix}",
        name=f"Loader Pipeline {suffix}",
        data_source_id=source.id,
        is_active=True,
    )
    db_session.add(pipeline)
    db_session.flush()

    run = PipelineRun(
        id=uuid.uuid4(),
        pipeline_id=pipeline.id,
        status="RUNNING",
        trigger_type="manual",
    )
    db_session.add(run)
    db_session.commit()
    return run


class TestCsvConnectorChunking:
    """Verify CSV extraction from source_csv_uploads with chunksize and 1-based row_number."""

    def test_extract_csv_chunks_reads_active_upload_in_chunks_preserving_row_numbers(
        self, db_session: Any
    ) -> None:
        from app.engine.connectors import extract_csv_chunks

        old_csv = b"order_id,amount\nOLD-1,999.00\n"
        active_csv = (
            b"order_id,amount,status\n"
            b"ORD-1,10.50,paid\n"
            b"ORD-2,20.00,paid\n"
            b"ORD-3,30.25,shipped\n"
            b"ORD-4,40.00,delivered\n"
            b"ORD-5,50.75,paid\n"
        )
        source = _create_csv_source_with_uploads(
            db_session,
            active_csv=active_csv,
            inactive_csv=old_csv,
        )

        chunks = list(extract_csv_chunks(db_session, source, chunksize=2))

        assert [len(chunk) for chunk in chunks] == [2, 2, 1]
        assert all(isinstance(chunk, pd.DataFrame) for chunk in chunks)
        assert [list(chunk.index) for chunk in chunks] == [[1, 2], [3, 4], [5]]
        assert all(chunk.index.name == "row_number" for chunk in chunks)

        combined = pd.concat(chunks)
        assert list(combined["order_id"]) == ["ORD-1", "ORD-2", "ORD-3", "ORD-4", "ORD-5"]
        assert "OLD-1" not in set(combined["order_id"])

    def test_extract_csv_chunks_respects_custom_delimiter_config(self, db_session: Any) -> None:
        from app.engine.connectors import extract_csv_chunks

        semicolon_csv = b"id;name;score\n1;Ana;98.5\n2;Bruno;87.0\n"
        source = _create_csv_source_with_uploads(
            db_session,
            active_csv=semicolon_csv,
            delimiter=";",
        )

        chunks = list(extract_csv_chunks(db_session, source, chunksize=10))
        assert len(chunks) == 1
        df = chunks[0]
        assert list(df.columns) == ["id", "name", "score"]
        assert list(df.index) == [1, 2]
        assert list(df["name"]) == ["Ana", "Bruno"]

    def test_extract_csv_chunks_raises_when_no_active_upload_exists(self, db_session: Any) -> None:
        from app.engine.connectors import extract_csv_chunks

        source = DataSource(
            id=uuid.uuid4(),
            slug=f"empty-csv-{uuid.uuid4().hex[:8]}",
            name="Empty CSV Source",
            source_type="csv",
            config_json={},
            is_demo_seed=False,
            is_active=True,
        )
        db_session.add(source)
        db_session.commit()

        with pytest.raises(ValueError, match="(?i)(csv|upload|ativo|active)"):
            list(extract_csv_chunks(db_session, source, chunksize=50))


class TestRestConnectorAndSecurity:
    """Verify REST extraction decrypts credentials in memory, calls safe_fetch_rest, and chunks data."""

    def test_extract_rest_chunks_decrypts_credentials_and_parses_json_array(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.engine import connectors

        source_id = uuid.uuid4()
        encrypted_blob, key_version = encrypt_credentials(
            {"api_key": SENTINEL_API_KEY, "bearer_token": SENTINEL_BEARER},
            source_id,
        )
        source = DataSource(
            id=source_id,
            slug="rest-orders-api",
            name="REST Orders API",
            source_type="rest",
            config_json={"url": "https://api.example.com/v1/orders", "method": "GET"},
            credentials_encrypted=encrypted_blob,
            credentials_key_version=key_version,
            credential_keys_json=["api_key", "bearer_token"],
            is_demo_seed=False,
            is_active=True,
        )

        captured_call: dict[str, Any] = {}
        json_rows = [
            {"order_id": "R-1", "amount": 100.0},
            {"order_id": "R-2", "amount": 200.0},
            {"order_id": "R-3", "amount": 300.0},
        ]

        def _fake_safe_fetch_rest(url: str, **kwargs: Any) -> SafeRestResponse:
            captured_call["url"] = url
            captured_call["kwargs"] = kwargs
            return SafeRestResponse(
                url=url,
                final_url=url,
                status_code=200,
                content_type="application/json",
                headers={"content-type": "application/json"},
                content=json.dumps(json_rows).encode("utf-8"),
                size_bytes=len(json.dumps(json_rows)),
                redirect_hops=0,
                resolved_ip="93.184.216.34",
            )

        monkeypatch.setattr(connectors, "safe_fetch_rest", _fake_safe_fetch_rest)

        with _capture_structured_logs() as log_lines:
            chunks = list(connectors.extract_rest_chunks(source, chunksize=2))

        assert captured_call["url"] == "https://api.example.com/v1/orders"
        sent_headers = {k.lower(): v for k, v in (captured_call["kwargs"].get("headers") or {}).items()}
        assert sent_headers.get("x-api-key") == SENTINEL_API_KEY
        assert sent_headers.get("authorization") == f"Bearer {SENTINEL_BEARER}"

        # Credentials must never leak into logs or mutate source.config_json
        joined_logs = "\n".join(log_lines)
        assert SENTINEL_API_KEY not in joined_logs
        assert SENTINEL_BEARER not in joined_logs
        assert SENTINEL_API_KEY not in json.dumps(source.config_json)

        assert [len(c) for c in chunks] == [2, 1]
        assert [list(c.index) for c in chunks] == [[1, 2], [3]]
        assert all(c.index.name == "row_number" for c in chunks)
        combined = pd.concat(chunks)
        assert list(combined["order_id"]) == ["R-1", "R-2", "R-3"]

    def test_extract_rest_chunks_supports_enveloped_json_and_csv_responses(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.engine import connectors

        source = DataSource(
            id=uuid.uuid4(),
            slug="rest-generic-api",
            name="REST Generic API",
            source_type="rest",
            config_json={"url": "https://api.example.com/v1/items"},
            is_demo_seed=False,
            is_active=True,
        )

        enveloped_body = json.dumps({"items": [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}]}).encode("utf-8")
        monkeypatch.setattr(
            connectors,
            "safe_fetch_rest",
            lambda url, **kwargs: SafeRestResponse(
                url=url,
                final_url=url,
                status_code=200,
                content_type="application/json",
                headers={"content-type": "application/json"},
                content=enveloped_body,
                size_bytes=len(enveloped_body),
                redirect_hops=0,
                resolved_ip="93.184.216.34",
            ),
        )
        json_chunks = list(connectors.extract_rest_chunks(source, chunksize=10))
        assert len(json_chunks) == 1
        assert list(json_chunks[0]["id"]) == [1, 2]
        assert list(json_chunks[0].index) == [1, 2]

        csv_body = b"id,v\n10,x\n20,y\n30,z\n"
        monkeypatch.setattr(
            connectors,
            "safe_fetch_rest",
            lambda url, **kwargs: SafeRestResponse(
                url=url,
                final_url=url,
                status_code=200,
                content_type="text/csv",
                headers={"content-type": "text/csv; charset=utf-8"},
                content=csv_body,
                size_bytes=len(csv_body),
                redirect_hops=0,
                resolved_ip="93.184.216.34",
            ),
        )
        csv_chunks = list(connectors.extract_rest_chunks(source, chunksize=2))
        assert [len(c) for c in csv_chunks] == [2, 1]
        assert [list(c.index) for c in csv_chunks] == [[1, 2], [3]]

    def test_extract_rest_chunks_propagates_ssrf_blocked_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.engine import connectors

        source = DataSource(
            id=uuid.uuid4(),
            slug="rest-ssrf-target",
            name="Blocked REST Source",
            source_type="rest",
            config_json={"url": "https://metadata.evil.example/latest"},
            is_demo_seed=False,
            is_active=True,
        )

        def _raise_ssrf(url: str, **kwargs: Any) -> SafeRestResponse:
            raise SSRFBlockedError("Blocked non-global target IP '169.254.169.254'.")

        monkeypatch.setattr(connectors, "safe_fetch_rest", _raise_ssrf)

        with pytest.raises(SSRFBlockedError):
            list(connectors.extract_rest_chunks(source))

    def test_extract_source_chunks_dispatches_csv_and_does_not_use_polars(self, db_session: Any) -> None:
        from app.engine.connectors import extract_source_chunks

        csv_bytes = b"k,v\na,1\nb,2\n"
        source = _create_csv_source_with_uploads(db_session, active_csv=csv_bytes)

        chunks = list(extract_source_chunks(db_session, source, chunksize=1))
        assert len(chunks) == 2
        assert [list(c.index) for c in chunks] == [[1], [2]]
        assert "polars" not in sys.modules


class TestPandasPanderaTransformer:
    """Verify deterministic Pandas transformations, Pandera validation, record_key, and JSONB safety."""

    def test_transform_dataframe_rename_trim_all_casts_and_filters_preserving_row_numbers(self) -> None:
        from app.engine.transformer import transform_dataframe

        raw_df = pd.DataFrame(
            {
                "OrderID": ["  ORD-01  ", "  ORD-02  ", "  ORD-03  "],
                "Qty": ["5", "2", "10"],
                "Price": ["19.90", "5.00", "99.50"],
                "IsVip": ["true", "false", "1"],
                "ShipDate": ["2026-11-01", "2026-11-02", "2026-11-03"],
                "CreatedAt": [
                    "2026-11-01T10:15:00Z",
                    "2026-11-02T14:22:00Z",
                    "2026-11-03T08:00:00Z",
                ],
                "Status": [" paid ", " cancelled ", " paid "],
            },
            index=pd.Index([1, 2, 3], name="row_number"),
        )

        transform_rules = {
            "rename": {
                "OrderID": "order_id",
                "Qty": "qty",
                "Price": "price",
                "IsVip": "is_vip",
                "ShipDate": "ship_date",
                "CreatedAt": "created_at",
                "Status": "status",
            },
            "trim": ["order_id", "status"],
            "cast": {
                "order_id": "str",
                "qty": "int",
                "price": "float",
                "is_vip": "bool",
                "ship_date": "date",
                "created_at": "datetime",
                "status": "str",
            },
            "filters": [
                {"column": "status", "op": "eq", "value": "paid"},
                {"column": "qty", "op": "gte", "value": 5},
            ],
        }
        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "nullable": False},
                "qty": {"type": "int", "nullable": False},
                "price": {"type": "float", "nullable": False},
                "is_vip": {"type": "bool", "nullable": False},
                "ship_date": {"type": "date", "nullable": False},
                "created_at": {"type": "datetime", "nullable": False},
            }
        }

        result = transform_dataframe(
            raw_df,
            transform_rules=transform_rules,
            expected_schema=expected_schema,
        )

        # Row 2 was filtered out; original 1-based row numbers 1 and 3 must be preserved
        assert list(result.index) == [1, 3]
        assert result.index.name == "row_number"
        assert list(result["order_id"]) == ["ORD-01", "ORD-03"]
        assert list(result["status"]) == ["paid", "paid"]
        assert [int(v) for v in result["qty"]] == [5, 10]
        assert [float(v) for v in result["price"]] == pytest.approx([19.90, 99.50])
        assert [bool(v) for v in result["is_vip"]] == [True, True]
        assert result.loc[1, "ship_date"] == date(2026, 11, 1)
        assert isinstance(result.loc[1, "created_at"], (datetime, pd.Timestamp))

    def test_transform_dataframe_raises_pandera_schema_error_on_contract_violation(self) -> None:
        from pandera.errors import SchemaError, SchemaErrors

        from app.engine.transformer import transform_dataframe

        df_missing_col = pd.DataFrame(
            {"order_id": ["ORD-1"]},
            index=pd.Index([1], name="row_number"),
        )
        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "nullable": False},
                "amount": {"type": "float", "nullable": False},
            }
        }

        with pytest.raises((SchemaError, SchemaErrors)):
            transform_dataframe(df_missing_col, expected_schema=expected_schema)

        df_with_null = pd.DataFrame(
            {"order_id": ["ORD-1", None], "amount": [10.0, 20.0]},
            index=pd.Index([1, 2], name="row_number"),
        )
        with pytest.raises((SchemaError, SchemaErrors)):
            transform_dataframe(df_with_null, expected_schema=expected_schema)

    def test_compute_record_key_is_deterministic_with_and_without_key_fields(self) -> None:
        from app.engine.transformer import compute_record_key

        row_a = {"order_id": "ORD-100", "tenant": "br", "amount": 50.0}
        row_b = {"amount": 50.0, "tenant": "br", "order_id": "ORD-100"}
        row_c = {"order_id": "ORD-101", "tenant": "br", "amount": 50.0}

        key_a = compute_record_key(row_a, key_fields=["tenant", "order_id"])
        key_b = compute_record_key(row_b, key_fields=["tenant", "order_id"])
        key_c = compute_record_key(row_c, key_fields=["tenant", "order_id"])

        assert isinstance(key_a, str) and len(key_a) > 0
        assert key_a == key_b
        assert key_a != key_c

        # Without explicit key_fields, canonical hash is still deterministic regardless of dict key order
        fallback_a = compute_record_key(row_a)
        fallback_b = compute_record_key(row_b)
        assert isinstance(fallback_a, str) and len(fallback_a) > 0
        assert fallback_a == fallback_b

    def test_jsonb_serialization_replaces_nan_nat_with_none_and_formats_dates_iso8601(self) -> None:
        from app.engine.transformer import dataframe_to_jsonb_records, serialize_jsonb_payload

        sample = {
            "id": np.int64(42),
            "price": np.float64(19.95),
            "missing_float": float("nan"),
            "missing_np": np.nan,
            "missing_pd": pd.NA,
            "missing_ts": pd.NaT,
            "active": np.bool_(True),
            "ship_date": date(2026, 11, 15),
            "created_at": pd.Timestamp("2026-11-15T12:30:45Z"),
        }

        cleaned = serialize_jsonb_payload(sample)
        assert cleaned["id"] == 42 and type(cleaned["id"]) is int
        assert cleaned["price"] == pytest.approx(19.95) and type(cleaned["price"]) is float
        assert cleaned["active"] is True and type(cleaned["active"]) is bool
        assert cleaned["missing_float"] is None
        assert cleaned["missing_np"] is None
        assert cleaned["missing_pd"] is None
        assert cleaned["missing_ts"] is None
        assert cleaned["ship_date"] == "2026-11-15"
        assert cleaned["created_at"].startswith("2026-11-15T12:30:45")

        # Must be strictly valid JSON without NaN/Infinity tokens
        encoded = json.dumps(cleaned, allow_nan=False)
        assert "NaN" not in encoded

        df = pd.DataFrame(
            {
                "amount": [10.5, np.nan],
                "ts": [pd.Timestamp("2026-11-01T00:00:00Z"), pd.NaT],
            },
            index=pd.Index([1, 2], name="row_number"),
        )
        records = dataframe_to_jsonb_records(df)
        assert len(records) == 2
        assert records[0]["amount"] == pytest.approx(10.5)
        assert records[0]["ts"].startswith("2026-11-01T00:00:00")
        assert records[1]["amount"] is None
        assert records[1]["ts"] is None
        json.dumps(records, allow_nan=False)


class TestIdempotentJsonbLoader:
    """Verify transactional batch loading and retry idempotency in dataset_*_records."""

    def test_load_run_records_persists_raw_and_processed_in_batches_same_transaction(
        self, db_session: Any
    ) -> None:
        from app.engine.loader import load_run_records

        run = _create_run_for_loader(db_session)
        raw_records = [(idx, {"order_id": f"ORD-{idx}", "amount": str(idx * 10)}) for idx in range(1, 6)]
        processed_records = [
            (idx, f"key-{idx}", {"order_id": f"ORD-{idx}", "amount": float(idx * 10)}) for idx in range(1, 6)
        ]

        summary = load_run_records(
            db_session,
            run.id,
            raw_records=raw_records,
            processed_records=processed_records,
            batch_size=2,
            clear_existing=True,
        )
        db_session.commit()

        assert summary["raw_inserted"] == 5
        assert summary["processed_inserted"] == 5

        raw_rows = list(
            db_session.scalars(
                sa.select(DatasetRawRecord)
                .where(DatasetRawRecord.pipeline_run_id == run.id)
                .order_by(DatasetRawRecord.row_number.asc())
            ).all()
        )
        proc_rows = list(
            db_session.scalars(
                sa.select(DatasetProcessedRecord)
                .where(DatasetProcessedRecord.pipeline_run_id == run.id)
                .order_by(DatasetProcessedRecord.row_number.asc())
            ).all()
        )

        assert [r.row_number for r in raw_rows] == [1, 2, 3, 4, 5]
        assert [p.row_number for p in proc_rows] == [1, 2, 3, 4, 5]
        assert [p.record_key for p in proc_rows] == [f"key-{i}" for i in range(1, 6)]
        assert proc_rows[0].payload_json == {"order_id": "ORD-1", "amount": 10.0}

    def test_load_run_records_is_idempotent_on_retry_and_preserves_other_runs(self, db_session: Any) -> None:
        from app.engine.loader import load_run_records

        other_run = _create_run_for_loader(db_session, slug_suffix="other")
        target_run = _create_run_for_loader(db_session, slug_suffix="target")

        # Existing records for another run must never be deleted
        load_run_records(
            db_session,
            other_run.id,
            raw_records=[(1, {"order_id": "OTHER-1"})],
            processed_records=[(1, "other-key-1", {"order_id": "OTHER-1"})],
            clear_existing=True,
        )

        # Simulate a partial/stale write left from a crashed attempt 1 of target_run
        load_run_records(
            db_session,
            target_run.id,
            raw_records=[(1, {"order_id": "STALE-1"}), (2, {"order_id": "STALE-2"})],
            processed_records=[(1, "stale-1", {"order_id": "STALE-1"})],
            clear_existing=True,
        )
        db_session.commit()

        # Retry attempt 2 reloads cleanly for target_run
        final_raw = [(1, {"order_id": "CLEAN-1"}), (2, {"order_id": "CLEAN-2"}), (3, {"order_id": "CLEAN-3"})]
        final_proc = [
            (1, "clean-1", {"order_id": "CLEAN-1"}),
            (2, "clean-2", {"order_id": "CLEAN-2"}),
            (3, "clean-3", {"order_id": "CLEAN-3"}),
        ]
        load_run_records(
            db_session,
            target_run.id,
            raw_records=final_raw,
            processed_records=final_proc,
            batch_size=2,
            clear_existing=True,
        )
        db_session.commit()

        target_raw = list(
            db_session.scalars(
                sa.select(DatasetRawRecord)
                .where(DatasetRawRecord.pipeline_run_id == target_run.id)
                .order_by(DatasetRawRecord.row_number.asc())
            ).all()
        )
        target_proc = list(
            db_session.scalars(
                sa.select(DatasetProcessedRecord)
                .where(DatasetProcessedRecord.pipeline_run_id == target_run.id)
                .order_by(DatasetProcessedRecord.row_number.asc())
            ).all()
        )
        other_proc_count = db_session.scalar(
            sa.select(sa.func.count(DatasetProcessedRecord.id)).where(
                DatasetProcessedRecord.pipeline_run_id == other_run.id
            )
        )

        assert [r.payload_json["order_id"] for r in target_raw] == ["CLEAN-1", "CLEAN-2", "CLEAN-3"]
        assert [p.record_key for p in target_proc] == ["clean-1", "clean-2", "clean-3"]
        assert other_proc_count == 1

    def test_load_run_records_rolls_back_atomically_if_transaction_aborts(self, db_session: Any) -> None:
        from app.engine.loader import load_run_records

        run = _create_run_for_loader(db_session, slug_suffix="rollback")

        load_run_records(
            db_session,
            run.id,
            raw_records=[(1, {"order_id": "TMP-1"})],
            processed_records=[(1, "tmp-1", {"order_id": "TMP-1"})],
            clear_existing=True,
        )
        # Caller rolls back transaction before commit -> neither raw nor processed may persist
        db_session.rollback()

        raw_count = db_session.scalar(
            sa.select(sa.func.count(DatasetRawRecord.id)).where(DatasetRawRecord.pipeline_run_id == run.id)
        )
        proc_count = db_session.scalar(
            sa.select(sa.func.count(DatasetProcessedRecord.id)).where(
                DatasetProcessedRecord.pipeline_run_id == run.id
            )
        )
        assert raw_count == 0
        assert proc_count == 0
