"""Deterministic offline AI provider (AI_PROVIDER=mock) grounded strictly in real tool outputs."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from app.ai.provider import AIProvider, AIProviderResponse, CitationRecord, ToolCallRecord

_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_DAYS_RE = re.compile(r"\b(\d{1,2})\s*(?:dias|days|d)\b", re.IGNORECASE)

_INCIDENT_KEYWORDS = (
    "incidente",
    "incident",
    "alerta",
    "severidade",
    "severity",
    "triagem",
    "crític",
    "critic",
    "abert",
)
_METRICS_KEYWORDS = (
    "métrica",
    "metrica",
    "metric",
    "taxa",
    "tendência",
    "tendencia",
    "trend",
    "resumo",
    "últimos",
    "ultimos",
    "dias",
    "days",
    "saúde",
    "saude",
    "performance",
    "duração",
    "duracao",
    "overview",
)
_RUN_DIAGNOSIS_KEYWORDS = (
    "causa raiz",
    "root cause",
    "falha",
    "falhou",
    "erro",
    "quarentena",
    "quarantine",
    "qualidade",
    "quality",
    "drift",
    "log",
    "execução",
    "execucao",
    "run",
)


def _add_citation(
    citations: list[CitationRecord], seen: set[tuple[str, str]], kind: str, entity_id: Any
) -> None:
    if not entity_id:
        return
    eid = str(entity_id).strip()
    if not eid:
        return
    key = (kind, eid)
    if key not in seen:
        seen.add(key)
        citations.append(CitationRecord(type=kind, id=eid))


def _estimate_tokens(prompt_text: str, answer_text: str) -> dict[str, int]:
    prompt_tokens = max(1, len(prompt_text.split()) * 2)
    completion_tokens = max(1, len(answer_text.split()) * 2)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


class MockAIProvider(AIProvider):
    """Deterministic offline provider executing real read-only tools without external network calls."""

    def __init__(self, model: str = "mock-deterministic-v1") -> None:
        self.provider_name = "mock"
        self.model_name = model

    def generate_response(
        self,
        *,
        message: str,
        history: list[dict[str, str]],
        context: dict[str, Any],
        tool_executor: Callable[[str, dict[str, Any]], Any],
        max_tool_calls: int = 5,
    ) -> AIProviderResponse:
        lowered = message.lower()
        effective_cap = max(1, min(int(max_tool_calls), 5))

        tools_used: list[ToolCallRecord] = []
        citations: list[CitationRecord] = []
        seen_citations: set[tuple[str, str]] = set()

        def call_tool(name: str, args: dict[str, Any]) -> Any:
            if len(tools_used) >= effective_cap:
                return None
            result = tool_executor(name, args)
            tools_used.append(ToolCallRecord(name=name, args=dict(args)))
            return result

        ctx_run_id = str(context.get("run_id") or "").strip() or None
        ctx_pipeline_id = str(context.get("pipeline_id") or "").strip() or None
        ctx_incident_id = str(context.get("incident_id") or "").strip() or None

        uuids_in_msg = _UUID_RE.findall(message)
        target_run_id = ctx_run_id
        if target_run_id is None and uuids_in_msg:
            for candidate in uuids_in_msg:
                if candidate != ctx_pipeline_id and candidate != ctx_incident_id:
                    target_run_id = candidate
                    break

        asks_metrics = any(kw in lowered for kw in _METRICS_KEYWORDS)
        asks_incidents = any(kw in lowered for kw in _INCIDENT_KEYWORDS)
        asks_run_diag = any(kw in lowered for kw in _RUN_DIAGNOSIS_KEYWORDS)

        # 1. Specific Run Diagnosis Path (context.run_id or UUID in question)
        if target_run_id:
            answer = self._diagnose_run(
                target_run_id=target_run_id,
                lowered_message=lowered,
                ctx_incident_id=ctx_incident_id,
                call_tool=call_tool,
                citations=citations,
                seen_citations=seen_citations,
            )
            return AIProviderResponse(
                answer=answer,
                citations=citations,
                tools_used=tools_used,
                provider=self.provider_name,
                model=self.model_name,
                refusal=False,
                token_usage=_estimate_tokens(message, answer),
            )

        # 2. Metrics / Trend / Period Summary Path
        if asks_metrics and not asks_incidents:
            answer = self._summarize_metrics(
                lowered_message=lowered,
                pipeline_id=ctx_pipeline_id,
                call_tool=call_tool,
                citations=citations,
                seen_citations=seen_citations,
            )
            return AIProviderResponse(
                answer=answer,
                citations=citations,
                tools_used=tools_used,
                provider=self.provider_name,
                model=self.model_name,
                refusal=False,
                token_usage=_estimate_tokens(message, answer),
            )

        # 3. Open Incidents & Operational Triage Path
        if asks_incidents:
            answer = self._summarize_incidents(
                lowered_message=lowered,
                pipeline_id=ctx_pipeline_id,
                include_run_detail=asks_run_diag,
                call_tool=call_tool,
                citations=citations,
                seen_citations=seen_citations,
            )
            return AIProviderResponse(
                answer=answer,
                citations=citations,
                tools_used=tools_used,
                provider=self.provider_name,
                model=self.model_name,
                refusal=False,
                token_usage=_estimate_tokens(message, answer),
            )

        # 4. Run failure/quarantine investigation without explicit run_id -> inspect latest problem run
        if asks_run_diag:
            answer = self._investigate_latest_problem_run(
                pipeline_id=ctx_pipeline_id,
                lowered_message=lowered,
                call_tool=call_tool,
                citations=citations,
                seen_citations=seen_citations,
            )
            return AIProviderResponse(
                answer=answer,
                citations=citations,
                tools_used=tools_used,
                provider=self.provider_name,
                model=self.model_name,
                refusal=False,
                token_usage=_estimate_tokens(message, answer),
            )

        # 5. General Operational Overview Fallback
        runs_res = call_tool("list_runs", {"pipeline_id": ctx_pipeline_id, "limit": 5}) or {}
        inc_res = (
            call_tool("list_incidents", {"status": "open", "pipeline_id": ctx_pipeline_id, "limit": 5}) or {}
        )
        run_items = runs_res.get("items") or []
        inc_items = inc_res.get("items") or []

        parts: list[str] = ["Resumo operacional atual (modo somente leitura):"]
        if run_items:
            parts.append(f"- Últimas {len(run_items)} execuções registradas:")
            for item in run_items[:5]:
                _add_citation(citations, seen_citations, "run", item.get("id"))
                parts.append(
                    f"  • Run {item['id']} ({item.get('pipeline_name') or item.get('pipeline_id')}): "
                    f"status={item['status']}, carregadas={item['rows_loaded']}, "
                    f"quarentena={item['rows_quarantined']}."
                )
        else:
            parts.append("- Nenhuma execução registrada até o momento.")

        if inc_items:
            parts.append(f"- {len(inc_items)} incidente(s) aberto(s):")
            for inc in inc_items[:5]:
                _add_citation(citations, seen_citations, "incident", inc.get("id"))
                if inc.get("pipeline_run_id"):
                    _add_citation(citations, seen_citations, "run", inc["pipeline_run_id"])
                parts.append(
                    f"  • [{str(inc['severity']).upper()}] {inc['title']} (categoria={inc['category']})."
                )
        else:
            parts.append("- Nenhum incidente aberto no momento.")

        answer = "\n".join(parts)
        return AIProviderResponse(
            answer=answer,
            citations=citations,
            tools_used=tools_used,
            provider=self.provider_name,
            model=self.model_name,
            refusal=False,
            token_usage=_estimate_tokens(message, answer),
        )

    def _diagnose_run(
        self,
        *,
        target_run_id: str,
        lowered_message: str,
        ctx_incident_id: str | None,
        call_tool: Callable[[str, dict[str, Any]], Any],
        citations: list[CitationRecord],
        seen_citations: set[tuple[str, str]],
    ) -> str:
        details = call_tool("get_run_details", {"run_id": target_run_id})
        if not isinstance(details, dict) or not details.get("found"):
            return (
                f"Execução '{target_run_id}' não encontrada no banco de dados (ID inexistente). "
                "Nenhuma causa raiz ou diagnóstico foi inferido sem registros reais. "
                "Confirme o ID na tela de Overview ou Pipelines."
            )

        _add_citation(citations, seen_citations, "run", details.get("id"))
        _add_citation(citations, seen_citations, "pipeline", details.get("pipeline_id"))

        quality = call_tool("get_quality_report", {"run_id": target_run_id})
        logs_res: dict[str, Any] | None = None
        if "log" in lowered_message or str(details.get("status")).upper() in {"FAILED", "PARTIAL_SUCCESS"}:
            logs_res = call_tool("get_run_logs", {"run_id": target_run_id, "limit": 20})

        if ctx_incident_id or "incidente" in lowered_message or "incident" in lowered_message:
            inc_res = call_tool(
                "list_incidents",
                {"pipeline_id": details.get("pipeline_id"), "limit": 10},
            )
            if isinstance(inc_res, dict):
                for inc in inc_res.get("items") or []:
                    if str(inc.get("pipeline_run_id") or "") == str(details.get("id")) or (
                        ctx_incident_id and str(inc.get("id")) == ctx_incident_id
                    ):
                        _add_citation(citations, seen_citations, "incident", inc.get("id"))

        for linked in details.get("incidents") or []:
            _add_citation(citations, seen_citations, "incident", linked.get("id"))

        pipe_label = details.get("pipeline_name") or details.get("pipeline_id")
        lines: list[str] = [
            f"Diagnóstico da execução {details['id']} (pipeline: {pipe_label}):",
            (
                f"- Status real: {details['status']} | Extraídas: {details['rows_extracted']} | "
                f"Carregadas: {details['rows_loaded']} | Quarentena: {details['rows_quarantined']} | "
                f"Duração: {details['duration_ms']} ms."
            ),
        ]

        if details.get("error_summary"):
            lines.append(f"- Resumo registrado: {details['error_summary']}")

        if isinstance(quality, dict) and quality.get("found"):
            lines.append(
                f"- Relatório de Qualidade Pandera: score={quality.get('quality_score', 0.0):.1f}% "
                f"(válidas={quality['valid_rows']}, inválidas={quality['invalid_rows']}, "
                f"duplicadas={quality['duplicate_rows']}, nulos={quality['null_violations']}, "
                f"tipo/formato={quality['type_violations']}, "
                f"consistência={quality['consistency_violations']})."
            )
            if quality.get("schema_drift_detected"):
                drift = quality.get("schema_drift_details") or {}
                added = drift.get("added_columns") or []
                missing = drift.get("missing_columns") or []
                type_changes = drift.get("type_changes") or []
                lines.append(
                    f"- Schema drift detectado: colunas adicionadas={added}, "
                    f"colunas ausentes={missing}, mudanças de tipo={len(type_changes)}."
                )
            else:
                lines.append("- Schema drift: não detectado.")

            q_summary = quality.get("quarantine_summary") or []
            if q_summary:
                lines.append(
                    "- Principais violações agregadas em quarentena (sem exposição de dados brutos):"
                )
                for grp in q_summary[:10]:
                    col = grp.get("column_name") or "registro"
                    lines.append(
                        f"  • coluna={col} | regra={grp.get('rule_type')} | "
                        f"ocorrências={grp.get('count')} | motivo={grp.get('reason')}"
                    )

        if isinstance(logs_res, dict):
            log_items = logs_res.get("items") or []
            error_or_warn = [
                entry for entry in log_items if str(entry.get("level", "")).upper() in {"ERROR", "WARNING"}
            ]
            if error_or_warn:
                lines.append("- Logs sanitizados de alerta/erro:")
                for entry in error_or_warn[:5]:
                    lines.append(f"  • [{entry['level']}] ({entry['stage']}): {entry['message']}")

        linked_incs = details.get("incidents") or []
        if linked_incs:
            lines.append(f"- Incidentes vinculados ({len(linked_incs)}):")
            for inc in linked_incs[:5]:
                lines.append(
                    f"  • {inc['id']} [{str(inc['severity']).upper()} / {inc['status']}] "
                    f"({inc['category']}): {inc['title']}"
                )

        return "\n".join(lines)

    def _summarize_incidents(
        self,
        *,
        lowered_message: str,
        pipeline_id: str | None,
        include_run_detail: bool,
        call_tool: Callable[[str, dict[str, Any]], Any],
        citations: list[CitationRecord],
        seen_citations: set[tuple[str, str]],
    ) -> str:
        status_filter = None if "todos" in lowered_message else "open"
        args: dict[str, Any] = {"limit": 15}
        if status_filter:
            args["status"] = status_filter
        if pipeline_id:
            args["pipeline_id"] = pipeline_id

        res = call_tool("list_incidents", args) or {}
        items = res.get("items") or []

        if not items:
            return (
                "Não há incidentes abertos no momento para os filtros consultados. "
                "Todos os pipelines estão sem alertas ativos pendentes de triagem."
            )

        lines: list[str] = [f"Foram encontrados {len(items)} incidente(s) operacional(is):"]
        first_run_id: str | None = None
        for inc in items[:10]:
            _add_citation(citations, seen_citations, "incident", inc.get("id"))
            if inc.get("pipeline_id"):
                _add_citation(citations, seen_citations, "pipeline", inc["pipeline_id"])
            if inc.get("pipeline_run_id"):
                _add_citation(citations, seen_citations, "run", inc["pipeline_run_id"])
                if first_run_id is None:
                    first_run_id = str(inc["pipeline_run_id"])
            lines.append(
                f"- [{str(inc['severity']).upper()} | {inc['status']}] {inc['title']} "
                f"(pipeline={inc.get('pipeline_name') or inc.get('pipeline_id')}, "
                f"categoria={inc['category']}, run_id={inc.get('pipeline_run_id') or 'n/a'})."
            )

        if include_run_detail and first_run_id:
            quality = call_tool("get_quality_report", {"run_id": first_run_id})
            if isinstance(quality, dict) and quality.get("found"):
                lines.append(
                    f"Resumo de qualidade da execução mais recente ({first_run_id}): "
                    f"score={quality.get('quality_score', 0.0):.1f}%, "
                    f"inválidas={quality.get('invalid_rows', 0)}, "
                    f"schema_drift={quality.get('schema_drift_detected')}."
                )

        return "\n".join(lines)

    def _summarize_metrics(
        self,
        *,
        lowered_message: str,
        pipeline_id: str | None,
        call_tool: Callable[[str, dict[str, Any]], Any],
        citations: list[CitationRecord],
        seen_citations: set[tuple[str, str]],
    ) -> str:
        match = _DAYS_RE.search(lowered_message)
        days = int(match.group(1)) if match else 7
        days = max(1, min(days, 90))

        metrics_args: dict[str, Any] = {"days": days}
        runs_args: dict[str, Any] = {"limit": 5}
        if pipeline_id:
            metrics_args["pipeline_id"] = pipeline_id
            runs_args["pipeline_id"] = pipeline_id

        metrics = call_tool("get_pipeline_metrics", metrics_args) or {}
        runs_res = call_tool("list_runs", runs_args) or {}
        recent_runs = runs_res.get("items") or []

        if pipeline_id:
            _add_citation(citations, seen_citations, "pipeline", pipeline_id)
        for run in recent_runs[:5]:
            _add_citation(citations, seen_citations, "run", run.get("id"))

        lines: list[str] = [
            f"Resumo de métricas e tendência dos últimos {metrics.get('days', days)} dia(s):",
            (
                f"- Execuções no período: {metrics.get('total_runs', 0)} "
                f"(SUCCESS={metrics.get('success_count', 0)}, "
                f"PARTIAL_SUCCESS={metrics.get('partial_success_count', 0)}, "
                f"FAILED={metrics.get('failed_count', 0)})."
            ),
            (
                f"- Taxa de sucesso: {float(metrics.get('success_rate', 0.0)):.1f}% | "
                f"Duração média: {float(metrics.get('avg_duration_ms', 0.0)):.1f} ms."
            ),
            (
                f"- Volume: {metrics.get('total_rows_loaded', 0)} linhas carregadas e "
                f"{metrics.get('total_rows_quarantined', 0)} registros em quarentena."
            ),
            f"- Incidentes abertos atualmente: {metrics.get('open_incidents', 0)}.",
        ]
        if recent_runs:
            latest = recent_runs[0]
            lines.append(
                f"- Execução mais recente: {latest['id']} "
                f"({latest.get('pipeline_name') or latest.get('pipeline_id')}) com status {latest['status']}."
            )
        return "\n".join(lines)

    def _investigate_latest_problem_run(
        self,
        *,
        pipeline_id: str | None,
        lowered_message: str,
        call_tool: Callable[[str, dict[str, Any]], Any],
        citations: list[CitationRecord],
        seen_citations: set[tuple[str, str]],
    ) -> str:
        runs_args: dict[str, Any] = {"limit": 10}
        if pipeline_id:
            runs_args["pipeline_id"] = pipeline_id
        runs_res = call_tool("list_runs", runs_args) or {}
        items = runs_res.get("items") or []

        problem_run = next(
            (r for r in items if str(r.get("status", "")).upper() in {"FAILED", "PARTIAL_SUCCESS"}),
            items[0] if items else None,
        )
        if problem_run is None:
            return "Nenhuma execução encontrada para análise de falhas ou quarentena."

        return self._diagnose_run(
            target_run_id=str(problem_run["id"]),
            lowered_message=lowered_message,
            ctx_incident_id=None,
            call_tool=call_tool,
            citations=citations,
            seen_citations=seen_citations,
        )
