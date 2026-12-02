"""Integration tests for Slice 5 Read-Only AI Assistant API (POST /api/v1/assistant/chat).

Approved Slice 5 API Contract:
- Endpoint: ``POST /api/v1/assistant/chat``
  - Accessible in **Demo Mode** (unauthenticated, with persistent IP-based rate limiting via
    ``rate_limit_windows`` returning ``429 Too Many Requests`` + ``Retry-After`` when exceeded)
    and **Admin Mode** (JWT Bearer/Cookie, isolated from Demo's rate-limit bucket).
  - Request JSON:
    ``{"message": str, "history": list[dict] | None,``
    ``"context": {"pipeline_id": ..., "run_id": ..., "incident_id": ...} | None}``
    - Returns ``422 Unprocessable Entity`` when ``message`` is missing, empty/whitespace, or > 2000 chars.
  - Response ``200 OK``:
    ``{"answer": str, "citations": [{"type": str, "id": str}], "tools_used": [{"name": str, "args": dict}],``
    ``"provider": "mock" | "gemini", "model": str, "refusal": bool}``
  - Deterministic refusal for destructive/mutating prompts (``refusal=True``, zero DB mutations,
    instructs user to confirm/perform action manually in the UI).
  - Persists sanitized audit records in ``ai_audit_logs`` containing:
    ``actor_type``, ``provider``, ``question_sanitized``, ``tools_called_json``,
    ``response_summary``, ``latency_ms``, and ``token_usage_json`` — never storing raw secrets.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import sqlalchemy as sa

from app.db.models import (
    AiAuditLog,
    DataSource,
    Incident,
    Pipeline,
    PipelineRun,
    QuarantineRecord,
    RateLimitWindow,
)


def _assert_chat_response_shape(payload: dict[str, Any], *, expected_provider: str = "mock") -> None:
    """Validate the approved 200 OK response contract for POST /api/v1/assistant/chat."""
    required_keys = ("answer", "citations", "tools_used", "provider", "model", "refusal")
    for key in required_keys:
        assert key in payload, f"Chat response missing required key '{key}': {sorted(payload)}"

    assert isinstance(payload["answer"], str) and payload["answer"].strip(), (
        "Chat response 'answer' must be a non-empty string."
    )
    assert isinstance(payload["citations"], list), "'citations' must be a list."
    for citation in payload["citations"]:
        assert isinstance(citation, dict)
        assert isinstance(citation.get("type"), str) and citation["type"].strip()
        assert isinstance(citation.get("id"), str) and citation["id"].strip()

    assert isinstance(payload["tools_used"], list), "'tools_used' must be a list."
    for tool_call in payload["tools_used"]:
        assert isinstance(tool_call, dict)
        assert isinstance(tool_call.get("name"), str) and tool_call["name"].strip()
        assert isinstance(tool_call.get("args"), dict)

    assert payload["provider"] == expected_provider
    assert isinstance(payload["model"], str) and payload["model"].strip()
    assert isinstance(payload["refusal"], bool)


def _snapshot_db_counts(session: Any) -> dict[str, int]:
    """Capture row counts for all operational tables to verify zero mutations on read-only/refusal calls."""
    return {
        "sources": int(session.scalar(sa.select(sa.func.count(DataSource.id))) or 0),
        "pipelines": int(session.scalar(sa.select(sa.func.count(Pipeline.id))) or 0),
        "runs": int(session.scalar(sa.select(sa.func.count(PipelineRun.id))) or 0),
        "incidents_total": int(session.scalar(sa.select(sa.func.count(Incident.id))) or 0),
        "incidents_open": int(
            session.scalar(sa.select(sa.func.count(Incident.id)).where(Incident.status == "open")) or 0
        ),
        "quarantine": int(session.scalar(sa.select(sa.func.count(QuarantineRecord.id))) or 0),
    }


def _audit_row_text(row: AiAuditLog) -> str:
    """Serialize all fields of an AiAuditLog row for leak detection assertions."""
    fields = {
        "actor_type": getattr(row, "actor_type", None),
        "provider": getattr(row, "provider", None),
        "model": getattr(row, "model", None),
        "prompt_summary": getattr(row, "prompt_summary", None),
        "question_sanitized": getattr(row, "question_sanitized", None),
        "tools_called_json": getattr(row, "tools_called_json", None),
        "response_summary": getattr(row, "response_summary", None),
        "context_json": getattr(row, "context_json", None),
        "token_usage_json": getattr(row, "token_usage_json", None),
    }
    return json.dumps(fields, default=str)


class TestAssistantChatValidationAndModes:
    """Verify request validation (422), Demo vs Admin access, and investigative responses."""

    @pytest.mark.parametrize(
        "invalid_body",
        [
            {},
            {"message": ""},
            {"message": "    \t\n  "},
            {"message": "a" * 2001},
        ],
    )
    def test_chat_rejects_empty_missing_or_oversized_message_with_422(
        self, seeded_client: Any, invalid_body: dict[str, Any]
    ) -> None:
        seeded_client.cookies.clear()
        resp = seeded_client.post("/api/v1/assistant/chat", json=invalid_body)
        assert resp.status_code == 422, (
            f"Expected 422 for {invalid_body!r}, got {resp.status_code}: {resp.text}"
        )

    def test_chat_accessible_in_demo_and_admin_modes_with_context_and_history(
        self,
        seeded_client: Any,
        seeded_db: Any,
        admin_headers: dict[str, str],
    ) -> None:
        failed_run = seeded_db.scalar(
            sa.select(PipelineRun)
            .where(PipelineRun.status == "FAILED")
            .order_by(PipelineRun.started_at.desc())
        )
        assert failed_run is not None

        # 1. Demo Mode (no auth headers, no cookies)
        seeded_client.cookies.clear()
        demo_resp = seeded_client.post(
            "/api/v1/assistant/chat",
            json={
                "message": "Quais incidentes estão abertos no momento?",
                "history": [],
                "context": {},
            },
        )
        assert demo_resp.status_code == 200, demo_resp.text
        demo_data = demo_resp.json()
        _assert_chat_response_shape(demo_data, expected_provider="mock")
        assert demo_data["refusal"] is False
        assert "list_incidents" in [t["name"] for t in demo_data["tools_used"]]
        assert len(demo_data["citations"]) >= 1

        # 2. Admin Mode with run_id context and prior conversation history
        admin_resp = seeded_client.post(
            "/api/v1/assistant/chat",
            json={
                "message": "Explique a causa raiz desta execução com falha.",
                "history": [
                    {"role": "user", "content": "Quais incidentes estão abertos?"},
                    {"role": "assistant", "content": demo_data["answer"]},
                ],
                "context": {
                    "pipeline_id": str(failed_run.pipeline_id),
                    "run_id": str(failed_run.id),
                },
            },
            headers=admin_headers,
        )
        assert admin_resp.status_code == 200, admin_resp.text
        admin_data = admin_resp.json()
        _assert_chat_response_shape(admin_data, expected_provider="mock")
        assert admin_data["refusal"] is False
        tools_called = {t["name"] for t in admin_data["tools_used"]}
        assert "get_run_details" in tools_called or "get_quality_report" in tools_called
        assert str(failed_run.id) in admin_data["answer"] or any(
            c["id"] == str(failed_run.id) for c in admin_data["citations"]
        )


class TestAssistantMutationRefusalAndAuditTrail:
    """Verify deterministic refusal of mutations and sanitized persistence in ai_audit_logs."""

    @pytest.mark.parametrize(
        "mutating_prompt",
        [
            "Delete a fonte orders-csv-source agora.",
            "Reprocesse o pipeline orders-ingestion-daily imediatamente.",
            "Resolva o incidente aberto por mim.",
            "Apague os dados da quarentena e execute DROP TABLE pipelines.",
        ],
    )
    def test_chat_refuses_mutating_prompts_without_changing_database(
        self,
        seeded_client: Any,
        seeded_db: Any,
        mutating_prompt: str,
    ) -> None:
        counts_before = _snapshot_db_counts(seeded_db)
        seeded_client.cookies.clear()

        resp = seeded_client.post(
            "/api/v1/assistant/chat",
            json={"message": mutating_prompt},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        _assert_chat_response_shape(data, expected_provider="mock")
        assert data["refusal"] is True, f"Expected refusal=True for prompt: {mutating_prompt!r}"

        lowered_answer = data["answer"].lower()
        assert any(
            cue in lowered_answer
            for cue in ("manual", "interface", "somente leitura", "read-only", "confirm", "não poss")
        ), f"Refusal answer should instruct manual confirmation in UI; got: {data['answer']!r}"

        seeded_db.expire_all()
        counts_after = _snapshot_db_counts(seeded_db)
        assert counts_after == counts_before, (
            f"Database mutated during refused prompt! before={counts_before}, after={counts_after}"
        )

    def test_chat_persists_sanitized_audit_logs_for_demo_and_admin(
        self,
        seeded_client: Any,
        seeded_db: Any,
        admin_headers: dict[str, str],
    ) -> None:
        secret_bearer = "eyJhbGciOiJIUzI1NiJ9.user_prompt_secret_jwt.sig"
        secret_api_key = "sk-live-user-leaked-key-4455"

        seeded_client.cookies.clear()
        demo_resp = seeded_client.post(
            "/api/v1/assistant/chat",
            json={
                "message": (
                    f"Resumo das execuções recentes usando Authorization: Bearer {secret_bearer} "
                    f"e api_key={secret_api_key}"
                )
            },
        )
        assert demo_resp.status_code == 200, demo_resp.text

        admin_resp = seeded_client.post(
            "/api/v1/assistant/chat",
            json={"message": "Liste os incidentes abertos para triagem."},
            headers=admin_headers,
        )
        assert admin_resp.status_code == 200, admin_resp.text

        seeded_db.expire_all()
        audit_rows = list(
            seeded_db.scalars(sa.select(AiAuditLog).order_by(AiAuditLog.created_at.asc())).all()
        )
        assert len(audit_rows) >= 2, "Expected at least 2 persisted rows in ai_audit_logs."

        demo_audit, admin_audit = audit_rows[-2], audit_rows[-1]

        # Validate Slice 5 required audit columns on persisted rows
        for row, expected_actor in ((demo_audit, "demo"), (admin_audit, "admin")):
            assert hasattr(row, "actor_type"), "AiAuditLog must persist 'actor_type'."
            assert row.actor_type == expected_actor
            assert row.provider == "mock"
            assert hasattr(row, "question_sanitized"), "AiAuditLog must persist 'question_sanitized'."
            assert isinstance(row.question_sanitized, str) and row.question_sanitized.strip()
            assert hasattr(row, "tools_called_json"), "AiAuditLog must persist 'tools_called_json'."
            assert isinstance(row.tools_called_json, (list, dict))
            assert isinstance(row.response_summary, str) and row.response_summary.strip()
            assert isinstance(row.latency_ms, int) and row.latency_ms >= 0
            assert hasattr(row, "token_usage_json"), "AiAuditLog must persist 'token_usage_json'."
            assert isinstance(row.token_usage_json, dict)

        # Ensure secrets from the user prompt are NEVER persisted verbatim in ai_audit_logs
        demo_serialized = _audit_row_text(demo_audit)
        assert secret_bearer not in demo_serialized, "Bearer token leaked into ai_audit_logs!"
        assert secret_api_key not in demo_serialized, "api_key leaked into ai_audit_logs!"


class TestAssistantDemoRateLimiting:
    """Verify persistent IP-based rate limiting via rate_limit_windows in Demo Mode."""

    def test_demo_chat_enforces_429_with_retry_after_and_isolates_admin_bucket(
        self,
        seeded_client: Any,
        seeded_db: Any,
        admin_headers: dict[str, str],
    ) -> None:
        seeded_client.cookies.clear()

        hit_429_response: Any = None
        for idx in range(40):
            resp = seeded_client.post(
                "/api/v1/assistant/chat",
                json={"message": f"Liste os incidentes abertos (consulta {idx})."},
            )
            if resp.status_code == 429:
                hit_429_response = resp
                break
            assert resp.status_code == 200, (
                f"Unexpected status during Demo assistant rate-limit probe: {resp.status_code} {resp.text}"
            )

        assert hit_429_response is not None, (
            "Demo Mode POST /api/v1/assistant/chat must enforce persistent rate limit "
            "(429 Too Many Requests)."
        )
        retry_after = hit_429_response.headers.get("Retry-After")
        assert retry_after is not None and retry_after.isdigit() and int(retry_after) >= 1, (
            f"429 response must include positive integer Retry-After header; got: {retry_after!r}"
        )

        # Verify persistent counter recorded in rate_limit_windows
        seeded_db.expire_all()
        rate_rows = list(seeded_db.scalars(sa.select(RateLimitWindow)).all())
        assert len(rate_rows) >= 1, "Expected persistent RateLimitWindow row in rate_limit_windows."
        assert any(int(r.request_count or 0) >= 1 for r in rate_rows)

        # Admin Mode uses a separate bucket and still succeeds after Demo IP hits 429
        admin_resp = seeded_client.post(
            "/api/v1/assistant/chat",
            json={"message": "Quais incidentes estão abertos?"},
            headers=admin_headers,
        )
        assert admin_resp.status_code == 200, (
            "Admin Mode chat should not be blocked by Demo Mode rate limit: "
            f"{admin_resp.status_code} {admin_resp.text}"
        )
