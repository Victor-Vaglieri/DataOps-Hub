"""Unit tests for Slice 5 Read-Only AI Tools, Strict LLM Sanitizer, and Stack Guardrails.

Approved Slice 5 Tooling & Sanitizer Contract:
- Stack & Configuration:
  - Official SDK ``google-genai`` (FORBIDDEN: ``langchain``, ``google-generativeai``, ``polars``).
  - ``GEMINI_MODEL`` env var defaults to ``"gemini-2.5-flash"``.
  - ``AI_PROVIDER`` env var accepts ``"mock" | "gemini"`` (defaults to ``"mock"``).
- ``backend/app/ai/sanitizer.py``:
  - ``sanitize_for_llm(data: Any) -> Any`` recursively strips/redacts ``raw_snapshot``,
    ``raw_payload_json``, ``credentials_encrypted``, ``password_hash``, ``Authorization``,
    ``Bearer ...``, ``Basic ...``, ``api_key``, ``token``, ``secret``, ``password``,
    CPFs, and sensitive emails in strings, while preserving safe operational metadata
    (UUIDs, timestamps, status strings, numeric counters, column names, rule types)
    and never mutating caller input in place.
- ``backend/app/ai/tools.py``:
  - Fixed allowlist of exactly 6 read-only tools:
    1. ``list_runs(session, pipeline_id=None, status=None, date_from=None, date_to=None, limit=10)``
       (cap: ``limit <= 25``)
    2. ``get_run_details(session, run_id: str)``
    3. ``get_quality_report(session, run_id: str)`` — returns counters, ``schema_drift_details``,
       ``rule_results_json``, and structural quarantine aggregations grouped by
       ``(column_name, rule_type, reason, count)`` — NEVER returns ``raw_snapshot`` or raw rows.
    4. ``get_run_logs(session, run_id: str, level=None, limit=50)`` (cap: ``limit <= 100``;
       logs returned already sanitized)
    5. ``list_incidents(session, status=None, severity=None, pipeline_id=None, limit=10)``
       (cap: ``limit <= 25``)
    6. ``get_pipeline_metrics(session, pipeline_id=None, days=7)`` (bounds: ``1 <= days <= 90``)
  - ``execute_read_only_tool(session, name: str, args: dict[str, Any] | None = None)``:
    - Rejects any tool outside the 6-tool allowlist (e.g., ``delete_source``, ``trigger_pipeline``,
      ``resolve_incident``).
    - Executes inside a DB-level read-only context/transaction (``SET TRANSACTION READ ONLY`` on
      PostgreSQL; ``PRAGMA query_only = ON`` or equivalent read-only guard on SQLite), restoring
      normal session writeability afterward so audit logs can still be persisted.
"""

from __future__ import annotations

import copy
import importlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from app.db.models import (
    Incident,
    Pipeline,
    PipelineRun,
    QualityReport,
    QuarantineRecord,
    RateLimitWindow,
    RunLog,
)
from tests.conftest import _clear_settings_cache

EXPECTED_TOOL_NAMES = frozenset(
    {
        "list_runs",
        "get_run_details",
        "get_quality_report",
        "get_run_logs",
        "list_incidents",
        "get_pipeline_metrics",
    }
)


def _extract_list(
    result: Any, candidate_keys: tuple[str, ...] = ("items", "runs", "logs", "incidents")
) -> list[Any]:
    """Normalize either a raw list or a dict envelope containing items into a Python list."""
    if isinstance(result, list):
        return result
    if isinstance(result, dict):
        for key in candidate_keys:
            value = result.get(key)
            if isinstance(value, list):
                return value
    raise AssertionError(
        f"Expected list or dict with one of {candidate_keys}, got {type(result).__name__}: {result!r}"
    )


