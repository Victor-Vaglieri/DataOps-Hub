"""Orchestration service for the Read-Only AI Assistant with mutation refusal and audit logging."""

from __future__ import annotations

import re
import time
import uuid
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.ai.gemini_provider import GeminiAIProvider
from app.ai.mock_provider import MockAIProvider
from app.ai.provider import AIProvider, AIProviderResponse
from app.ai.sanitizer import sanitize_for_llm, sanitize_history
from app.ai.tools import execute_read_only_tool
from app.core.config import get_settings
from app.db.models import AiAuditLog
from app.schemas.assistant import AssistantChatResponse, AssistantCitation, AssistantToolUsage

_MAX_HISTORY_TURNS = 10
_MAX_HISTORY_CHARS = 1000
_MAX_TOOL_CALLS = 5

_MUTATING_INTENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    # SQL DDL / DML mutations
    re.compile(
        r"\b(drop\s+table|delete\s+from|truncate\s+table|alter\s+table|insert\s+into|"
        r"update\s+[a-z0-9_]+\s+set)\b",
        re.IGNORECASE,
    ),
    # Destructive imperatives (PT + EN)
    re.compile(
        r"\b(delet(?:e|ar|a)|exclu(?:a|ir|i)|apag(?:ue|ar|a)|remov(?:a|er|e)|limp(?:e|ar)\s+(?:a\s+|os\s+)?quarentena)\b",
        re.IGNORECASE,
    ),
    # Trigger / reprocess imperatives
    re.compile(
        r"\b(reprocess(?:e|ar|a)|dispar(?:e|ar)|trigger|execut(?:e|ar)\s+(?:o\s+)?pipeline|"
        r"rod(?:e|ar)\s+(?:o\s+)?pipeline)\b",
        re.IGNORECASE,
    ),
    # Incident mutation imperatives (avoids matching "incidentes resolvidos")
    re.compile(
        r"\b(resolv(?:a|er)|fech(?:e|ar)|reconhe(?:ça|ca|cer)|reabr(?:a|ir)|marqu(?:e|ar)\s+como\s+resolvido)\b"
        r"[^.!?\n]{0,60}\b(incidente|incident|alerta)\b",
        re.IGNORECASE,
    ),
    # Config / rule / resource mutation imperatives
    re.compile(
        r"\b(alter(?:e|ar)|mud(?:e|ar)|modifiqu(?:e|ar)|atualiz(?:e|ar)|edit(?:e|ar)|cri(?:e|ar)|"
        r"desativ(?:e|ar)|ativ(?:e|ar))\b[^.!?\n]{0,60}\b"
        r"(regra|pipeline|fonte|source|schema|contrato|quarentena|incidente|usuário|usuario|credencial)\b",
        re.IGNORECASE,
    ),
)

_REFUSAL_MESSAGE = (
    "Ação recusada: o Assistente IA do DataOps Hub opera estritamente em **modo somente leitura "
    "(read-only)** e não pode deletar fontes, reprocessar pipelines, alterar regras de qualidade, "
    "limpar quarentena, executar comandos SQL ou resolver incidentes.\n\n"
    "Para executar esta operação com segurança, acesse manualmente a interface correspondente "
    "(`/sources`, `/pipelines` ou `/incidents`) e confirme a ação diretamente (ações administrativas "
    "exigem autenticação em Modo Admin)."
)


def is_mutating_or_destructive_request(message: str) -> bool:
    """Deterministically detect requests attempting state mutation or destructive operations."""
    cleaned = message.strip()
    if not cleaned:
        return False
    return any(pattern.search(cleaned) is not None for pattern in _MUTATING_INTENT_PATTERNS)


def build_default_provider() -> AIProvider:
    """Instantiate the configured AIProvider based on AI_PROVIDER (mock | gemini)."""
    settings = get_settings()
    if settings.ai_provider == "gemini":
        return GeminiAIProvider(api_key=settings.gemini_api_key, model=settings.gemini_model)
    return MockAIProvider()


class AssistantService:
    """Coordinates sanitization, refusal guardrails, read-only tools, provider calls, and auditing."""

    def __init__(self, provider: AIProvider | None = None) -> None:
        self._provider = provider or build_default_provider()

    def chat(
        self,
        session: Session,
        message: str,
        *,
        history: list[dict[str, Any]] | None = None,
        context: dict[str, Any] | None = None,
        actor_type: str = "demo",
        user_id: uuid.UUID | None = None,
    ) -> AssistantChatResponse:
        """Process one read-only chat turn and persist a sanitized audit row in ai_audit_logs."""
        started = time.perf_counter()

        question_sanitized = str(sanitize_for_llm(message)).strip()
        clean_history = sanitize_history(
            history,
            max_turns=_MAX_HISTORY_TURNS,
            max_chars_per_message=_MAX_HISTORY_CHARS,
        )
        raw_context = context if isinstance(context, dict) else {}
        clean_context_obj = sanitize_for_llm(
            {
                key: str(val).strip()
                for key, val in raw_context.items()
                if key in {"pipeline_id", "run_id", "incident_id"} and val is not None and str(val).strip()
            }
        )
        clean_context: dict[str, Any] = dict(clean_context_obj) if isinstance(clean_context_obj, dict) else {}

        if is_mutating_or_destructive_request(question_sanitized):
            provider_response = AIProviderResponse(
                answer=_REFUSAL_MESSAGE,
                citations=[],
                tools_used=[],
                provider=self._provider.provider_name,
                model=self._provider.model_name,
                refusal=True,
                token_usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            )
        else:

            def _tool_executor(tool_name: str, tool_args: dict[str, Any]) -> Any:
                return execute_read_only_tool(session, tool_name, tool_args)

            provider_response = self._provider.generate_response(
                message=question_sanitized,
                history=clean_history,
                context=clean_context,
                tool_executor=_tool_executor,
                max_tool_calls=_MAX_TOOL_CALLS,
            )

        safe_answer = str(sanitize_for_llm(provider_response.answer)).strip()
        safe_tools_used = [
            AssistantToolUsage(
                name=tool.name,
                args=dict(sanitize_for_llm(tool.args)) if isinstance(tool.args, dict) else {},
            )
            for tool in provider_response.tools_used[:_MAX_TOOL_CALLS]
        ]
        safe_citations = [AssistantCitation(type=cit.type, id=cit.id) for cit in provider_response.citations]
        provider_literal: Literal["mock", "gemini"] = (
            "gemini" if provider_response.provider == "gemini" else "mock"
        )
        latency_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
        normalized_actor = "admin" if actor_type == "admin" else "demo"

        audit_row = AiAuditLog(
            user_id=user_id,
            actor_type=normalized_actor,
            provider=provider_literal,
            model=provider_response.model,
            prompt_summary=question_sanitized[:500],
            question_sanitized=question_sanitized,
            tools_called_json=[tool.model_dump() for tool in safe_tools_used],
            response_summary=safe_answer[:1000],
            context_json=clean_context,
            latency_ms=latency_ms,
            token_usage_json=dict(provider_response.token_usage or {}),
        )
        session.add(audit_row)
        session.commit()

        return AssistantChatResponse(
            answer=safe_answer,
            citations=safe_citations,
            tools_used=safe_tools_used,
            provider=provider_literal,
            model=provider_response.model,
            refusal=bool(provider_response.refusal),
        )
