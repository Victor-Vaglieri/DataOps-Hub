"""Deterministic Pandas transformations, Pandera schema validation, and JSONB serialization."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd
import pandera.pandas as pa
from pandera.engines import pandas_engine

_TRUE_STRINGS = frozenset({"true", "1", "yes", "y", "t", "sim", "s"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "n", "f", "nao", "não"})


def _is_scalar_na(value: Any) -> bool:
    """Safely test whether a scalar value is missing (None, NaN, NaT, pd.NA)."""
    if value is None:
        return True
    if isinstance(value, (dict, list, tuple, set, bytes, bytearray)):
        return False
    try:
        result = pd.isna(value)
    except (TypeError, ValueError):
        return False
    if isinstance(result, (bool, np.bool_)):
        return bool(result)
    return False


def _sanitize_jsonb_value(value: Any) -> Any:
    """Convert Pandas/NumPy/temporal scalars into strictly valid JSONB-safe Python primitives."""
    if value is None:
        return None
    if isinstance(value, dict):
        return {str(k): _sanitize_jsonb_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_jsonb_value(item) for item in value]
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, (pd.Timestamp, datetime)):
        if _is_scalar_na(value):
            return None
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        float_val = float(value)
        if math.isnan(float_val) or math.isinf(float_val):
            return None
        return float_val
    if isinstance(value, Decimal):
        if value.is_nan() or value.is_infinite():
            return None
        return float(value)
    if _is_scalar_na(value):
        return None
    if isinstance(value, str):
        return value
    return str(value)


def serialize_jsonb_payload(record: dict[str, Any]) -> dict[str, Any]:
    """Normalize a dictionary into a strict JSONB-safe payload (no NaN/NaT/Inf, ISO-8601 dates)."""
    return {str(k): _sanitize_jsonb_value(v) for k, v in record.items()}


def dataframe_to_jsonb_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    """Convert every row of a DataFrame into a strict JSONB-safe dictionary."""
    if df.empty:
        return []
    raw_records = df.to_dict(orient="records")
    return [serialize_jsonb_payload(row) for row in raw_records]


def compute_record_key(
    payload: dict[str, Any],
    *,
    key_fields: Sequence[str] | None = None,
    row_number: int | None = None,
) -> str:
    """Compute a deterministic SHA-256 record key from explicit key fields or canonical payload."""
    cleaned = serialize_jsonb_payload(payload)
    if key_fields:
        selected = {str(field): cleaned.get(str(field)) for field in key_fields}
        canonical = json.dumps(selected, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    else:
        source_obj: dict[str, Any] = cleaned if cleaned else {"row_number": row_number}
        canonical = json.dumps(source_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _parse_bool_value(value: Any) -> bool | None:
    if _is_scalar_na(value):
        return None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        if int(value) in (0, 1):
            return bool(int(value))
        raise ValueError(f"Cannot cast integer {value!r} to bool.")
    if isinstance(value, (float, np.floating)):
        if float(value) in (0.0, 1.0):
            return bool(int(value))
        raise ValueError(f"Cannot cast float {value!r} to bool.")
    text_val = str(value).strip().lower()
    if text_val in _TRUE_STRINGS:
        return True
    if text_val in _FALSE_STRINGS:
        return False
    raise ValueError(f"Cannot cast value {value!r} to bool.")


def _cast_series(series: pd.Series, target_type: str) -> pd.Series:
    normalized = target_type.strip().lower()

    if normalized in {"str", "string"}:
        return series.map(lambda v: None if _is_scalar_na(v) else str(v))

    if normalized in {"int", "integer", "int64"}:
        numeric = pd.to_numeric(series, errors="raise")
        if numeric.isna().any():
            return numeric.astype("Int64")
        return numeric.astype("int64")

    if normalized in {"float", "number", "float64", "decimal"}:
        return pd.to_numeric(series, errors="raise").astype("float64")

    if normalized in {"bool", "boolean"}:
        parsed = series.map(_parse_bool_value)
        if parsed.isna().any():
            return parsed.astype("boolean")
        return parsed.astype(bool)

    if normalized == "date":
        parsed_dt = pd.to_datetime(series, errors="raise")
        return parsed_dt.map(lambda v: None if _is_scalar_na(v) else v.date())

    if normalized in {"datetime", "timestamp"}:
        return pd.to_datetime(series, utc=True, errors="raise")

    raise ValueError(f"Tipo de cast não suportado: '{target_type}'.")


def _apply_filter(df: pd.DataFrame, rule: dict[str, Any]) -> pd.DataFrame:
    column = str(rule.get("column") or "").strip()
    op = str(rule.get("op") or "eq").strip().lower()
    value = rule.get("value")

    if not column:
        raise ValueError("Regra de filtro exige 'column'.")
    if column not in df.columns:
        raise ValueError(f"Coluna '{column}' não encontrada para filtro.")

    col = df[column]
    if op == "eq":
        mask = col == value
    elif op == "ne":
        mask = col != value
    elif op == "gt":
        mask = col > value
    elif op == "gte":
        mask = col >= value
    elif op == "lt":
        mask = col < value
    elif op == "lte":
        mask = col <= value
    elif op == "in":
        if not isinstance(value, (list, tuple, set)):
            raise ValueError("Operador 'in' exige uma lista de valores.")
        mask = col.isin(value)
    elif op == "not_in":
        if not isinstance(value, (list, tuple, set)):
            raise ValueError("Operador 'not_in' exige uma lista de valores.")
        mask = ~col.isin(value)
    elif op == "contains":
        mask = col.astype(str).str.contains(str(value), na=False, regex=False)
    elif op == "is_null":
        mask = col.isna()
    elif op == "not_null":
        mask = col.notna()
    else:
        raise ValueError(f"Operador de filtro não suportado: '{op}'.")

    return df.loc[mask.fillna(False)]


def _is_date_series(series: pd.Series) -> bool:
    non_null = series.dropna()
    if non_null.empty:
        return True
    return bool(non_null.map(lambda v: isinstance(v, date) and not isinstance(v, datetime)).all())


def _build_pandera_column(
    col_name: str,
    spec: dict[str, Any],
    df: pd.DataFrame,
) -> pa.Column:
    col_type = str(spec.get("type") or "str").strip().lower()
    nullable = bool(spec.get("nullable", True))
    required = bool(spec.get("required", True))
    coerce = bool(spec.get("coerce", False))

    checks: list[pa.Check] = []
    if spec.get("min") is not None:
        checks.append(pa.Check.greater_than_or_equal_to(spec["min"]))
    if spec.get("max") is not None:
        checks.append(pa.Check.less_than_or_equal_to(spec["max"]))
    if isinstance(spec.get("isin"), list):
        checks.append(pa.Check.isin(spec["isin"]))

    if col_type in {"str", "string"}:
        return pa.Column(str, nullable=nullable, required=required, coerce=coerce, checks=checks or None)

    if col_type in {"int", "integer", "int64"}:
        dtype: Any = int
        if col_name in df.columns and str(df[col_name].dtype) == "Int64":
            dtype = "Int64"
        return pa.Column(dtype, nullable=nullable, required=required, coerce=coerce, checks=checks or None)

    if col_type in {"float", "number", "float64", "decimal"}:
        return pa.Column(float, nullable=nullable, required=required, coerce=coerce, checks=checks or None)

    if col_type in {"bool", "boolean"}:
        dtype_bool: Any = bool
        if col_name in df.columns and str(df[col_name].dtype) == "boolean":
            dtype_bool = "boolean"
        return pa.Column(
            dtype_bool, nullable=nullable, required=required, coerce=coerce, checks=checks or None
        )

    if col_type == "date":
        date_checks = [pa.Check(_is_date_series, name="is_date"), *checks]
        return pa.Column(object, nullable=nullable, required=required, coerce=False, checks=date_checks)

    if col_type in {"datetime", "timestamp"}:
        dt_dtype: Any = pa.DateTime
        if col_name in df.columns and isinstance(df[col_name].dtype, pd.DatetimeTZDtype):
            dt_dtype = pandas_engine.DateTime(time_zone_agnostic=True)  # type: ignore[call-arg]
        return pa.Column(dt_dtype, nullable=nullable, required=required, coerce=coerce, checks=checks or None)

    raise ValueError(f"Tipo de coluna Pandera não suportado para '{col_name}': '{col_type}'.")


def _validate_with_pandera(df: pd.DataFrame, expected_schema: dict[str, Any]) -> pd.DataFrame:
    columns_spec = expected_schema.get("columns")
    if not isinstance(columns_spec, dict) or not columns_spec:
        return df

    pa_columns: dict[str, pa.Column] = {}
    for col_name, spec in columns_spec.items():
        if not isinstance(spec, dict):
            continue
        pa_columns[str(col_name)] = _build_pandera_column(str(col_name), spec, df)

    if not pa_columns:
        return df

    strict = bool(expected_schema.get("strict", False))
    schema = pa.DataFrameSchema(columns=pa_columns, strict=strict)
    validated = schema.validate(df)
    return validated


def transform_dataframe(
    df: pd.DataFrame,
    *,
    transform_rules: dict[str, Any] | None = None,
    expected_schema: dict[str, Any] | None = None,
) -> pd.DataFrame:
    """Apply deterministic Pandas rules (rename, trim, cast, filters) and Pandera schema validation."""
    result = df.copy()
    rules = transform_rules or {}

    # 1. Rename columns
    rename_map = rules.get("rename")
    if isinstance(rename_map, dict) and rename_map:
        result = result.rename(columns={str(k): str(v) for k, v in rename_map.items()})

    # 2. Trim whitespace on selected columns (or all string columns when trim=True)
    trim_spec = rules.get("trim")
    if trim_spec is True:
        for col_name in result.columns:
            if pd.api.types.is_string_dtype(result[col_name]) or result[col_name].dtype == object:
                result[col_name] = result[col_name].map(lambda v: v.strip() if isinstance(v, str) else v)
    elif isinstance(trim_spec, list):
        for col_name in trim_spec:
            col_key = str(col_name)
            if col_key in result.columns:
                result[col_key] = result[col_key].map(lambda v: v.strip() if isinstance(v, str) else v)

    # 3. Deterministic type casts
    cast_spec = rules.get("cast")
    if isinstance(cast_spec, dict):
        for col_name, target_type in cast_spec.items():
            col_key = str(col_name)
            if col_key in result.columns:
                result[col_key] = _cast_series(result[col_key], str(target_type))

    # 4. Deterministic row filters (preserves 1-based row_number index)
    filters_spec = rules.get("filters")
    if isinstance(filters_spec, list):
        for filter_rule in filters_spec:
            if isinstance(filter_rule, dict):
                result = _apply_filter(result, filter_rule)

    # Preserve index name
    if df.index.name is not None:
        result.index.name = df.index.name

    # 5. Pandera DataFrameSchema validation
    if expected_schema:
        result = _validate_with_pandera(result, expected_schema)
        if df.index.name is not None:
            result.index.name = df.index.name

    return result