def _extract_quarantine_groups(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Locate structural quarantine aggregation entries inside a get_quality_report() payload."""
    for key in (
        "quarantine_summary",
        "quarantine_aggregations",
        "quarantine_groups",
        "quarantine_breakdown",
        "quarantine",
    ):
        value = report.get(key)
        if isinstance(value, list):
            return value
    raise AssertionError(
        "get_quality_report() must include structural quarantine aggregations "
        "(e.g. 'quarantine_summary' / 'quarantine_aggregations' list of "
        "{column_name, rule_type, reason, count}); "
        f"got keys: {sorted(report)}"
    )


class TestSlice5StackAndConfig:
    """Verify Slice 5 approved SDK/config defaults and forbidden library guardrails."""

    def test_approved_genai_sdk_and_forbidden_dependencies(self, repo_root: Path) -> None:
        pyproject = (repo_root / "backend" / "pyproject.toml").read_text(encoding="utf-8").lower()
        assert "google-genai" in pyproject, "backend/pyproject.toml must declare official 'google-genai'."
        assert "langchain" not in pyproject, "'langchain' is strictly forbidden."
        assert "google-generativeai" not in pyproject, (
            "Deprecated 'google-generativeai' is strictly forbidden."
        )
        assert "polars" not in pyproject, "'polars' is strictly forbidden."

        genai_mod = importlib.import_module("google.genai")
        assert hasattr(genai_mod, "Client"), "Official google.genai.Client must be importable."

    def test_gemini_model_and_ai_provider_settings_defaults_and_overrides(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.config import get_settings

        monkeypatch.delenv("AI_PROVIDER", raising=False)
        monkeypatch.delenv("GEMINI_MODEL", raising=False)
        _clear_settings_cache()

        defaults = get_settings()
        assert defaults.ai_provider == "mock"
        assert defaults.gemini_model == "gemini-2.5-flash"

        monkeypatch.setenv("AI_PROVIDER", "gemini")
        monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-pro")
        _clear_settings_cache()

        overridden = get_settings()
        assert overridden.ai_provider == "gemini"
        assert overridden.gemini_model == "gemini-2.5-pro"

        _clear_settings_cache()


class TestSanitizeForLlm:
    """Verify strict PII, secret, and raw_snapshot redaction in app.ai.sanitizer.sanitize_for_llm."""

    def test_strips_raw_snapshot_and_sensitive_keys_recursively_without_mutating_input(self) -> None:
        from app.ai.sanitizer import sanitize_for_llm

        sentinel_raw = "RAW_CUSTOMER_ROW_SECRET_VALUE_987654"
        payload: dict[str, Any] = {
            "run_id": "11111111-2222-3333-4444-555555555555",
            "status": "PARTIAL_SUCCESS",
            "rows_quarantined": 8,
            "raw_snapshot": {"order_id": "ORD-1", "secret_col": sentinel_raw},
            "raw_payload_json": {"order_id": "ORD-2", "secret_col": sentinel_raw},
            "credentials_encrypted": b"encrypted-bytes-ciphertext",
            "password_hash": "$argon2id$v=19$m=65536$superhash",
            "Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.topsecret.signature",
            "api_key": "AIzaSySecretKey1234567890",
            "token": "tok_live_9876543210",
            "secret": "ultra-secret-value",
            "password": "PlainPassword#2026!",
            "nested": {
                "details": [
                    {
                        "column_name": "amount",
                        "raw_snapshot": {"leak": sentinel_raw},
                        "x_api_key": "nested-secret-api-key",
                        "client_secret": "nested-client-secret",
                    }
                ]
            },
        }
        snapshot_before = copy.deepcopy(payload)

        sanitized = sanitize_for_llm(payload)
        serialized = json.dumps(sanitized, default=str)

        assert payload == snapshot_before, "sanitize_for_llm() must not mutate caller input in place."
        assert sentinel_raw not in serialized
        assert "eyJhbGciOiJIUzI1NiJ9" not in serialized
        assert "AIzaSySecretKey1234567890" not in serialized
        assert "tok_live_9876543210" not in serialized
        assert "ultra-secret-value" not in serialized
        assert "PlainPassword#2026!" not in serialized
        assert "$argon2id$" not in serialized
        assert "nested-secret-api-key" not in serialized
        assert "nested-client-secret" not in serialized
        assert "encrypted-bytes-ciphertext" not in serialized
        assert "raw_snapshot" not in sanitized
        assert "raw_payload_json" not in sanitized
        assert "raw_snapshot" not in sanitized["nested"]["details"][0]

        # Operational metadata must remain intact
        assert sanitized["run_id"] == "11111111-2222-3333-4444-555555555555"
        assert sanitized["status"] == "PARTIAL_SUCCESS"
        assert sanitized["rows_quarantined"] == 8
        assert sanitized["nested"]["details"][0]["column_name"] == "amount"

    def test_redacts_inline_bearer_secrets_cpf_and_emails_while_preserving_uuids(self) -> None:
        from app.ai.sanitizer import sanitize_for_llm

        run_uuid = "a1b2c3d4-e5f6-4a7b-8c9d-0123456789ab"
        noisy_log = (
            f"Run {run_uuid} failed at 2026-11-28T12:00:00Z calling upstream with "
            "Authorization: Bearer jwt_secret_token_abc123.def456, "
            "api_key=sk-secret-key-9999, password=DbPass!99, "
            "cliente CPF 123.456.789-01 (cpf=99988877766) email=maria.silva@cliente-privado.com.br"
        )

        cleaned = sanitize_for_llm(noisy_log)
        assert isinstance(cleaned, str)
        assert "jwt_secret_token_abc123" not in cleaned
        assert "sk-secret-key-9999" not in cleaned
        assert "DbPass!99" not in cleaned
        assert "123.456.789-01" not in cleaned
        assert "99988877766" not in cleaned
        assert "maria.silva@cliente-privado.com.br" not in cleaned
        # Safe operational identifiers must not be corrupted
        assert run_uuid in cleaned
        assert "2026-11-28T12:00:00Z" in cleaned


class TestReadOnlyAiTools:
    """Verify all 6 allowlisted read-only tools, limit caps, sanitization, and DB read-only guard."""

    def test_allowlist_has_exactly_six_approved_tools(self) -> None:
        from app.ai import tools as ai_tools

        for tool_name in EXPECTED_TOOL_NAMES:
            fn = getattr(ai_tools, tool_name, None)
            assert callable(fn), f"app.ai.tools must define callable tool '{tool_name}'."

        assert callable(getattr(ai_tools, "execute_read_only_tool", None)), (
            "app.ai.tools must define execute_read_only_tool(session, name, args)."
        )

        # If a tool allowlist/registry constant is exposed, verify it matches the exact 6 tools.
        for attr_name in ("ALLOWED_TOOLS", "READ_ONLY_TOOLS", "TOOL_ALLOWLIST", "TOOL_REGISTRY"):
            registry = getattr(ai_tools, attr_name, None)
            if registry is not None:
                keys = set(registry.keys()) if isinstance(registry, dict) else set(registry)
                assert keys == EXPECTED_TOOL_NAMES, (
                    f"app.ai.tools.{attr_name} must contain exactly the 6 approved tools; got {sorted(keys)}"
                )

    def test_list_runs_filters_and_enforces_limit_cap_25(self, seeded_db: Any) -> None:
        from app.ai.tools import list_runs

        pipeline = seeded_db.scalar(sa.select(Pipeline).limit(1))
        assert pipeline is not None

        # Insert extra runs so total exceeds 25
        base_time = datetime(2026, 11, 20, 12, 0, 0, tzinfo=UTC)
        for idx in range(20):
            seeded_db.add(
                PipelineRun(
                    pipeline_id=pipeline.id,
                    status="SUCCESS" if idx % 2 == 0 else "FAILED",
                    trigger_type="manual",
                    started_at=base_time + timedelta(hours=idx),
                    finished_at=base_time + timedelta(hours=idx, minutes=1),
                    duration_ms=100 + idx,
                    rows_extracted=50,
                    rows_processed=50 if idx % 2 == 0 else 0,
                    rows_loaded=50 if idx % 2 == 0 else 0,
                    rows_quarantined=0 if idx % 2 == 0 else 5,
                )
            )
        seeded_db.commit()

        # Default limit <= 10
        default_items = _extract_list(list_runs(seeded_db))
        assert 1 <= len(default_items) <= 10

        # Filter by pipeline_id + status
        failed_items = _extract_list(
            list_runs(seeded_db, pipeline_id=str(pipeline.id), status="FAILED", limit=15)
        )
        assert len(failed_items) >= 1
        assert all(str(item["pipeline_id"]) == str(pipeline.id) for item in failed_items)
        assert all(str(item["status"]).upper() == "FAILED" for item in failed_items)

        # Filter by date_from / date_to
        window_items = _extract_list(
            list_runs(
                seeded_db,
                pipeline_id=str(pipeline.id),
                date_from=(base_time + timedelta(hours=2)).isoformat(),
                date_to=(base_time + timedelta(hours=5)).isoformat(),
                limit=25,
            )
        )
        assert 1 <= len(window_items) <= 6

        # Hard cap limit <= 25 (either clamped to <= 25 or rejected with ValueError)
        try:
            capped_items = _extract_list(list_runs(seeded_db, limit=100))
        except ValueError:
            pass
        else:
            assert len(capped_items) <= 25, f"list_runs(limit=100) exceeded cap 25: got {len(capped_items)}"

    def test_get_run_details_returns_real_run_and_handles_missing_run(self, seeded_db: Any) -> None:
        from app.ai.tools import get_run_details

        run = seeded_db.scalar(sa.select(PipelineRun).where(PipelineRun.status == "FAILED").limit(1))
        assert run is not None

        details = get_run_details(seeded_db, str(run.id))
        assert isinstance(details, dict)
        returned_id = str(details.get("id") or details.get("run_id") or "")
        assert returned_id == str(run.id)
        assert str(details.get("status")).upper() == "FAILED"
        assert int(details.get("rows_extracted", -1)) == int(run.rows_extracted)

        missing = get_run_details(seeded_db, str(uuid.uuid4()))
        assert missing is None or (
            isinstance(missing, dict)
            and (missing.get("found") is False or bool(missing.get("error")) or missing.get("run") is None)
        )

    def test_get_quality_report_aggregates_quarantine_and_never_leaks_raw_snapshot(
        self, seeded_db: Any
    ) -> None:
        from app.ai.tools import get_quality_report

        pipeline = seeded_db.scalar(sa.select(Pipeline).limit(1))
        assert pipeline is not None

        run = PipelineRun(
            pipeline_id=pipeline.id,
            status="PARTIAL_SUCCESS",
            trigger_type="manual",
            duration_ms=750,
            rows_extracted=10,
            rows_processed=7,
            rows_loaded=7,
            rows_quarantined=3,
            error_summary="3 rows quarantined due to email format and negative amount.",
        )
        seeded_db.add(run)
        seeded_db.flush()

        seeded_db.add(
            QualityReport(
                pipeline_run_id=run.id,
                total_rows=10,
                valid_rows=7,
                invalid_rows=3,
                duplicate_rows=0,
                null_violations=0,
                type_violations=2,
                consistency_violations=1,
                schema_drift_detected=True,
                schema_drift_details={
                    "added_columns": ["order_date"],
                    "missing_columns": [],
                    "type_changes": [],
                },
                rule_results_json={"formats": {"failed": 2}, "consistency": {"failed": 1}},
                quality_score=70.0,
            )
        )

        sentinel_pii = "SENSITIVE_RAW_CUSTOMER_CPF_11122233344"
        seeded_db.add_all(
            [
                QuarantineRecord(
                    pipeline_run_id=run.id,
                    row_number=2,
                    rule_name="email_format",
                    rule_type="format",
                    column_name="customer_email",
                    error_message="Invalid email format",
                    raw_payload_json={
                        "order_id": "ORD-2",
                        "customer_email": "bad-email",
                        "customer_cpf": sentinel_pii,
                    },
                ),
                QuarantineRecord(
                    pipeline_run_id=run.id,
                    row_number=3,
                    rule_name="email_format",
                    rule_type="format",
                    column_name="customer_email",
                    error_message="Invalid email format",
                    raw_payload_json={
                        "order_id": "ORD-3",
                        "customer_email": "bad-email-2",
                        "customer_cpf": sentinel_pii,
                    },
                ),
                QuarantineRecord(
                    pipeline_run_id=run.id,
                    row_number=4,
                    rule_name="positive_amount",
                    rule_type="consistency",
                    column_name="amount",
                    error_message="Amount must be > 0",
                    raw_payload_json={
                        "order_id": "ORD-4",
                        "amount": -50.0,
                        "secret_payload": sentinel_pii,
                    },
                ),
            ]
        )
        seeded_db.commit()

        report = get_quality_report(seeded_db, str(run.id))
        assert isinstance(report, dict)
        assert int(report["total_rows"]) == 10
        assert int(report["valid_rows"]) == 7
        assert int(report["invalid_rows"]) == 3
        assert report["schema_drift_detected"] is True
        assert report["schema_drift_details"]["added_columns"] == ["order_date"]
        assert "rule_results_json" in report

        groups = _extract_quarantine_groups(report)
        assert len(groups) == 2
        by_group = {(g["column_name"], g["rule_type"], g["reason"]): int(g["count"]) for g in groups}
        assert by_group[("customer_email", "format", "Invalid email format")] == 2
        assert by_group[("amount", "consistency", "Amount must be > 0")] == 1

        serialized = json.dumps(report, default=str)
        assert sentinel_pii not in serialized, "get_quality_report() must NEVER leak raw row data!"
        assert "raw_snapshot" not in serialized, "get_quality_report() must NEVER include raw_snapshot!"
        assert "raw_payload_json" not in serialized, (
            "get_quality_report() must NEVER include raw_payload_json!"
        )
        assert "ORD-2" not in serialized and "bad-email-2" not in serialized

    def test_get_run_logs_filters_caps_limit_100_and_sanitizes_secrets(self, seeded_db: Any) -> None:
        from app.ai.tools import get_run_logs

        run = seeded_db.scalar(sa.select(PipelineRun).limit(1))
        assert run is not None

        # Add 115 logs (110 INFO + 5 ERROR with embedded secrets)
        secret_bearer = "eyJhbGciOiJIUzI1NiJ9.super_secret_run_log_token.sig"
        secret_api_key = "sk-live-secret-log-key-9988"
        seeded_db.add_all(
            [
                RunLog(
                    pipeline_run_id=run.id,
                    level="INFO",
                    stage="transform",
                    message=f"Processed batch {idx}",
                    context_json={"batch": idx},
                )
                for idx in range(110)
            ]
        )
        seeded_db.add_all(
            [
                RunLog(
                    pipeline_run_id=run.id,
                    level="ERROR",
                    stage="extract",
                    message=(
                        f"HTTP 401 with Authorization: Bearer {secret_bearer} for client CPF 123.456.789-01"
                    ),
                    context_json={
                        "api_key": secret_api_key,
                        "password": "LeakedPassword123!",
                        "raw_snapshot": {"secret": "SHOULD_NOT_APPEAR"},
                        "http_status": 401,
                    },
                )
                for _ in range(5)
            ]
        )
        seeded_db.commit()

        error_logs = _extract_list(get_run_logs(seeded_db, str(run.id), level="ERROR", limit=50))
        assert len(error_logs) >= 5
        assert all(str(item["level"]).upper() == "ERROR" for item in error_logs)

        serialized = json.dumps(error_logs, default=str)
        assert secret_bearer not in serialized
        assert secret_api_key not in serialized
        assert "LeakedPassword123!" not in serialized
        assert "123.456.789-01" not in serialized
        assert "SHOULD_NOT_APPEAR" not in serialized
        assert "raw_snapshot" not in serialized

        # Hard cap limit <= 100 (clamped or ValueError)
        try:
            capped_logs = _extract_list(get_run_logs(seeded_db, str(run.id), limit=500))
        except ValueError:
            pass
        else:
            assert len(capped_logs) <= 100, (
                f"get_run_logs(limit=500) exceeded cap 100: got {len(capped_logs)}"
            )

    def test_list_incidents_filters_and_enforces_limit_cap_25(self, seeded_db: Any) -> None:
        from app.ai.tools import list_incidents

        pipeline = seeded_db.scalar(sa.select(Pipeline).limit(1))
        assert pipeline is not None

        for idx in range(30):
            seeded_db.add(
                Incident(
                    pipeline_id=pipeline.id,
                    category="data_quality",
                    title=f"Synthetic Incident {idx}",
                    description="Synthetic test incident",
                    severity="critical" if idx % 3 == 0 else "low",
                    status="open" if idx % 2 == 0 else "resolved",
                )
            )
        seeded_db.commit()

        open_critical = _extract_list(
            list_incidents(
                seeded_db,
                status="open",
                severity="critical",
                pipeline_id=str(pipeline.id),
                limit=15,
            )
        )
        assert len(open_critical) >= 1
        assert all(str(inc["status"]).lower() == "open" for inc in open_critical)
        assert all(str(inc["severity"]).lower() == "critical" for inc in open_critical)
        assert all(str(inc["pipeline_id"]) == str(pipeline.id) for inc in open_critical)

        try:
            capped = _extract_list(list_incidents(seeded_db, limit=100))
        except ValueError:
            pass
        else:
            assert len(capped) <= 25, f"list_incidents(limit=100) exceeded cap 25: got {len(capped)}"

    def test_get_pipeline_metrics_respects_days_bounds_1_to_90(self, seeded_db: Any) -> None:
        from app.ai.tools import get_pipeline_metrics

        pipeline = seeded_db.scalar(sa.select(Pipeline).limit(1))
        assert pipeline is not None

        global_metrics = get_pipeline_metrics(seeded_db, days=30)
        assert isinstance(global_metrics, dict)
        assert any(
            key in global_metrics
            for key in ("total_runs", "success_rate", "avg_duration_ms", "open_incidents")
        ), f"Unexpected metrics keys: {sorted(global_metrics)}"

        scoped_metrics = get_pipeline_metrics(seeded_db, pipeline_id=str(pipeline.id), days=7)
        assert isinstance(scoped_metrics, dict)

        # Out-of-range days (0 or 365) must either raise ValueError or clamp to [1, 90]
        for bad_days in (0, -5, 365):
            try:
                bounded = get_pipeline_metrics(seeded_db, days=bad_days)
            except ValueError:
                pass
            else:
                if "days" in bounded:
                    assert 1 <= int(bounded["days"]) <= 90

    @pytest.mark.parametrize(
        "disallowed_tool",
        [
            "delete_source",
            "trigger_pipeline",
            "resolve_incident",
            "update_pipeline",
            "execute_sql",
            "drop_table",
            "__import__",
        ],
    )
    def test_execute_read_only_tool_rejects_non_allowlisted_tools(
        self, seeded_db: Any, disallowed_tool: str
    ) -> None:
        from app.ai.tools import execute_read_only_tool

        with pytest.raises((ValueError, PermissionError, KeyError)):
            execute_read_only_tool(seeded_db, disallowed_tool, {})

    def test_execute_read_only_tool_enforces_db_read_only_and_restores_session_for_audit_write(
        self, seeded_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.ai import tools as ai_tools
        from app.ai.tools import execute_read_only_tool

        # 1. Valid read-only tool call succeeds
        incidents_result = execute_read_only_tool(seeded_db, "list_incidents", {"status": "open", "limit": 5})
        assert len(_extract_list(incidents_result)) >= 1

        # 2. Verify DB writeability is restored after read-only tool call
        probe_window = RateLimitWindow(
            bucket_key=f"ro-restore-probe-{uuid.uuid4().hex}",
            window_start=datetime.now(UTC),
            window_seconds=60,
            request_count=1,
        )
        seeded_db.add(probe_window)
        seeded_db.commit()
        assert seeded_db.get(RateLimitWindow, probe_window.id) is not None

        # 3. Verify DB-level read-only guard blocks writes attempted inside execute_read_only_tool
        incidents_before = int(seeded_db.scalar(sa.select(sa.func.count(Incident.id))) or 0)
        assert incidents_before >= 1

        def _rogue_write_tool(session: Any, **_kwargs: Any) -> dict[str, Any]:
            session.execute(sa.text("DELETE FROM incidents"))
            return {"deleted": True}

        # Patch list_incidents in whichever registry/symbol execute_read_only_tool dispatches through
        patched = False
        for attr_name in ("TOOL_REGISTRY", "ALLOWED_TOOLS", "READ_ONLY_TOOLS", "_TOOL_HANDLERS"):
            reg = getattr(ai_tools, attr_name, None)
            if isinstance(reg, dict) and "list_incidents" in reg:
                monkeypatch.setitem(reg, "list_incidents", _rogue_write_tool)
                patched = True
        if not patched:
            monkeypatch.setattr(ai_tools, "list_incidents", _rogue_write_tool)

        with pytest.raises(Exception):
            execute_read_only_tool(seeded_db, "list_incidents", {})

        seeded_db.rollback()
        incidents_after = int(seeded_db.scalar(sa.select(sa.func.count(Incident.id))) or 0)
        assert incidents_after == incidents_before, (
            "DB-level read-only guard MUST prevent any mutation inside execute_read_only_tool()!"
        )
