"""Unit tests for Slice 4 Data Quality (Pandas + Pandera), Schema Drift, and Quarantine Policies.

Approved Slice 4 Quality & Schema Drift Engine Contract:
- ``app.engine.schema_drift``:
  - ``detect_schema_drift(df: pd.DataFrame, expected_schema: dict[str, Any] | None) -> SchemaDriftResult``
    Returns an object (or dict) exposing:
    - ``detected: bool``
    - ``added_columns: list[str]``
    - ``missing_columns: list[str]``
    - ``type_changes: list[dict[str, Any]]`` (each entry has ``column``, ``expected_type``, ``actual_type``)
- ``app.engine.quality``:
  - ``QualityEvaluator(expected_schema=None, quality_rules=None)``
    Stateful chunk-by-chunk evaluator keeping bounded per-run state (e.g., cross-chunk duplicate keys):
    - ``evaluate_chunk(df: pd.DataFrame) -> QualityChunkResult`` exposing:
      - ``valid_df: pd.DataFrame`` (preserves 1-based ``row_number`` index)
      - ``quarantine_entries: list[QuarantineEntry]`` (each item has ``row_number``, ``column_name``,
        ``rule_type``, ``reason``, ``raw_snapshot``)
      - ``schema_drift: SchemaDriftResult``
    - ``finalize() -> QualityEvaluationSummary`` exposing:
      - ``total_rows: int``, ``valid_rows: int``, ``invalid_rows: int``
      - ``duplicate_rows: int``, ``null_violations: int``, ``type_violations: int``,
        ``consistency_violations: int``
      - ``schema_drift_detected: bool``, ``schema_drift_details: dict[str, Any]``
      - ``rule_results_json: dict[str, Any]``, ``quality_score: float``
      - ``run_status: Literal["SUCCESS", "PARTIAL_SUCCESS", "FAILED"]``
      - ``should_load_valid_rows: bool``
  - ``evaluate_quality(df, *, expected_schema=None, quality_rules=None) -> QualityEvaluationResult``
    Single-DataFrame convenience wrapper returning ``valid_df``, ``quarantine_entries``, and ``summary``.

Declarative ``quality_rules_json`` structure tested:
- ``not_null``: ``list[str]`` (mandatory columns rejecting None/NaN/empty/whitespace strings)
- ``unique_keys``: ``list[str]`` (intra-chunk and cross-chunk deduplication keys)
- ``formats``: ``dict[str, str | dict[str, str]]`` (e.g., ``"email"``, ``"datetime"``, ``"date"``,
  or ``{"regex": "..."}``)
- ``consistency``: ``list[dict[str, Any]]`` declarative rules WITHOUT ``eval()``:
  ``min``/``max``/``gte``/``gt``/``lte``/``lt``, ``allowed_values``, and column comparisons
  (``lte_column``/``lt_column``/``gte_column``/``gt_column``/``eq_column``/``ne_column``)
- ``failure_policy``: ``"quarantine_partial"`` (default) | ``"fail_on_error"``
- ``max_error_ratio``: ``float`` in ``[0.0, 1.0]`` (escalates to ``FAILED`` when error ratio exceeds it)
- ``block_on_missing_columns`` / ``block_on_schema_drift``: ``bool``
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest


def _field(obj: Any, name: str) -> Any:
    """Read an attribute or dict key from a result dataclass/model/dict."""
    if isinstance(obj, dict):
        assert name in obj, f"Expected key '{name}' in result dict; got keys: {sorted(obj)}"
        return obj[name]
    assert hasattr(obj, name), f"Expected attribute '{name}' on {type(obj).__name__}."
    return getattr(obj, name)


def _summary_of(result: Any) -> Any:
    """Extract the summary object from evaluate_quality(...) or return result itself."""
    if isinstance(result, dict) and "summary" in result:
        return result["summary"]
    if hasattr(result, "summary"):
        return result.summary
    return result


class TestSchemaDriftDetection:
    """Verify detect_schema_drift on clean schemas, added/missing columns, type changes, and CSV fixture."""

    def test_detect_schema_drift_reports_no_drift_when_columns_and_types_match(self) -> None:
        from app.engine.schema_drift import detect_schema_drift

        df = pd.DataFrame(
            {
                "order_id": ["ORD-1", "ORD-2"],
                "amount": [120.50, 89.90],
                "quantity": [2, 5],
                "is_vip": [True, False],
                "order_date": pd.to_datetime(["2026-11-01T10:00:00Z", "2026-11-02T11:00:00Z"], utc=True),
            },
            index=pd.RangeIndex(1, 3, name="row_number"),
        )
        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "nullable": False, "required": True},
                "amount": {"type": "float", "nullable": False, "required": True},
                "quantity": {"type": "int", "nullable": False, "required": True},
                "is_vip": {"type": "bool", "nullable": False, "required": True},
                "order_date": {"type": "datetime", "nullable": False, "required": True},
            }
        }

        drift = detect_schema_drift(df, expected_schema)
        assert _field(drift, "detected") is False
        assert _field(drift, "added_columns") == []
        assert _field(drift, "missing_columns") == []
        assert _field(drift, "type_changes") == []

        empty_drift = detect_schema_drift(df, {})
        assert _field(empty_drift, "detected") is False

    def test_detect_schema_drift_detects_added_and_missing_columns(self) -> None:
        from app.engine.schema_drift import detect_schema_drift

        df = pd.DataFrame(
            {
                "order_id": ["ORD-1", "ORD-2"],
                "amount": [50.0, 75.0],
                "unexpected_extra": ["x", "y"],
            },
            index=pd.RangeIndex(1, 3, name="row_number"),
        )
        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "required": True},
                "amount": {"type": "float", "required": True},
                "currency": {"type": "str", "required": True},
            }
        }

        drift = detect_schema_drift(df, expected_schema)
        assert _field(drift, "detected") is True
        assert _field(drift, "added_columns") == ["unexpected_extra"]
        assert _field(drift, "missing_columns") == ["currency"]

    def test_detect_schema_drift_detects_type_changes(self) -> None:
        from app.engine.schema_drift import detect_schema_drift

        df = pd.DataFrame(
            {
                "order_id": ["ORD-1", "ORD-2"],
                "amount": ["100.0", "not-a-number"],
                "quantity": ["5", "ten"],
            },
            index=pd.RangeIndex(1, 3, name="row_number"),
        )
        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "required": True},
                "amount": {"type": "float", "required": True},
                "quantity": {"type": "int", "required": True},
            }
        }

        drift = detect_schema_drift(df, expected_schema)
        assert _field(drift, "detected") is True
        type_changes = _field(drift, "type_changes")
        assert isinstance(type_changes, list) and len(type_changes) >= 2

        changed_by_col = {str(item["column"]): item for item in type_changes}
        assert "amount" in changed_by_col
        assert "quantity" in changed_by_col
        assert changed_by_col["amount"].get("expected_type")
        assert changed_by_col["amount"].get("actual_type")

    def test_detect_schema_drift_on_examples_orders_with_errors_csv(self, repo_root: Path) -> None:
        from app.engine.schema_drift import detect_schema_drift

        csv_path = repo_root / "examples" / "orders_with_errors.csv"
        assert csv_path.is_file(), f"Missing reference dataset: {csv_path}"
        df = pd.read_csv(csv_path)
        df.index = pd.RangeIndex(1, len(df) + 1, name="row_number")

        # Contract expects 5 core columns; 'order_date' in CSV is an unexpected added column
        # and 'amount' contains 'not-a-number' causing type drift against float.
        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "nullable": False, "required": True},
                "customer_email": {"type": "str", "nullable": False, "required": True},
                "amount": {"type": "float", "nullable": False, "required": True},
                "currency": {"type": "str", "nullable": False, "required": True},
                "status": {"type": "str", "nullable": False, "required": True},
            }
        }

        drift = detect_schema_drift(df, expected_schema)
        assert _field(drift, "detected") is True
        assert "order_date" in _field(drift, "added_columns")
        type_change_cols = {str(item["column"]) for item in _field(drift, "type_changes")}
        assert "amount" in type_change_cols


class TestQualityRulesEvaluation:
    """Verify not_null, intra/inter-chunk duplicates, type/format via Pandera, safe consistency, and drift."""

    def test_not_null_rejects_none_nan_and_blank_strings_preserving_row_numbers(self) -> None:
        from app.engine.quality import evaluate_quality

        df = pd.DataFrame(
            {
                "order_id": ["ORD-1", "ORD-2", "ORD-3", "ORD-4"],
                "customer_email": ["ok@example.com", None, np.nan, "   "],
                "amount": [100.0, 200.0, 300.0, 400.0],
            },
            index=pd.RangeIndex(1, 5, name="row_number"),
        )
        quality_rules = {
            "not_null": ["order_id", "customer_email", "amount"],
            "failure_policy": "quarantine_partial",
        }

        result = evaluate_quality(df, quality_rules=quality_rules)
        valid_df = _field(result, "valid_df")
        quarantine = _field(result, "quarantine_entries")
        summary = _summary_of(result)

        assert list(valid_df.index) == [1]
        assert list(valid_df["order_id"]) == ["ORD-1"]
        assert _field(summary, "total_rows") == 4
        assert _field(summary, "valid_rows") == 1
        assert _field(summary, "invalid_rows") == 3
        assert _field(summary, "null_violations") >= 3

        quarantined_rows = {_field(entry, "row_number") for entry in quarantine}
        assert quarantined_rows == {2, 3, 4}
        for entry in quarantine:
            assert _field(entry, "rule_type") == "not_null"
            assert _field(entry, "column_name") == "customer_email"
            assert str(_field(entry, "reason")).strip()
            snapshot = _field(entry, "raw_snapshot")
            assert isinstance(snapshot, dict)
            # Raw snapshot must be strictly JSON-serializable (no raw NaN)
            json.dumps(snapshot, allow_nan=False)

    def test_duplicate_detection_catches_intra_chunk_and_inter_chunk_duplicates(self) -> None:
        from app.engine.quality import QualityEvaluator

        chunk_1 = pd.DataFrame(
            {
                "order_id": ["ORD-1", "ORD-2", "ORD-1"],
                "amount": [10.0, 20.0, 30.0],
            },
            index=pd.RangeIndex(1, 4, name="row_number"),
        )
        chunk_2 = pd.DataFrame(
            {
                "order_id": ["ORD-3", "ORD-2", "ORD-4"],
                "amount": [40.0, 50.0, 60.0],
            },
            index=pd.RangeIndex(4, 7, name="row_number"),
        )

        evaluator = QualityEvaluator(
            quality_rules={
                "unique_keys": ["order_id"],
                "failure_policy": "quarantine_partial",
            }
        )
        res_1 = evaluator.evaluate_chunk(chunk_1)
        res_2 = evaluator.evaluate_chunk(chunk_2)
        summary = evaluator.finalize()

        # Chunk 1 keeps first occurrence of ORD-1 (row 1) and ORD-2 (row 2), quarantines row 3
        assert list(_field(res_1, "valid_df").index) == [1, 2]
        q1 = _field(res_1, "quarantine_entries")
        assert [_field(e, "row_number") for e in q1] == [3]
        assert _field(q1[0], "rule_type") == "duplicate"

        # Chunk 2 catches ORD-2 (row 5) as duplicate of chunk 1's row 2!
        assert list(_field(res_2, "valid_df").index) == [4, 6]
        q2 = _field(res_2, "quarantine_entries")
        assert [_field(e, "row_number") for e in q2] == [5]
        assert _field(q2[0], "rule_type") == "duplicate"

        assert _field(summary, "total_rows") == 6
        assert _field(summary, "valid_rows") == 4
        assert _field(summary, "invalid_rows") == 2
        assert _field(summary, "duplicate_rows") == 2
        assert _field(summary, "run_status") == "PARTIAL_SUCCESS"

    def test_type_mismatch_and_format_validation_uses_pandera_without_polars(self) -> None:
        from app.engine.quality import evaluate_quality

        df = pd.DataFrame(
            {
                "order_id": ["ORD-1", "ORD-2", "ORD-3", "ORD-4", "ORD-5"],
                "customer_email": [
                    "ana@example.com",
                    "not-an-email",
                    "carla@example.com",
                    "diego@example.com",
                    "elena@example.com",
                ],
                "amount": ["100.50", "50.00", "not-a-number", "75.00", "90.00"],
                "order_date": [
                    "2026-11-01T10:00:00Z",
                    "2026-11-02T10:00:00Z",
                    "2026-11-03T10:00:00Z",
                    "invalid-date",
                    "2026-11-05T10:00:00Z",
                ],
                "coupon_code": ["VIP-10", "VIP-20", "VIP-30", "VIP-40", "BAD_COUPON"],
            },
            index=pd.RangeIndex(1, 6, name="row_number"),
        )
        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "nullable": False},
                "customer_email": {"type": "str", "nullable": False},
                "amount": {"type": "float", "nullable": False},
                "order_date": {"type": "datetime", "nullable": False},
                "coupon_code": {"type": "str", "nullable": False},
            }
        }
        quality_rules = {
            "formats": {
                "customer_email": "email",
                "coupon_code": {"regex": r"^VIP-\d{2}$"},
            },
            "failure_policy": "quarantine_partial",
        }

        result = evaluate_quality(df, expected_schema=expected_schema, quality_rules=quality_rules)
        valid_df = _field(result, "valid_df")
        quarantine = _field(result, "quarantine_entries")
        summary = _summary_of(result)

        # Stack guardrail: Pandas + Pandera only, never Polars
        assert "polars" not in sys.modules
        assert any(mod == "pandera" or mod.startswith("pandera.") for mod in sys.modules)

        assert list(valid_df.index) == [1]
        assert _field(summary, "valid_rows") == 1
        assert _field(summary, "invalid_rows") == 4
        assert _field(summary, "type_violations") >= 2

        by_row = {_field(e, "row_number"): e for e in quarantine}
        assert set(by_row.keys()) == {2, 3, 4, 5}
        assert _field(by_row[2], "rule_type") in {"format", "type_mismatch"}
        assert _field(by_row[2], "column_name") == "customer_email"
        assert _field(by_row[3], "rule_type") == "type_mismatch"
        assert _field(by_row[3], "column_name") == "amount"
        assert _field(by_row[4], "rule_type") in {"type_mismatch", "format"}
        assert _field(by_row[4], "column_name") == "order_date"
        assert _field(by_row[5], "rule_type") in {"format", "type_mismatch"}
        assert _field(by_row[5], "column_name") == "coupon_code"

    def test_consistency_rules_are_declarative_without_eval_and_reject_unsafe_operators(
        self, repo_root: Path
    ) -> None:
        from app.engine.quality import evaluate_quality

        # Static AST guardrail: backend/app/engine/quality.py must NEVER call eval() or exec()
        quality_source_path = repo_root / "backend" / "app" / "engine" / "quality.py"
        assert quality_source_path.is_file(), f"Missing production module: {quality_source_path}"
        tree = ast.parse(quality_source_path.read_text(encoding="utf-8"))
        forbidden_calls: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in {"eval", "exec", "__import__"}:
                    forbidden_calls.append(node.func.id)
        assert not forbidden_calls, f"Forbidden dynamic execution calls in quality.py: {forbidden_calls}"

        df = pd.DataFrame(
            {
                "order_id": ["ORD-1", "ORD-2", "ORD-3", "ORD-4", "ORD-5"],
                "gross_amount": [100.0, -50.0, 200.0, 150.0, 5000.0],
                "net_amount": [90.0, -50.0, 180.0, 250.0, 4500.0],
                "currency": ["BRL", "BRL", "XYZ", "USD", "EUR"],
            },
            index=pd.RangeIndex(1, 6, name="row_number"),
        )
        quality_rules = {
            "consistency": [
                {"column": "gross_amount", "op": "gte", "value": 0},
                {"column": "gross_amount", "op": "lte", "value": 1000},
                {"column": "currency", "op": "allowed_values", "values": ["BRL", "USD", "EUR"]},
                {"column": "net_amount", "op": "lte_column", "other_column": "gross_amount"},
            ],
            "failure_policy": "quarantine_partial",
        }

        result = evaluate_quality(df, quality_rules=quality_rules)
        valid_df = _field(result, "valid_df")
        quarantine = _field(result, "quarantine_entries")
        summary = _summary_of(result)

        # Only row 1 satisfies all 4 consistency rules
        assert list(valid_df.index) == [1]
        assert _field(summary, "valid_rows") == 1
        assert _field(summary, "invalid_rows") == 4
        assert _field(summary, "consistency_violations") >= 4
        assert {_field(e, "row_number") for e in quarantine} == {2, 3, 4, 5}
        assert all(_field(e, "rule_type") == "consistency" for e in quarantine)

        # Unsafe or unsupported consistency operator must raise ValueError cleanly (never eval)
        with pytest.raises(ValueError):
            evaluate_quality(
                df,
                quality_rules={
                    "consistency": [
                        {
                            "column": "gross_amount",
                            "op": "__import__('os').system('echo pwned')",
                            "value": 0,
                        }
                    ]
                },
            )

    def test_schema_drift_missing_required_column_triggers_blocking_failure(self) -> None:
        from app.engine.quality import evaluate_quality

        df = pd.DataFrame(
            {"order_id": ["ORD-1", "ORD-2"], "amount": [10.0, 20.0]},
            index=pd.RangeIndex(1, 3, name="row_number"),
        )
        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "required": True},
                "amount": {"type": "float", "required": True},
                "currency": {"type": "str", "required": True},
            }
        }

        result = evaluate_quality(
            df,
            expected_schema=expected_schema,
            quality_rules={"failure_policy": "quarantine_partial", "block_on_missing_columns": True},
        )
        summary = _summary_of(result)
        assert _field(summary, "schema_drift_detected") is True
        drift_details = _field(summary, "schema_drift_details")
        assert "currency" in drift_details.get("missing_columns", [])
        assert _field(summary, "run_status") == "FAILED"
        assert _field(summary, "should_load_valid_rows") is False

    def test_evaluate_quality_on_examples_orders_with_errors_csv_catches_all_8_violations(
        self, repo_root: Path
    ) -> None:
        from app.engine.quality import evaluate_quality

        csv_path = repo_root / "examples" / "orders_with_errors.csv"
        df = pd.read_csv(csv_path)
        df.index = pd.RangeIndex(1, len(df) + 1, name="row_number")

        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "nullable": False, "required": True},
                "customer_email": {"type": "str", "nullable": False, "required": True},
                "amount": {"type": "float", "nullable": False, "required": True},
                "currency": {"type": "str", "nullable": False, "required": True},
                "status": {"type": "str", "nullable": False, "required": True},
                "order_date": {"type": "datetime", "nullable": False, "required": True},
            }
        }
        quality_rules = {
            "not_null": ["order_id", "customer_email", "amount", "currency", "status", "order_date"],
            "unique_keys": ["order_id"],
            "formats": {"customer_email": "email"},
            "consistency": [
                {"column": "amount", "op": "gt", "value": 0},
                {"column": "currency", "op": "allowed_values", "values": ["BRL", "USD", "EUR"]},
                {
                    "column": "status",
                    "op": "allowed_values",
                    "values": ["paid", "shipped", "delivered"],
                },
            ],
            "failure_policy": "quarantine_partial",
        }

        result = evaluate_quality(df, expected_schema=expected_schema, quality_rules=quality_rules)
        valid_df = _field(result, "valid_df")
        quarantine = _field(result, "quarantine_entries")
        summary = _summary_of(result)

        # Rows 1 (ORD-2001) and 10 (ORD-2010) are valid; rows 2..9 have 8 distinct real errors
        assert list(valid_df.index) == [1, 10]
        assert list(valid_df["order_id"]) == ["ORD-2001", "ORD-2010"]
        assert _field(summary, "total_rows") == 10
        assert _field(summary, "valid_rows") == 2
        assert _field(summary, "invalid_rows") == 8
        assert _field(summary, "duplicate_rows") >= 1
        assert _field(summary, "null_violations") >= 1
        assert _field(summary, "type_violations") >= 2
        assert _field(summary, "consistency_violations") >= 3
        assert _field(summary, "run_status") == "PARTIAL_SUCCESS"
        assert _field(summary, "should_load_valid_rows") is True
        assert {_field(e, "row_number") for e in quarantine} == {2, 3, 4, 5, 6, 7, 8, 9}


class TestQualityFailurePolicies:
    """Verify SUCCESS, quarantine_partial, fail_on_error, max_error_ratio, and all-invalid policies."""

    def test_zero_violations_returns_success_and_loads_all_rows(self) -> None:
        from app.engine.quality import evaluate_quality

        df = pd.DataFrame(
            {
                "order_id": ["ORD-1", "ORD-2"],
                "amount": [10.0, 25.0],
                "currency": ["BRL", "USD"],
            },
            index=pd.RangeIndex(1, 3, name="row_number"),
        )
        result = evaluate_quality(
            df,
            expected_schema={
                "columns": {
                    "order_id": {"type": "str", "nullable": False},
                    "amount": {"type": "float", "nullable": False},
                    "currency": {"type": "str", "nullable": False},
                }
            },
            quality_rules={
                "not_null": ["order_id", "amount", "currency"],
                "unique_keys": ["order_id"],
                "consistency": [
                    {"column": "amount", "op": "gte", "value": 0},
                    {"column": "currency", "op": "allowed_values", "values": ["BRL", "USD", "EUR"]},
                ],
                "failure_policy": "quarantine_partial",
            },
        )
        summary = _summary_of(result)
        assert _field(summary, "total_rows") == 2
        assert _field(summary, "valid_rows") == 2
        assert _field(summary, "invalid_rows") == 0
        assert _field(summary, "run_status") == "SUCCESS"
        assert _field(summary, "should_load_valid_rows") is True
        assert _field(result, "quarantine_entries") == []

    def test_quarantine_partial_vs_fail_on_error_and_max_error_ratio(self) -> None:
        from app.engine.quality import evaluate_quality

        df = pd.DataFrame(
            {
                "order_id": ["ORD-1", "ORD-2", "ORD-3", "ORD-4"],
                "amount": [10.0, -5.0, 20.0, 30.0],
            },
            index=pd.RangeIndex(1, 5, name="row_number"),
        )
        base_consistency = [{"column": "amount", "op": "gte", "value": 0}]

        # 1. quarantine_partial (default): 1/4 = 0.25 invalid -> PARTIAL_SUCCESS, loads 3 valid rows
        partial = evaluate_quality(
            df,
            quality_rules={
                "consistency": base_consistency,
                "failure_policy": "quarantine_partial",
                "max_error_ratio": 0.5,
            },
        )
        partial_summary = _summary_of(partial)
        assert _field(partial_summary, "run_status") == "PARTIAL_SUCCESS"
        assert _field(partial_summary, "should_load_valid_rows") is True
        assert len(_field(partial, "valid_df")) == 3
        assert len(_field(partial, "quarantine_entries")) == 1

        # 2. fail_on_error: any error -> FAILED, blocks loading, preserves quarantine for diagnosis
        strict = evaluate_quality(
            df,
            quality_rules={
                "consistency": base_consistency,
                "failure_policy": "fail_on_error",
            },
        )
        strict_summary = _summary_of(strict)
        assert _field(strict_summary, "run_status") == "FAILED"
        assert _field(strict_summary, "should_load_valid_rows") is False
        assert len(_field(strict, "quarantine_entries")) == 1

        # 3. max_error_ratio exceeded (0.25 > 0.10): escalates quarantine_partial -> FAILED
        ratio_exceeded = evaluate_quality(
            df,
            quality_rules={
                "consistency": base_consistency,
                "failure_policy": "quarantine_partial",
                "max_error_ratio": 0.10,
            },
        )
        ratio_summary = _summary_of(ratio_exceeded)
        assert _field(ratio_summary, "run_status") == "FAILED"
        assert _field(ratio_summary, "should_load_valid_rows") is False
        assert len(_field(ratio_exceeded, "quarantine_entries")) == 1

    def test_all_rows_invalid_returns_failed_even_under_quarantine_partial(self) -> None:
        from app.engine.quality import evaluate_quality

        df = pd.DataFrame(
            {"order_id": ["ORD-1", "ORD-2"], "amount": [-10.0, -20.0]},
            index=pd.RangeIndex(1, 3, name="row_number"),
        )
        result = evaluate_quality(
            df,
            quality_rules={
                "consistency": [{"column": "amount", "op": "gte", "value": 0}],
                "failure_policy": "quarantine_partial",
            },
        )
        summary = _summary_of(result)
        assert _field(summary, "total_rows") == 2
        assert _field(summary, "valid_rows") == 0
        assert _field(summary, "invalid_rows") == 2
        assert _field(summary, "run_status") == "FAILED"
        assert _field(summary, "should_load_valid_rows") is False
        assert len(_field(result, "quarantine_entries")) == 2


class TestLazyRawSnapshotSerialization:
    """Verify raw_snapshot JSONB serialization happens on demand in a single post-validation batch."""

    def test_clean_chunk_skips_dataframe_to_jsonb_records_serialization(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import app.engine.quality as quality_module

        real_serialize = quality_module.dataframe_to_jsonb_records
        call_count = 0

        def _spy_serialize(df: pd.DataFrame) -> list[dict[str, Any]]:
            nonlocal call_count
            call_count += 1
            return real_serialize(df)

        monkeypatch.setattr(quality_module, "dataframe_to_jsonb_records", _spy_serialize)

        chunk = pd.DataFrame(
            {
                "item_id": np.array([1, 2, 3, 4], dtype="int64"),
                "amount": np.array([10.5, 20.0, 30.25, 40.75], dtype="float64"),
                "customer_email": [
                    "a@example.com",
                    "b@example.com",
                    "c@example.com",
                    "d@example.com",
                ],
            },
            index=pd.RangeIndex(1, 5, name="row_number"),
        )
        evaluator = quality_module.QualityEvaluator(
            quality_rules={
                "not_null": ["item_id", "amount", "customer_email"],
                "formats": {"customer_email": "email"},
                "failure_policy": "quarantine_partial",
            }
        )

        result = evaluator.evaluate_chunk(chunk)
        assert call_count == 0
        assert len(_field(result, "valid_df")) == 4
        assert _field(result, "quarantine_entries") == []

    def test_mixed_chunk_serializes_only_invalid_rows_once_preserving_types_and_distinct_dicts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import app.engine.quality as quality_module

        chunk = pd.DataFrame(
            {
                "item_id": np.array([101, 102, 103, 104, 105, 106, 107, 108, 109, 110], dtype="int64"),
                "amount": np.array(
                    [10.5, 20.25, 30.0, 40.75, 50.0, 60.5, 70.0, 80.25, 90.0, 100.5],
                    dtype="float64",
                ),
                "order_code": [
                    "ORD-01",
                    None,
                    "ORD-03",
                    "ORD-04",
                    "ORD-05",
                    "ORD-06",
                    "ORD-07",
                    "ORD-08",
                    "ORD-09",
                    "ORD-10",
                ],
                "customer_email": [
                    "u1@example.com",
                    "invalid-email-row-2",
                    "u3@example.com",
                    "u4@example.com",
                    "u5@example.com",
                    "u6@example.com",
                    "invalid-email-row-7",
                    "u8@example.com",
                    "u9@example.com",
                    "u10@example.com",
                ],
            },
            index=pd.RangeIndex(1, 11, name="row_number"),
        )
        assert chunk["item_id"].dtype == np.dtype("int64")
        assert chunk["amount"].dtype == np.dtype("float64")

        real_serialize = quality_module.dataframe_to_jsonb_records
        expected_by_row = {
            int(row_num): payload for row_num, payload in zip(chunk.index, real_serialize(chunk), strict=True)
        }

        received_frames: list[pd.DataFrame] = []

        def _spy_serialize(df: pd.DataFrame) -> list[dict[str, Any]]:
            received_frames.append(df.copy())
            return real_serialize(df)

        monkeypatch.setattr(quality_module, "dataframe_to_jsonb_records", _spy_serialize)

        evaluator = quality_module.QualityEvaluator(
            quality_rules={
                "not_null": ["order_code", "customer_email"],
                "formats": {"customer_email": "email"},
                "failure_policy": "quarantine_partial",
            }
        )

        result = evaluator.evaluate_chunk(chunk)
        quarantine = _field(result, "quarantine_entries")
        assert len(_field(result, "valid_df")) == 8
        assert len(received_frames) == 1
        assert len(received_frames[0]) == 2

        for entry in quarantine:
            row_num = _field(entry, "row_number")
            snapshot = _field(entry, "raw_snapshot")
            assert snapshot == expected_by_row[row_num]
            assert type(snapshot["item_id"]) is int
            assert type(snapshot["amount"]) is float

        row_2_entries = [entry for entry in quarantine if _field(entry, "row_number") == 2]
        assert len(row_2_entries) == 2
        assert {_field(entry, "rule_type") for entry in row_2_entries} == {"not_null", "format"}
        assert _field(row_2_entries[0], "raw_snapshot") == _field(row_2_entries[1], "raw_snapshot")
        assert _field(row_2_entries[0], "raw_snapshot") is not _field(row_2_entries[1], "raw_snapshot")
