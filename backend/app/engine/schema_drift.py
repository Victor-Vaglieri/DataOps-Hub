"""Schema drift detection compatible with Pandas DataFrames and Pandera contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd

_TRUE_STRINGS = frozenset({"true", "1", "yes", "y", "t", "sim", "s"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "n", "f", "nao", "não"})


@dataclass(slots=True)
class SchemaDriftResult:
    """Structured result of schema drift comparison against expected_schema_json."""

    detected: bool = False
    added_columns: list[str] = field(default_factory=list)
    missing_columns: list[str] = field(default_factory=list)
    type_changes: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "detected": bool(self.detected),
            "added_columns": list(self.added_columns),
            "missing_columns": list(self.missing_columns),
            "type_changes": [dict(item) for item in self.type_changes],
        }


def _normalize_expected_type(raw_type: Any) -> str:
    normalized = str(raw_type or "str").strip().lower()
    if normalized in {"str", "string"}:
        return "str"
    if normalized in {"int", "integer", "int64"}:
        return "int"
    if normalized in {"float", "number", "float64", "decimal"}:
        return "float"
    if normalized in {"bool", "boolean"}:
        return "bool"
    if normalized == "date":
        return "date"
    if normalized in {"datetime", "timestamp"}:
        return "datetime"
    return normalized


def _infer_actual_type(series: pd.Series) -> str:
    if pd.api.types.is_bool_dtype(series):
        return "bool"
    if pd.api.types.is_integer_dtype(series):
        return "int"
    if pd.api.types.is_float_dtype(series):
        return "float"
    if pd.api.types.is_datetime64_any_dtype(series):
        return "datetime"
    non_null = series.dropna()
    if non_null.empty:
        return "unknown"
    sample = non_null.iloc[0]
    if isinstance(sample, (bool, np.bool_)):
        return "bool"
    if isinstance(sample, datetime):
        return "datetime"
    if isinstance(sample, date):
        return "date"
    if isinstance(sample, (int, np.integer)):
        return "int"
    if isinstance(sample, (float, np.floating)):
        return "float"
    return "str"


def _is_blank_or_null(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    try:
        res = pd.isna(value)
    except (TypeError, ValueError):
        return False
    return bool(res) if isinstance(res, (bool, np.bool_)) else False


def _can_parse_bool(value: Any) -> bool:
    if isinstance(value, (bool, np.bool_)):
        return True
    if isinstance(value, (int, np.integer)):
        return int(value) in (0, 1)
    if isinstance(value, (float, np.floating)):
        return float(value) in (0.0, 1.0)
    return str(value).strip().lower() in (_TRUE_STRINGS | _FALSE_STRINGS)


def _is_series_compatible_with_type(series: pd.Series, expected_type: str) -> bool:
    """Return True if a series' dtype/values are compatible with the expected logical type."""
    if series.empty:
        return True
    non_null = series[~series.map(_is_blank_or_null)]
    if non_null.empty:
        return True

    if expected_type == "str":
        if pd.api.types.is_string_dtype(series) or series.dtype == object:
            return True
        return False

    if expected_type == "float":
        if pd.api.types.is_bool_dtype(series):
            return False
        if pd.api.types.is_numeric_dtype(series):
            return True
        coerced = pd.to_numeric(non_null, errors="coerce")
        return bool(coerced.notna().all())

    if expected_type == "int":
        if pd.api.types.is_bool_dtype(series):
            return False
        if pd.api.types.is_integer_dtype(series):
            return True
        if pd.api.types.is_float_dtype(series):
            # Allow nullable integer columns promoted to float64 by CSV NaNs when all values are integral
            return bool(non_null.map(lambda v: float(v).is_integer()).all())
        coerced = pd.to_numeric(non_null, errors="coerce")
        if coerced.isna().any():
            return False
        return bool(coerced.map(lambda v: float(v).is_integer()).all())

    if expected_type == "bool":
        if pd.api.types.is_bool_dtype(series):
            return True
        return bool(non_null.map(_can_parse_bool).all())

    if expected_type == "date":
        if pd.api.types.is_datetime64_any_dtype(series):
            return True
        if non_null.map(lambda v: isinstance(v, date) and not isinstance(v, datetime)).all():
            return True
        try:
            parsed = pd.to_datetime(non_null, errors="coerce", format="mixed")
        except (TypeError, ValueError):
            parsed = pd.to_datetime(non_null, errors="coerce")
        return bool(parsed.notna().all())

    if expected_type == "datetime":
        if pd.api.types.is_datetime64_any_dtype(series):
            return True
        if non_null.map(lambda v: isinstance(v, (datetime, pd.Timestamp))).all():
            return True
        try:
            parsed = pd.to_datetime(non_null, utc=True, errors="coerce", format="mixed")
        except (TypeError, ValueError):
            parsed = pd.to_datetime(non_null, utc=True, errors="coerce")
        return bool(parsed.notna().all())

    return True


def detect_schema_drift(
    df: pd.DataFrame,
    expected_schema: dict[str, Any] | None,
) -> SchemaDriftResult:
    """Compare a DataFrame against expected_schema_json and report added/missing columns and type drift."""
    if not expected_schema or not isinstance(expected_schema, dict):
        return SchemaDriftResult(detected=False)

    columns_spec = expected_schema.get("columns")
    if not isinstance(columns_spec, dict) or not columns_spec:
        return SchemaDriftResult(detected=False)

    expected_cols = [str(col) for col in columns_spec.keys()]
    actual_cols = [str(col) for col in df.columns]
    expected_set = set(expected_cols)
    actual_set = set(actual_cols)

    added_columns = [col for col in actual_cols if col not in expected_set]
    missing_columns = [col for col in expected_cols if col not in actual_set]
    type_changes: list[dict[str, Any]] = []

    for col_name in expected_cols:
        if col_name not in actual_set:
            continue
        spec = columns_spec.get(col_name)
        if not isinstance(spec, dict) or not spec.get("type"):
            continue
        expected_type = _normalize_expected_type(spec["type"])
        series = df[col_name]
        if not _is_series_compatible_with_type(series, expected_type):
            actual_type = _infer_actual_type(series)
            type_changes.append(
                {
                    "column": col_name,
                    "expected_type": expected_type,
                    "actual_type": actual_type,
                }
            )

    detected = bool(added_columns or missing_columns or type_changes)
    return SchemaDriftResult(
        detected=detected,
        added_columns=added_columns,
        missing_columns=missing_columns,
        type_changes=type_changes,
    )
