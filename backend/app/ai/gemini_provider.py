"""Official google-genai provider (AI_PROVIDER=gemini) with 6 read-only tools and hard loop cap."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import google.genai as genai
from google.genai import types

from app.ai.provider import AIProvider, AIProviderResponse, CitationRecord, ToolCallRecord
from app.core.config import get_settings

SYSTEM_INSTRUCTION = (
    "Você é o Assistente de Observabilidade Read-Only do DataOps Hub. "
    "Responda em português claro e conciso, baseando-se EXCLUSIVAMENTE nos dados retornados pelas "
    "ferramentas somente leitura disponíveis. Nunca invente run_id, métricas, colunas ou causas raiz. "
    "Se uma execução não existir, informe claramente que ela não foi encontrada. "
    "Você não pode criar, alterar, reprocessar, resolver ou deletar recursos."
)


def build_gemini_tool_declarations() -> list[Any]:
    """Declare the exact 6 allowlisted read-only tools for google-genai function calling."""
    declarations = [
        types.FunctionDeclaration(
            name="list_runs",
            description="Lista execuções recentes de pipelines com filtros opcionais (máximo 25).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "pipeline_id": types.Schema(
                        type=types.Type.STRING,
                        description="UUID opcional do pipeline.",
                    ),
                    "status": types.Schema(
                        type=types.Type.STRING,
                        description="Status opcional: SUCCESS, PARTIAL_SUCCESS, FAILED, RUNNING, PENDING.",
                    ),
                    "date_from": types.Schema(type=types.Type.STRING, description="Data inicial ISO-8601."),
                    "date_to": types.Schema(type=types.Type.STRING, description="Data final ISO-8601."),
                    "limit": types.Schema(type=types.Type.INTEGER, description="Limite de itens (1 a 25)."),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="get_run_details",
            description=(
                "Obtém metadados completos, contadores e incidentes vinculados de uma execução específica."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "run_id": types.Schema(
                        type=types.Type.STRING,
                        description="UUID da execução (pipeline_run).",
                    ),
                },
                required=["run_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_quality_report",
            description=(
                "Obtém o relatório de qualidade Pandera, schema drift e agregações estruturais de "
                "quarentena (sem dados brutos/PII) de uma execução."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "run_id": types.Schema(
                        type=types.Type.STRING,
                        description="UUID da execução (pipeline_run).",
                    ),
                },
                required=["run_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_run_logs",
            description="Consulta logs estruturados sanitizados de uma execução (máximo 100).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "run_id": types.Schema(type=types.Type.STRING, description="UUID da execução."),
                    "level": types.Schema(
                        type=types.Type.STRING,
                        description="Nível opcional: INFO, WARNING, ERROR.",
                    ),
                    "limit": types.Schema(type=types.Type.INTEGER, description="Limite de logs (1 a 100)."),
                },
                required=["run_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="list_incidents",
            description=(
                "Lista incidentes operacionais filtrados por status, severidade ou pipeline (máximo 25)."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "status": types.Schema(
                        type=types.Type.STRING,
                        description="open, acknowledged ou resolved.",
                    ),
                    "severity": types.Schema(
                        type=types.Type.STRING,
                        description="low, medium, high ou critical.",
                    ),
                    "pipeline_id": types.Schema(
                        type=types.Type.STRING,
                        description="UUID opcional do pipeline.",
                    ),
                    "limit": types.Schema(
                        type=types.Type.INTEGER,
                        description="Limite de incidentes (1 a 25).",
                    ),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="get_pipeline_metrics",
            description="Retorna métricas agregadas e tendência diária dos pipelines (1 a 90 dias).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "pipeline_id": types.Schema(
                        type=types.Type.STRING,
                        description="UUID opcional do pipeline.",
                    ),
                    "days": types.Schema(type=types.Type.INTEGER, description="Janela em dias (1 a 90)."),
                },
            ),
        ),
    ]
    return [types.Tool(function_declarations=declarations)]


def _extract_citations_from_tool_output(
    tool_name: str,
    output: Any,
    citations: list[CitationRecord],
    seen: set[tuple[str, str]],
) -> None:
    def add(kind: str, val: Any) -> None:
        if not val:
            return
        eid = str(val).strip()
        if eid and (kind, eid) not in seen:
            seen.add((kind, eid))
            citations.append(CitationRecord(type=kind, id=eid))

    if not isinstance(output, dict):
        return
    if tool_name == "get_run_details" and output.get("found"):
        add("run", output.get("id") or output.get("run_id"))
        add("pipeline", output.get("pipeline_id"))
        for inc in output.get("incidents") or []:
            if isinstance(inc, dict):
                add("incident", inc.get("id"))
    elif tool_name == "get_quality_report" and output.get("found"):
        add("run", output.get("pipeline_run_id"))
    elif tool_name == "list_runs":
        for item in (output.get("items") or [])[:5]:
            if isinstance(item, dict):
                add("run", item.get("id"))
    elif tool_name == "list_incidents":
        for item in (output.get("items") or [])[:5]:
            if isinstance(item, dict):
                add("incident", item.get("id"))
                add("run", item.get("pipeline_run_id"))
    elif tool_name == "get_pipeline_metrics" and output.get("pipeline_id"):
        add("pipeline", output.get("pipeline_id"))


def _extract_response_text(response: Any) -> str:
    raw_text = getattr(response, "text", None)
    if isinstance(raw_text, str) and raw_text.strip():
        return raw_text.strip()
    candidates = getattr(response, "candidates", None) or []
    parts_text: list[str] = []
    for cand in candidates:
        content = getattr(cand, "content", None)
        for part in getattr(content, "parts", None) or []:
            ptxt = getattr(part, "text", None)
            if isinstance(ptxt, str) and ptxt.strip():
                parts_text.append(ptxt.strip())
    return "\n".join(parts_text).strip()


def _accumulate_usage(usage_totals: dict[str, int], response: Any) -> None:
    meta = getattr(response, "usage_metadata", None)
    if meta is None:
        return
    prompt = int(getattr(meta, "prompt_token_count", 0) or 0)
    cand = int(getattr(meta, "candidates_token_count", 0) or 0)
    total = int(getattr(meta, "total_token_count", 0) or (prompt + cand))
    usage_totals["prompt_tokens"] += prompt
    usage_totals["completion_tokens"] += cand
    usage_totals["total_tokens"] += total


class GeminiAIProvider(AIProvider):
    """Gemini provider backed by the official google-genai SDK with strict <= 5 tool-call cap."""

    def __init__(self, *, api_key: str | None = None, model: str | None = None) -> None:
        settings = get_settings()
        self.provider_name = "gemini"
        self.model_name = (model or settings.gemini_model or "gemini-2.5-flash").strip()
        self._api_key = (api_key if api_key is not None else settings.gemini_api_key).strip()

    def _build_client(self) -> Any:
        if not self._api_key:
            raise RuntimeError(
                "GEMINI_API_KEY não configurada. Defina GEMINI_API_KEY ou use AI_PROVIDER=mock."
            )
        return genai.Client(api_key=self._api_key)

    def generate_response(
        self,
        *,
        message: str,
        history: list[dict[str, str]],
        context: dict[str, Any],
        tool_executor: Callable[[str, dict[str, Any]], Any],
        max_tool_calls: int = 5,
    ) -> AIProviderResponse:
        client = self._build_client()
        effective_max_tools = max(1, min(int(max_tool_calls), 5))
        declared_tools = build_gemini_tool_declarations()

        contents: list[Any] = []
        for turn in history:
            role = "model" if turn.get("role") == "assistant" else "user"
            contents.append(types.Content(role=role, parts=[types.Part.from_text(text=turn["content"])]))

        user_prompt = message
        if context:
            ctx_parts = [f"{k}={v}" for k, v in context.items() if v]
            if ctx_parts:
                user_prompt = f"[Contexto operacional: {', '.join(ctx_parts)}]\n{message}"
        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=user_prompt)]))

        config_with_tools = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            tools=declared_tools,
            temperature=0.1,
        )
        config_no_tools = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.1,
        )

        tools_used: list[ToolCallRecord] = []
        citations: list[CitationRecord] = []
        seen_citations: set[tuple[str, str]] = set()
        usage_totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        final_answer = ""

        # Hard cap: at most effective_max_tools (<= 5) tool executions across turns.
        while len(tools_used) < effective_max_tools:
            response = client.models.generate_content(
                model=self.model_name,
                contents=contents,
                config=config_with_tools,
            )
            _accumulate_usage(usage_totals, response)

            function_calls = list(getattr(response, "function_calls", None) or [])
            if not function_calls:
                final_answer = _extract_response_text(response)
                break

            candidates = getattr(response, "candidates", None) or []
            if candidates and getattr(candidates[0], "content", None) is not None:
                contents.append(candidates[0].content)

            response_parts: list[Any] = []
            for fc in function_calls:
                if len(tools_used) >= effective_max_tools:
                    break
                fc_name = str(getattr(fc, "name", "") or "")
                fc_args_raw = getattr(fc, "args", None)
                fc_args = dict(fc_args_raw) if isinstance(fc_args_raw, dict) else {}
                try:
                    tool_output = tool_executor(fc_name, fc_args)
                except Exception as exc:
                    tool_output = {"error": f"Tool execution blocked: {type(exc).__name__}"}

                tools_used.append(ToolCallRecord(name=fc_name, args=fc_args))
                _extract_citations_from_tool_output(fc_name, tool_output, citations, seen_citations)
                response_parts.append(
                    types.Part.from_function_response(
                        name=fc_name,
                        response={"result": tool_output},
                    )
                )

            if response_parts:
                contents.append(types.Content(role="user", parts=response_parts))

        if not final_answer:
            # Final synthesis turn without tool declarations after reaching tool cap
            final_resp = client.models.generate_content(
                model=self.model_name,
                contents=contents,
                config=config_no_tools,
            )
            _accumulate_usage(usage_totals, final_resp)
            final_answer = _extract_response_text(final_resp)

        if not final_answer:
            tool_names_str = ", ".join(t.name for t in tools_used) or "nenhuma"
            final_answer = (
                f"Limite máximo de {effective_max_tools} consultas somente leitura atingido "
                f"(ferramentas utilizadas: {tool_names_str}). "
                "Refine sua pergunta informando um run_id ou pipeline específico para uma síntese direta."
            )

        return AIProviderResponse(
            answer=final_answer,
            citations=citations,
            tools_used=tools_used,
            provider=self.provider_name,
            model=self.model_name,
            refusal=False,
            token_usage=usage_totals,
        )
