"""Data quality engine powered by Pandas + Pandera with chunk-safe deduplication and quarantine policies."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final, Literal

import numpy as np
import pandas as pd
import pandera.pandas as pa
from pandera.errors import SchemaErrors

from app.engine.schema_drift import SchemaDriftResult, detect_schema_drift
from app.engine.transformer import dataframe_to_jsonb_records, serialize_jsonb_payload

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TRUE_STRINGS = frozenset({"true", "1", "yes", "y", "t", "sim", "s"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "n", "f", "nao", "não"})

_SCALAR_CONSISTENCY_OPS = frozenset({"min", "gte", "max", "lte", "gt", "lt", "eq", "ne"})
_SET_CONSISTENCY_OPS = frozenset({"allowed_values", "in", "not_in"})
_COLUMN_CONSISTENCY_OPS = frozenset(
    {"lte_column", "lt_column", "gte_column", "gt_column", "eq_column", "ne_column"}
)
SUPPORTED_CONSISTENCY_OPS = _SCALAR_CONSISTENCY_OPS | _SET_CONSISTENCY_OPS | _COLUMN_CONSISTENCY_OPS
SUPPORTED_FAILURE_POLICIES = frozenset({"quarantine_partial", "fail_on_error"})
MAX_UNIQUE_KEYS_CEILING: Final[int] = 100_000
DEFAULT_MAX_UNIQUE_KEYS: Final[int] = MAX_UNIQUE_KEYS_CEILING


class QualityMemoryLimitError(ValueError):
    """Raised when in-memory cross-chunk unique key tracking reaches its configured cap."""


def validate_max_unique_keys(raw_value: object) -> int:
    """Validate max_unique_keys as a strict int in [1, MAX_UNIQUE_KEYS_CEILING] (rejecting bools)."""
    if isinstance(raw_value, bool) or not isinstance(raw_value, int):
        raise ValueError(f"max_unique_keys deve ser um inteiro entre 1 e {MAX_UNIQUE_KEYS_CEILING}.")
    if raw_value < 1 or raw_value > MAX_UNIQUE_KEYS_CEILING:
        raise ValueError(
            f"max_unique_keys deve estar entre 1 e {MAX_UNIQUE_KEYS_CEILING} (recebido: {raw_value})."
        )
    return raw_value


@dataclass(slots=True)
class QuarantineEntry:
    """Single row-level quality violation captured for quarantine triage."""

    row_number: int
    column_name: str | None
    rule_type: str
    reason: str
    raw_snapshot: dict[str, Any]


@dataclass(slots=True)
class QualityChunkResult:
    """Result of evaluating a single DataFrame chunk."""

    valid_df: pd.DataFrame
    quarantine_entries: list[QuarantineEntry]
    schema_drift: SchemaDriftResult


@dataclass(slots=True)
class QualityEvaluationSummary:
    """Aggregated quality report and policy decision produced at finalize()."""

    total_rows: int
    valid_rows: int
    invalid_rows: int
    duplicate_rows: int
    null_violations: int
    type_violations: int
    consistency_violations: int
    schema_drift_detected: bool
    schema_drift_details: dict[str, Any]
    rule_results_json: dict[str, Any]
    quality_score: float
    run_status: Literal["SUCCESS", "PARTIAL_SUCCESS", "FAILED"]
    should_load_valid_rows: bool


@dataclass(slots=True)
class QualityEvaluationResult:
    """Convenience single-DataFrame evaluation result."""

    valid_df: pd.DataFrame
    quarantine_entries: list[QuarantineEntry]
    summary: QualityEvaluationSummary


@dataclass(slots=True)
class _CheckMetadata:
    rule_type: str
    column_name: str | None
    reason: str


def _is_missing_or_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (dict, list, tuple, set)):
        return False
    try:
        res = pd.isna(value)
    except (TypeError, ValueError):
        return False
    return bool(res) if isinstance(res, (bool, np.bool_)) else False


def _normalize_type_name(raw_type: Any) -> str:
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


def _check_not_null_series(series: pd.Series) -> pd.Series:
    return ~series.map(_is_missing_or_blank)


def _check_type_series(series: pd.Series, expected_type: str) -> pd.Series:
    """Return boolean mask (True=valid) for non-null values matching expected_type."""
    missing_mask = series.map(_is_missing_or_blank)
    result = pd.Series(True, index=series.index, dtype=bool)
    non_null = series[~missing_mask]
    if non_null.empty:
        return result

    if expected_type == "str":
        return result

    if expected_type == "float":
        if pd.api.types.is_bool_dtype(series):
            result.loc[~missing_mask] = False
            return result
        coerced = pd.to_numeric(non_null, errors="coerce")
        valid_non_null = coerced.notna() & np.isfinite(coerced.fillna(0.0))
        result.loc[~missing_mask] = valid_non_null
        return result

    if expected_type == "int":
        if pd.api.types.is_bool_dtype(series):
            result.loc[~missing_mask] = False
            return result
        coerced = pd.to_numeric(non_null, errors="coerce")
        valid_non_null = coerced.notna() & coerced.map(
            lambda v: bool(np.isfinite(v) and float(v).is_integer()) if pd.notna(v) else False
        )
        result.loc[~missing_mask] = valid_non_null
        return result

    if expected_type == "bool":

        def _is_bool_val(v: Any) -> bool:
            if isinstance(v, (bool, np.bool_)):
                return True
            if isinstance(v, (int, np.integer)):
                return int(v) in (0, 1)
            if isinstance(v, (float, np.floating)):
                return float(v) in (0.0, 1.0)
            return str(v).strip().lower() in (_TRUE_STRINGS | _FALSE_STRINGS)

        result.loc[~missing_mask] = non_null.map(_is_bool_val)
        return result

    if expected_type == "date":
        if pd.api.types.is_datetime64_any_dtype(series):
            return result
        try:
            parsed = pd.to_datetime(non_null, errors="coerce", format="mixed")
        except (TypeError, ValueError):
            parsed = pd.to_datetime(non_null, errors="coerce")
        result.loc[~missing_mask] = parsed.notna()
        return result

    if expected_type == "datetime":
        if pd.api.types.is_datetime64_any_dtype(series):
            return result
        try:
            parsed = pd.to_datetime(non_null, utc=True, errors="coerce", format="mixed")
        except (TypeError, ValueError):
            parsed = pd.to_datetime(non_null, utc=True, errors="coerce")
        result.loc[~missing_mask] = parsed.notna()
        return result

    return result


def _check_format_series(series: pd.Series, format_spec: Any) -> pd.Series:
    """Return boolean mask (True=valid) for non-null values matching a declarative format rule."""
    missing_mask = series.map(_is_missing_or_blank)
    result = pd.Series(True, index=series.index, dtype=bool)
    non_null = series[~missing_mask]
    if non_null.empty:
        return result

    if isinstance(format_spec, str):
        fmt = format_spec.strip().lower()
        if fmt == "email":
            result.loc[~missing_mask] = non_null.map(lambda v: bool(_EMAIL_RE.match(str(v).strip())))
            return result
        if fmt in {"datetime", "timestamp"}:
            return _check_type_series(series, "datetime")
        if fmt == "date":
            return _check_type_series(series, "date")
        raise ValueError(f"Formato declarativo não suportado: '{format_spec}'.")

    if isinstance(format_spec, dict) and isinstance(format_spec.get("regex"), str):
        compiled = re.compile(format_spec["regex"])
        result.loc[~missing_mask] = non_null.map(lambda v: bool(compiled.search(str(v))))
        return result

    raise ValueError(f"Especificação de formato inválida: {format_spec!r}.")


def _compare_scalar_series(series: pd.Series, op: str, expected_value: Any) -> pd.Series:
    """Declaratively evaluate a scalar comparison without eval/exec, skipping unparseable/null cells."""
    missing_mask = series.map(_is_missing_or_blank)
    result = pd.Series(True, index=series.index, dtype=bool)
    non_null = series[~missing_mask]
    if non_null.empty:
        return result

    if isinstance(expected_value, (int, float, np.number)) and not isinstance(expected_value, bool):
        numeric = pd.to_numeric(non_null, errors="coerce")
        parseable = numeric.notna()
        if not parseable.any():
            return result
        vals = numeric[parseable]
        threshold = float(expected_value)
        if op in {"min", "gte"}:
            cmp_res = vals >= threshold
        elif op in {"max", "lte"}:
            cmp_res = vals <= threshold
        elif op == "gt":
            cmp_res = vals > threshold
        elif op == "lt":
            cmp_res = vals < threshold
        elif op == "eq":
            cmp_res = vals == threshold
        elif op == "ne":
            cmp_res = vals != threshold
        else:
            raise ValueError(f"Operador de consistência não suportado: '{op}'.")
        result.loc[vals.index] = cmp_res
        return result

    # String / generic scalar comparison
    if op == "eq":
        result.loc[~missing_mask] = non_null == expected_value
    elif op == "ne":
        result.loc[~missing_mask] = non_null != expected_value
    elif op in {"min", "gte"}:
        result.loc[~missing_mask] = non_null.astype(str) >= str(expected_value)
    elif op in {"max", "lte"}:
        result.loc[~missing_mask] = non_null.astype(str) <= str(expected_value)
    elif op == "gt":
        result.loc[~missing_mask] = non_null.astype(str) > str(expected_value)
    elif op == "lt":
        result.loc[~missing_mask] = non_null.astype(str) < str(expected_value)
    else:
        raise ValueError(f"Operador de consistência não suportado: '{op}'.")
    return result


def _compare_set_series(series: pd.Series, op: str, allowed_values: list[Any]) -> pd.Series:
    missing_mask = series.map(_is_missing_or_blank)
    result = pd.Series(True, index=series.index, dtype=bool)
    non_null = series[~missing_mask]
    if non_null.empty:
        return result

    if op in {"allowed_values", "in"}:
        result.loc[~missing_mask] = non_null.isin(allowed_values)
    elif op == "not_in":
        result.loc[~missing_mask] = ~non_null.isin(allowed_values)
    else:
        raise ValueError(f"Operador de conjunto não suportado: '{op}'.")
    return result


def _compare_columns_df(df: pd.DataFrame, col_a: str, op: str, col_b: str) -> pd.Series:
    """Declaratively compare two columns row-by-row without eval/exec."""
    result = pd.Series(True, index=df.index, dtype=bool)
    if col_a not in df.columns or col_b not in df.columns:
        return result

    s_a = df[col_a]
    s_b = df[col_b]
    valid_both = (~s_a.map(_is_missing_or_blank)) & (~s_b.map(_is_missing_or_blank))
    if not valid_both.any():
        return result

    num_a = pd.to_numeric(s_a[valid_both], errors="coerce")
    num_b = pd.to_numeric(s_b[valid_both], errors="coerce")
    both_num = num_a.notna() & num_b.notna()
    if both_num.any():
        a_vals = num_a[both_num]
        b_vals = num_b[both_num]
    else:
        a_vals = s_a[valid_both].astype(str)
        b_vals = s_b[valid_both].astype(str)

    if op == "lte_column":
        cmp_res = a_vals <= b_vals
    elif op == "lt_column":
        cmp_res = a_vals < b_vals
    elif op == "gte_column":
        cmp_res = a_vals >= b_vals
    elif op == "gt_column":
        cmp_res = a_vals > b_vals
    elif op == "eq_column":
        cmp_res = a_vals == b_vals
    elif op == "ne_column":
        cmp_res = a_vals != b_vals
    else:
        raise ValueError(f"Operador entre colunas não suportado: '{op}'.")

    result.loc[a_vals.index] = cmp_res
    return result


def _hash_composite_key(values: tuple[Any, ...]) -> bytes:
    """Produce a compact 16-byte digest for memory-bounded cross-chunk duplicate detection."""
    normalized = [serialize_jsonb_payload({"v": val})["v"] for val in values]
    encoded = json.dumps(normalized, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.blake2b(encoded, digest_size=16).digest()


def _coerce_valid_df_types(df: pd.DataFrame, expected_schema: dict[str, Any]) -> pd.DataFrame:
    """Safely coerce valid rows to their expected Pandas dtypes when declared in expected_schema."""
    columns_spec = expected_schema.get("columns")
    if df.empty or not isinstance(columns_spec, dict):
        return df

    coerced = df.copy()
    for col_name, spec in columns_spec.items():
        if col_name not in coerced.columns or not isinstance(spec, dict) or not spec.get("type"):
            continue
        expected_type = _normalize_type_name(spec["type"])
        series = coerced[col_name]
        try:
            if expected_type == "float" and not pd.api.types.is_float_dtype(series):
                coerced[col_name] = pd.to_numeric(series, errors="raise").astype("float64")
            elif expected_type == "int" and not pd.api.types.is_integer_dtype(series):
                num = pd.to_numeric(series, errors="raise")
                coerced[col_name] = num.astype("Int64") if num.isna().any() else num.astype("int64")
            elif expected_type == "datetime" and not pd.api.types.is_datetime64_any_dtype(series):
                coerced[col_name] = pd.to_datetime(series, utc=True, errors="raise")
            elif expected_type == "date":
                is_all_dates = (
                    series.dropna().map(lambda v: isinstance(v, date) and not isinstance(v, datetime)).all()
                )
                if not is_all_dates:
                    parsed_dt = pd.to_datetime(series, errors="raise")
                    coerced[col_name] = parsed_dt.map(lambda v: None if _is_missing_or_blank(v) else v.date())
        except (TypeError, ValueError):
            # Keep original values if already valid under looser representation
            continue
    return coerced


class QualityEvaluator:
    """Chunk-by-chunk data quality evaluator powered by Pandas + Pandera.

    Keeps bounded per-run state (16-byte blake2b digests for cross-chunk duplicate keys and
    scalar violation counters) to fit comfortably within 512 MB RAM limits.
    """

    def __init__(
        self,
        expected_schema: dict[str, Any] | None = None,
        quality_rules: dict[str, Any] | None = None,
        *,
        max_unique_keys: int | None = None,
    ) -> None:
        self.expected_schema: dict[str, Any] = dict(expected_schema or {})
        self.quality_rules: dict[str, Any] = dict(quality_rules or {})

        if "max_unique_keys" in self.quality_rules and self.quality_rules["max_unique_keys"] is not None:
            rules_cap = validate_max_unique_keys(self.quality_rules["max_unique_keys"])
        else:
            rules_cap = MAX_UNIQUE_KEYS_CEILING

        if max_unique_keys is not None:
            arg_cap = validate_max_unique_keys(max_unique_keys)
            self.max_unique_keys: int = min(arg_cap, rules_cap)
        else:
            self.max_unique_keys = rules_cap

        policy = str(self.quality_rules.get("failure_policy") or "quarantine_partial").strip().lower()
        if policy not in SUPPORTED_FAILURE_POLICIES:
            raise ValueError(
                f"failure_policy inválida: '{policy}'. Use 'quarantine_partial' ou 'fail_on_error'."
            )
        self.failure_policy: str = policy

        raw_ratio = self.quality_rules.get("max_error_ratio", 1.0)
        try:
            ratio = float(raw_ratio)
        except (TypeError, ValueError) as exc:
            raise ValueError("max_error_ratio deve ser um número entre 0.0 e 1.0.") from exc
        if not (0.0 <= ratio <= 1.0):
            raise ValueError("max_error_ratio deve estar no intervalo [0.0, 1.0].")
        self.max_error_ratio: float = ratio

        self.block_on_missing_columns: bool = bool(self.quality_rules.get("block_on_missing_columns", False))
        self.block_on_schema_drift: bool = bool(self.quality_rules.get("block_on_schema_drift", False))

        self.not_null_columns: list[str] = self._resolve_not_null_columns()
        self.unique_keys: list[str] = [
            str(col).strip() for col in (self.quality_rules.get("unique_keys") or []) if str(col).strip()
        ]
        self.formats: dict[str, Any] = dict(self.quality_rules.get("formats") or {})
        self.consistency_rules: list[dict[str, Any]] = self._validate_consistency_rules(
            self.quality_rules.get("consistency") or []
        )
        self._validate_format_rules()

        # Bounded cross-chunk runtime state
        self._seen_keys: set[bytes] = set()
        self._row_cursor: int = 0
        self._total_rows: int = 0
        self._valid_rows: int = 0
        self._invalid_rows: int = 0
        self._duplicate_rows: int = 0
        self._null_violations: int = 0
        self._type_violations: int = 0
        self._consistency_violations: int = 0
        self._rule_counts: dict[str, int] = {}
        self._added_columns: list[str] = []
        self._missing_columns: list[str] = []
        self._type_changes: dict[str, dict[str, Any]] = {}
        self._blocking_drift: bool = False

    def _resolve_not_null_columns(self) -> list[str]:
        cols: list[str] = []
        for col in self.quality_rules.get("not_null") or []:
            name = str(col).strip()
            if name and name not in cols:
                cols.append(name)
        columns_spec = self.expected_schema.get("columns")
        if isinstance(columns_spec, dict):
            for col_name, spec in columns_spec.items():
                if isinstance(spec, dict) and spec.get("nullable") is False:
                    name = str(col_name).strip()
                    if name and name not in cols:
                        cols.append(name)
        return cols

    def _validate_format_rules(self) -> None:
        for col_name, fmt_spec in self.formats.items():
            if isinstance(fmt_spec, str):
                if fmt_spec.strip().lower() not in {"email", "date", "datetime", "timestamp"}:
                    raise ValueError(f"Formato não suportado para '{col_name}': '{fmt_spec}'.")
            elif isinstance(fmt_spec, dict) and isinstance(fmt_spec.get("regex"), str):
                re.compile(fmt_spec["regex"])
            else:
                raise ValueError(f"Regra de formato inválida para '{col_name}': {fmt_spec!r}.")

    def _validate_consistency_rules(self, raw_rules: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_rules, list):
            raise ValueError("Regra 'consistency' deve ser uma lista de dicionários declarativos.")
        validated: list[dict[str, Any]] = []
        for idx, rule in enumerate(raw_rules):
            if not isinstance(rule, dict):
                raise ValueError(f"Regra consistency[{idx}] deve ser um dicionário.")
            column = str(rule.get("column") or "").strip()
            op = str(rule.get("op") or "").strip().lower()
            if not column:
                raise ValueError(f"Regra consistency[{idx}] exige 'column'.")
            if op not in SUPPORTED_CONSISTENCY_OPS:
                raise ValueError(f"Operador de consistência não suportado em consistency[{idx}]: '{op}'.")
            if op in _SET_CONSISTENCY_OPS:
                vals = rule.get("values") if "values" in rule else rule.get("value")
                if not isinstance(vals, (list, tuple, set)):
                    raise ValueError(f"Regra consistency[{idx}] com op='{op}' exige uma lista em 'values'.")
            elif op in _COLUMN_CONSISTENCY_OPS:
                other = str(rule.get("other_column") or rule.get("value") or "").strip()
                if not other:
                    raise ValueError(f"Regra consistency[{idx}] com op='{op}' exige 'other_column'.")
            else:
                if "value" not in rule:
                    raise ValueError(f"Regra consistency[{idx}] com op='{op}' exige 'value'.")
            validated.append(dict(rule))
        return validated

    def _merge_drift(self, drift: SchemaDriftResult) -> None:
        for col in drift.added_columns:
            if col not in self._added_columns:
                self._added_columns.append(col)
        for col in drift.missing_columns:
            if col not in self._missing_columns:
                self._missing_columns.append(col)
        for item in drift.type_changes:
            col = str(item["column"])
            if col not in self._type_changes:
                self._type_changes[col] = dict(item)

        columns_spec = self.expected_schema.get("columns")
        missing_required: list[str] = []
        if isinstance(columns_spec, dict):
            for col in drift.missing_columns:
                spec = columns_spec.get(col)
                if isinstance(spec, dict) and spec.get("required", True):
                    missing_required.append(col)

        if (self.block_on_missing_columns and missing_required) or (
            self.block_on_schema_drift and drift.detected
        ):
            self._blocking_drift = True
            self._rule_counts["schema_drift"] = self._rule_counts.get("schema_drift", 0) + 1

    def _build_pandera_schema(
        self, df: pd.DataFrame
    ) -> tuple[pa.DataFrameSchema | None, dict[str, _CheckMetadata]]:
        """Compile declarative quality rules into a lazy Pandera DataFrameSchema."""
        pa_columns: dict[str, pa.Column] = {}
        df_checks: list[pa.Check] = []
        check_meta: dict[str, _CheckMetadata] = {}
        col_checks_map: dict[str, list[pa.Check]] = {}

        def _add_col_check(
            col_name: str,
            check_name: str,
            check_fn: Any,
            meta: _CheckMetadata,
            *,
            ignore_na: bool = True,
        ) -> None:
            check_meta[check_name] = meta
            col_checks_map.setdefault(col_name, []).append(
                pa.Check(check_fn, name=check_name, element_wise=False, ignore_na=ignore_na)
            )

        # 1. not_null rules
        for col_name in self.not_null_columns:
            if col_name not in df.columns:
                continue
            cname = f"not_null::{col_name}"
            _add_col_check(
                col_name,
                cname,
                _check_not_null_series,
                _CheckMetadata(
                    rule_type="not_null",
                    column_name=col_name,
                    reason=f"Coluna obrigatória '{col_name}' contém valor nulo ou vazio.",
                ),
                ignore_na=False,
            )

        # 2. expected_schema type checks (non-null cells only)
        schema_typed_cols: set[tuple[str, str]] = set()
        columns_spec = self.expected_schema.get("columns")
        if isinstance(columns_spec, dict):
            for col_name, spec in columns_spec.items():
                col_key = str(col_name)
                if col_key not in df.columns or not isinstance(spec, dict) or not spec.get("type"):
                    continue
                expected_type = _normalize_type_name(spec["type"])
                if expected_type == "str":
                    continue
                schema_typed_cols.add((col_key, expected_type))
                cname = f"type_mismatch::{col_key}::{expected_type}"
                _add_col_check(
                    col_key,
                    cname,
                    lambda s, et=expected_type: _check_type_series(s, et),
                    _CheckMetadata(
                        rule_type="type_mismatch",
                        column_name=col_key,
                        reason=(
                            f"Valor na coluna '{col_key}' incompatível com tipo esperado '{expected_type}'."
                        ),
                    ),
                )

        # 3. formats rules (email, regex, date, datetime)
        for col_name, fmt_spec in self.formats.items():
            col_key = str(col_name)
            if col_key not in df.columns:
                continue
            # Avoid duplicate violation when expected_schema already validates date/datetime on same column
            if isinstance(fmt_spec, str):
                norm_fmt = _normalize_type_name(fmt_spec)
                if (col_key, norm_fmt) in schema_typed_cols:
                    continue
            cname = f"format::{col_key}"
            fmt_label = fmt_spec if isinstance(fmt_spec, str) else "regex"
            _add_col_check(
                col_key,
                cname,
                lambda s, spec=fmt_spec: _check_format_series(s, spec),
                _CheckMetadata(
                    rule_type="format",
                    column_name=col_key,
                    reason=f"Valor na coluna '{col_key}' não atende ao formato '{fmt_label}'.",
                ),
            )

        # 4. consistency rules (scalar, set, and column-to-column)
        for idx, rule in enumerate(self.consistency_rules):
            col_key = str(rule["column"]).strip()
            op = str(rule["op"]).strip().lower()
            if col_key not in df.columns:
                continue

            if op in _SCALAR_CONSISTENCY_OPS:
                target_val = rule["value"]
                cname = f"consistency::{idx}::{col_key}::{op}"
                _add_col_check(
                    col_key,
                    cname,
                    lambda s, o=op, v=target_val: _compare_scalar_series(s, o, v),
                    _CheckMetadata(
                        rule_type="consistency",
                        column_name=col_key,
                        reason=f"Coluna '{col_key}' violou regra de consistência '{op} {target_val}'.",
                    ),
                )
            elif op in _SET_CONSISTENCY_OPS:
                raw_vals = rule.get("values") if "values" in rule else rule.get("value")
                allowed_list = list(raw_vals) if isinstance(raw_vals, (list, tuple, set)) else []
                cname = f"consistency::{idx}::{col_key}::{op}"
                _add_col_check(
                    col_key,
                    cname,
                    lambda s, o=op, vals=allowed_list: _compare_set_series(s, o, vals),
                    _CheckMetadata(
                        rule_type="consistency",
                        column_name=col_key,
                        reason=(
                            f"Coluna '{col_key}' violou regra '{op}' "
                            f"(valores permitidos: {allowed_list[:10]})."
                        ),
                    ),
                )
            elif op in _COLUMN_CONSISTENCY_OPS:
                other_col = str(rule.get("other_column") or rule.get("value") or "").strip()
                if other_col not in df.columns:
                    continue
                cname = f"consistency::{idx}::{col_key}::{op}::{other_col}"
                check_meta[cname] = _CheckMetadata(
                    rule_type="consistency",
                    column_name=col_key,
                    reason=f"Coluna '{col_key}' violou comparação '{op}' com coluna '{other_col}'.",
                )
                df_checks.append(
                    pa.Check(
                        lambda frame, a=col_key, o=op, b=other_col: _compare_columns_df(frame, a, o, b),
                        name=cname,
                        element_wise=False,
                    )
                )

        for col_name, checks in col_checks_map.items():
            pa_columns[col_name] = pa.Column(
                dtype=None,
                nullable=True,
                required=False,
                coerce=False,
                checks=checks,
            )

        if not pa_columns and not df_checks:
            return None, check_meta

        return pa.DataFrameSchema(columns=pa_columns, checks=df_checks or None, strict=False), check_meta

    def evaluate_chunk(self, df: pd.DataFrame) -> QualityChunkResult:
        """Evaluate a single chunk, updating bounded run-level counters and seen duplicate keys."""
        working = df.copy()
        if not pd.api.types.is_integer_dtype(working.index):
            working.index = pd.RangeIndex(
                self._row_cursor + 1,
                self._row_cursor + 1 + len(working),
                name="row_number",
            )
        elif working.index.name is None:
            working.index.name = "row_number"
        self._row_cursor += len(working)

        drift = detect_schema_drift(working, self.expected_schema if self.expected_schema else None)
        self._merge_drift(drift)

        chunk_total = len(working)
        self._total_rows += chunk_total
        if chunk_total == 0:
            return QualityChunkResult(valid_df=working, quarantine_entries=[], schema_drift=drift)

        entries: list[QuarantineEntry] = []
        recorded_keys: set[tuple[int, str | None, str]] = set()
        invalid_row_numbers: set[int] = set()

        def _record_violation(row_num: int, col_name: str | None, rule_type: str, reason: str) -> None:
            dedup_key = (row_num, col_name, rule_type)
            if dedup_key in recorded_keys:
                return
            recorded_keys.add(dedup_key)
            invalid_row_numbers.add(row_num)
            entries.append(
                QuarantineEntry(
                    row_number=row_num,
                    column_name=col_name,
                    rule_type=rule_type,
                    reason=reason,
                    raw_snapshot={},
                )
            )
            self._rule_counts[rule_type] = self._rule_counts.get(rule_type, 0) + 1
            if rule_type == "not_null":
                self._null_violations += 1
            elif rule_type in {"type_mismatch", "format"}:
                self._type_violations += 1
            elif rule_type == "consistency":
                self._consistency_violations += 1
            elif rule_type == "duplicate":
                self._duplicate_rows += 1

        # 1. Pandera lazy validation (not_null, type_mismatch, format, consistency)
        schema, check_meta = self._build_pandera_schema(working)
        if schema is not None:
            try:
                schema.validate(working, lazy=True)
            except SchemaErrors as exc:
                failure_cases = exc.failure_cases
                if failure_cases is not None and not failure_cases.empty:
                    for _, f_row in failure_cases.iterrows():
                        check_name = str(f_row.get("check") or "")
                        raw_idx = f_row.get("index")
                        meta = check_meta.get(check_name)
                        if meta is None or raw_idx is None or _is_missing_or_blank(raw_idx):
                            continue
                        try:
                            row_num = int(raw_idx)
                        except (TypeError, ValueError):
                            continue
                        _record_violation(row_num, meta.column_name, meta.rule_type, meta.reason)

        # 2. Intra-chunk and cross-chunk duplicate detection via bounded digest set
        active_unique_keys = [col for col in self.unique_keys if col in working.columns]
        if active_unique_keys:
            key_label = ",".join(active_unique_keys)
            key_frame = working[active_unique_keys]
            key_rows = key_frame.itertuples(index=False, name=None)
            for row_num, values in zip(working.index, key_rows, strict=True):
                if all(_is_missing_or_blank(v) for v in values):
                    continue
                digest = _hash_composite_key(values)
                if digest in self._seen_keys:
                    _record_violation(
                        int(row_num),
                        key_label,
                        "duplicate",
                        f"Chave única duplicada na(s) coluna(s) '{key_label}'.",
                    )
                else:
                    if len(self._seen_keys) >= self.max_unique_keys:
                        raise QualityMemoryLimitError(
                            f"Limite de chaves únicas em memória excedido "
                            f"(max_unique_keys={self.max_unique_keys})."
                        )
                    self._seen_keys.add(digest)

        entries.sort(key=lambda item: (item.row_number, item.rule_type, item.column_name or ""))

        if invalid_row_numbers:
            invalid_working = working.loc[working.index.isin(invalid_row_numbers)]
            serialized_invalid_rows = dataframe_to_jsonb_records(invalid_working)
            snapshots_by_row: dict[int, dict[str, Any]] = {
                int(row_num): payload
                for row_num, payload in zip(invalid_working.index, serialized_invalid_rows, strict=True)
            }
            for entry in entries:
                entry.raw_snapshot = dict(snapshots_by_row.get(entry.row_number, {}))

        valid_mask = ~working.index.isin(invalid_row_numbers)
        valid_df = working.loc[valid_mask].copy()
        if self.expected_schema:
            valid_df = _coerce_valid_df_types(valid_df, self.expected_schema)
        if working.index.name is not None:
            valid_df.index.name = working.index.name

        chunk_invalid = len(invalid_row_numbers)
        chunk_valid = chunk_total - chunk_invalid
        self._invalid_rows += chunk_invalid
        self._valid_rows += chunk_valid

        return QualityChunkResult(
            valid_df=valid_df,
            quarantine_entries=entries,
            schema_drift=drift,
        )

    def finalize(self) -> QualityEvaluationSummary:
        """Compute final quality score, schema drift summary, and load/fail policy decision."""
        drift_detected = bool(self._added_columns or self._missing_columns or self._type_changes)
        drift_details: dict[str, Any] = {
            "detected": drift_detected,
            "added_columns": list(self._added_columns),
            "missing_columns": list(self._missing_columns),
            "type_changes": list(self._type_changes.values()),
        }

        error_ratio = (self._invalid_rows / self._total_rows) if self._total_rows > 0 else 0.0
        if self._blocking_drift:
            quality_score = 0.0
        elif self._total_rows > 0:
            quality_score = round((self._valid_rows / self._total_rows) * 100.0, 2)
        else:
            quality_score = 100.0

        run_status: Literal["SUCCESS", "PARTIAL_SUCCESS", "FAILED"]
        should_load: bool

        if self._blocking_drift:
            run_status = "FAILED"
            should_load = False
        elif self._invalid_rows == 0:
            run_status = "SUCCESS"
            should_load = True
        elif self.failure_policy == "fail_on_error":
            run_status = "FAILED"
            should_load = False
        elif self._total_rows > 0 and self._valid_rows == 0:
            run_status = "FAILED"
            should_load = False
        elif error_ratio > self.max_error_ratio:
            run_status = "FAILED"
            should_load = False
        else:
            run_status = "PARTIAL_SUCCESS"
            should_load = True

        rule_results_json: dict[str, Any] = {
            "engine": "pandera",
            "policy": self.failure_policy,
            "max_error_ratio": self.max_error_ratio,
            "error_ratio": round(error_ratio, 4),
            "schema_drift_blocking": self._blocking_drift,
            "violations_by_rule": dict(self._rule_counts),
        }

        return QualityEvaluationSummary(
            total_rows=self._total_rows,
            valid_rows=self._valid_rows,
            invalid_rows=self._invalid_rows,
            duplicate_rows=self._duplicate_rows,
            null_violations=self._null_violations,
            type_violations=self._type_violations,
            consistency_violations=self._consistency_violations,
            schema_drift_detected=drift_detected,
            schema_drift_details=drift_details,
            rule_results_json=rule_results_json,
            quality_score=quality_score,
            run_status=run_status,
            should_load_valid_rows=should_load,
        )


def evaluate_quality(
    df: pd.DataFrame,
    *,
    expected_schema: dict[str, Any] | None = None,
    quality_rules: dict[str, Any] | None = None,
    max_unique_keys: int | None = None,
) -> QualityEvaluationResult:
    """Single-DataFrame convenience wrapper around QualityEvaluator."""
    evaluator = QualityEvaluator(
        expected_schema=expected_schema,
        quality_rules=quality_rules,
        max_unique_keys=max_unique_keys,
    )
    chunk_result = evaluator.evaluate_chunk(df)
    summary = evaluator.finalize()
    return QualityEvaluationResult(
        valid_df=chunk_result.valid_df,
        quarantine_entries=chunk_result.quarantine_entries,
        summary=summary,
    )
