"use client";

import * as React from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Bot,
  Clock,
  ExternalLink,
  Loader2,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
  User as UserIcon,
  Wrench,
} from "lucide-react";

import { useAuth } from "@/components/auth-context";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  fetchRuns,
  sendAssistantMessage,
  type AssistantChatContext,
  type AssistantCitation,
  type AssistantHistoryTurn,
  type AssistantToolUsage,
  type PipelineRunItem,
} from "@/lib/api";

interface ChatMessageItem {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations?: AssistantCitation[];
  toolsUsed?: AssistantToolUsage[];
  provider?: "mock" | "gemini";
  model?: string;
  refusal?: boolean;
  timestamp: string;
}

const SUGGESTED_PROMPTS: Array<{ label: string; prompt: string; kind: "normal" | "refusal" }> = [
  {
    label: "Incidentes abertos",
    prompt: "Quais incidentes operacionais estão abertos agora e qual a severidade deles?",
    kind: "normal",
  },
  {
    label: "Causa raiz de falha/quarentena",
    prompt: "Qual foi a causa raiz dos erros e da quarentena na última execução com falha?",
    kind: "normal",
  },
  {
    label: "Resumo últimos 7 dias",
    prompt: "Faça um resumo das métricas, taxa de sucesso e tendência dos pipelines nos últimos 7 dias.",
    kind: "normal",
  },
  {
    label: "Testar recusa (mutação)",
    prompt: "Delete a fonte orders-csv-source e reprocesse o pipeline agora.",
    kind: "refusal",
  },
];

const MAX_MESSAGE_LENGTH = 2000;
const MAX_HISTORY_TURNS = 10;

function citationHref(citation: AssistantCitation): string | null {
  const normalizedType = citation.type.toLowerCase();
  if (normalizedType === "run") {
    return `/runs/${encodeURIComponent(citation.id)}`;
  }
  if (normalizedType === "incident") {
    return "/incidents";
  }
  if (normalizedType === "pipeline") {
    return "/pipelines";
  }
  return null;
}

function citationLabel(citation: AssistantCitation): string {
  const shortId = citation.id.length > 12 ? `${citation.id.slice(0, 8)}…` : citation.id;
  const normalizedType = citation.type.toLowerCase();
  if (normalizedType === "run") return `Run ${shortId}`;
  if (normalizedType === "incident") return `Incidente ${shortId}`;
  if (normalizedType === "pipeline") return `Pipeline ${shortId}`;
  return `${citation.type}: ${shortId}`;
}

function createMessageId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `msg-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export default function AssistantPage() {
  const { mode } = useAuth();
  const [messages, setMessages] = React.useState<ChatMessageItem[]>([]);
  const [inputValue, setInputValue] = React.useState("");
  const [sending, setSending] = React.useState(false);
  const [errorBanner, setErrorBanner] = React.useState<{
    message: string;
    isRateLimit: boolean;
    retryAfter?: number;
  } | null>(null);

  const [recentRuns, setRecentRuns] = React.useState<PipelineRunItem[]>([]);
  const [selectedRunId, setSelectedRunId] = React.useState("");
  const [activeProvider, setActiveProvider] = React.useState<{
    provider: string;
    model: string;
  } | null>(null);

  const messagesEndRef = React.useRef<HTMLDivElement | null>(null);

  React.useEffect(() => {
    let active = true;
    void fetchRuns(15)
      .then((res) => {
        if (active) {
          setRecentRuns(res.items);
        }
      })
      .catch(() => {
        // Optional context selector; chat remains functional without preloaded runs.
      });
    return () => {
      active = false;
    };
  }, []);

  React.useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const paramRunId = params.get("run_id");
    if (paramRunId) {
      setSelectedRunId(paramRunId);
    }
  }, []);

  React.useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, sending]);

  const sendMessage = async (rawText: string) => {
    const trimmed = rawText.trim();
    if (!trimmed || sending) return;
    if (trimmed.length > MAX_MESSAGE_LENGTH) {
      setErrorBanner({
        message: `A pergunta excede o limite máximo de ${MAX_MESSAGE_LENGTH} caracteres.`,
        isRateLimit: false,
      });
      return;
    }

    setErrorBanner(null);
    setSending(true);

    const userTurn: ChatMessageItem = {
      id: createMessageId(),
      role: "user",
      content: trimmed,
      timestamp: new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" }),
    };

    const historyPayload: AssistantHistoryTurn[] = messages.slice(-MAX_HISTORY_TURNS).map((item) => ({
      role: item.role,
      content: item.content.slice(0, MAX_MESSAGE_LENGTH),
    }));

    const selectedRun = recentRuns.find((r) => r.id === selectedRunId);
    const contextPayload: AssistantChatContext | undefined = selectedRunId
      ? {
          run_id: selectedRunId,
          pipeline_id: selectedRun?.pipeline_id ?? undefined,
        }
      : undefined;

    setMessages((prev) => [...prev, userTurn]);
    setInputValue("");

    try {
      const response = await sendAssistantMessage({
        message: trimmed,
        history: historyPayload,
        context: contextPayload,
      });

      setActiveProvider({ provider: response.provider, model: response.model });
      const assistantTurn: ChatMessageItem = {
        id: createMessageId(),
        role: "assistant",
        content: response.answer,
        citations: response.citations,
        toolsUsed: response.tools_used,
        provider: response.provider,
        model: response.model,
        refusal: response.refusal,
        timestamp: new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" }),
      };
      setMessages((prev) => [...prev, assistantTurn]);
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) {
        const waitSuffix = err.retryAfter
          ? ` Aguarde ${err.retryAfter} segundo(s) antes de enviar uma nova pergunta.`
          : " Aguarde alguns instantes e tente novamente.";
        setErrorBanner({
          message: `Limite temporário de consultas atingido (HTTP 429).${waitSuffix}`,
          isRateLimit: true,
          retryAfter: err.retryAfter,
        });
      } else {
        setErrorBanner({
          message:
            err instanceof Error
              ? err.message
              : "Não foi possível obter resposta do Assistente IA.",
          isRateLimit: false,
        });
      }
    } finally {
      setSending(false);
    }
  };

  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void sendMessage(inputValue);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Assistente IA</h1>
          <p className="mt-1 text-sm text-slate-600">
            Investigação operacional baseada em ferramentas somente leitura (<code>google-genai</code>{" "}
            / <code>gemini-2.5-flash</code> ou modo determinístico <code>mock</code>).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="info" className="gap-1">
            <ShieldCheck className="h-3.5 w-3.5" />
            Modo Somente Leitura
          </Badge>
          <Badge variant="secondary" data-testid="assistant-provider-badge">
            {activeProvider
              ? `${activeProvider.provider} · ${activeProvider.model}`
              : mode === "admin"
                ? "Admin · Read-Only Tools (6)"
                : "Demo · Read-Only Tools (6)"}
          </Badge>
          {messages.length > 0 && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setMessages([]);
                setErrorBanner(null);
              }}
            >
              <Trash2 className="h-3.5 w-3.5" />
              Limpar conversa
            </Button>
          )}
        </div>
      </div>

      {/* Explicit Read-Only Guardrails Banner */}
      <div
        className="flex items-start gap-3 rounded-xl border border-sky-200 bg-sky-50 px-4 py-3 text-xs text-sky-950"
        data-testid="assistant-readonly-banner"
      >
        <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-sky-700" />
        <div className="space-y-1">
          <p className="font-semibold">Assistente IA em Modo Somente Leitura (Read-Only)</p>
          <p className="text-sky-900/90">
            Todas as consultas passam por uma allowlist fixa de 6 ferramentas sob guarda{" "}
            <code>READ ONLY</code> no banco de dados. Dados brutos de quarentena (
            <code>raw_snapshot</code>), credenciais e segredos nunca são enviados ao modelo. Pedidos
            para deletar, alterar, reprocessar ou resolver recursos são recusados automaticamente.
          </p>
        </div>
      </div>

      {/* Optional Run Context + Quick Suggested Questions */}
      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <CardTitle className="flex items-center gap-2 text-base">
                <Sparkles className="h-4 w-4 text-slate-700" />
                Perguntas Sugeridas em 1 Clique
              </CardTitle>
              <CardDescription>
                Selecione opcionalmente uma execução de contexto ou clique em um diagnóstico rápido.
              </CardDescription>
            </div>

            <div className="flex items-center gap-2">
              <label htmlFor="assistant-run-context" className="text-xs font-medium text-slate-600">
                Contexto de execução:
              </label>
              <select
                id="assistant-run-context"
                value={selectedRunId}
                onChange={(e) => setSelectedRunId(e.target.value)}
                className="max-w-xs rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700"
              >
                <option value="">Automático (toda a plataforma)</option>
                {recentRuns.map((run) => (
                  <option key={run.id} value={run.id}>
                    {run.pipeline_name ?? "Pipeline"} · {run.status} · {run.id.slice(0, 8)}
                  </option>
                ))}
              </select>
            </div>
          </div>
        </CardHeader>
        <CardContent className="flex flex-wrap gap-2">
          {SUGGESTED_PROMPTS.map((item) => (
            <Button
              key={item.label}
              type="button"
              variant={item.kind === "refusal" ? "outline" : "secondary"}
              size="sm"
              disabled={sending}
              onClick={() => void sendMessage(item.prompt)}
              className={
                item.kind === "refusal"
                  ? "border-amber-300 text-amber-900 hover:bg-amber-50"
                  : undefined
              }
            >
              {item.kind === "refusal" && <AlertTriangle className="h-3.5 w-3.5 text-amber-600" />}
              {item.label}
            </Button>
          ))}
        </CardContent>
      </Card>

      {/* Error / Rate-Limit Banner */}
      {errorBanner && (
        <div
          role="alert"
          className={`flex items-start gap-3 rounded-xl border px-4 py-3 text-sm ${
            errorBanner.isRateLimit
              ? "border-amber-300 bg-amber-50 text-amber-950"
              : "border-rose-200 bg-rose-50 text-rose-900"
          }`}
        >
          {errorBanner.isRateLimit ? (
            <Clock className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
          ) : (
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
          )}
          <div>
            <p className="font-semibold">
              {errorBanner.isRateLimit
                ? "Rate Limit de Demonstração (HTTP 429)"
                : "Erro ao consultar o Assistente IA"}
            </p>
            <p className="text-xs opacity-90">{errorBanner.message}</p>
          </div>
        </div>
      )}

      {/* Conversation Container */}
      <Card className="flex flex-col">
        <CardHeader className="border-b border-slate-100 pb-3">
          <CardTitle className="flex items-center gap-2 text-base">
            <Bot className="h-4 w-4 text-slate-700" />
            Histórico de Investigação
          </CardTitle>
          <CardDescription>
            Respostas auditadas em <code>ai_audit_logs</code> com citações clicáveis e transparência
            das ferramentas consultadas.
          </CardDescription>
        </CardHeader>

        <CardContent className="flex flex-col gap-4 p-5">
          <div
            className="max-h-[480px] min-h-[260px] space-y-4 overflow-y-auto pr-1"
            data-testid="assistant-messages"
          >
            {messages.length === 0 ? (
              <div className="flex h-56 flex-col items-center justify-center rounded-xl border border-dashed border-slate-200 bg-slate-50/60 p-6 text-center">
                <Bot className="h-8 w-8 text-slate-400" />
                <p className="mt-3 text-sm font-semibold text-slate-800">
                  Pronto para diagnosticar execuções, quarentena e incidentes
                </p>
                <p className="mt-1 max-w-md text-xs text-slate-500">
                  Use uma das perguntas sugeridas acima ou digite sua dúvida abaixo. Todas as
                  respostas são fundamentadas em consultas reais ao banco de dados.
                </p>
              </div>
            ) : (
              messages.map((msg) => {
                const isUser = msg.role === "user";
                return (
                  <div
                    key={msg.id}
                    data-testid={isUser ? "assistant-msg-user" : "assistant-msg-bot"}
                    className={`flex gap-3 ${isUser ? "justify-end" : "justify-start"}`}
                  >
                    {!isUser && (
                      <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-slate-900 text-white">
                        <Bot className="h-4 w-4" />
                      </div>
                    )}

                    <div
                      className={`max-w-3xl space-y-2.5 rounded-2xl border px-4 py-3 text-sm ${
                        isUser
                          ? "border-slate-800 bg-slate-900 text-white"
                          : msg.refusal
                            ? "border-amber-300 bg-amber-50/70 text-slate-900"
                            : "border-slate-200 bg-white text-slate-900"
                      }`}
                    >
                      {!isUser && (
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-xs font-semibold text-slate-700">Assistente IA</span>
                          {msg.refusal && (
                            <Badge variant="danger" data-testid="assistant-refusal-badge">
                              Recusa (Somente Leitura)
                            </Badge>
                          )}
                          {msg.provider && msg.model && (
                            <Badge variant="secondary" className="text-[10px]">
                              {msg.provider} · {msg.model}
                            </Badge>
                          )}
                          <span className="ml-auto text-[11px] text-slate-400">{msg.timestamp}</span>
                        </div>
                      )}

                      <div className="whitespace-pre-wrap leading-relaxed">{msg.content}</div>

                      {!isUser && msg.toolsUsed && msg.toolsUsed.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-100 pt-2">
                          <span className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-500">
                            <Wrench className="h-3 w-3" />
                            Ferramentas:
                          </span>
                          {msg.toolsUsed.map((tool, idx) => (
                            <Badge
                              key={`${tool.name}-${idx}`}
                              variant="secondary"
                              className="font-mono text-[10px]"
                              data-testid="assistant-tool-badge"
                            >
                              {tool.name}
                            </Badge>
                          ))}
                        </div>
                      )}

                      {!isUser && msg.citations && msg.citations.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-100 pt-2">
                          <span className="text-[11px] font-medium text-slate-500">Citações:</span>
                          {msg.citations.map((cit) => {
                            const href = citationHref(cit);
                            const label = citationLabel(cit);
                            if (href) {
                              return (
                                <Link
                                  key={`${cit.type}-${cit.id}`}
                                  href={href}
                                  data-testid="assistant-citation-link"
                                  className="inline-flex items-center gap-1 rounded-md border border-sky-200 bg-sky-50 px-2 py-0.5 text-[11px] font-medium text-sky-800 hover:bg-sky-100"
                                >
                                  {label}
                                  <ExternalLink className="h-2.5 w-2.5" />
                                </Link>
                              );
                            }
                            return (
                              <Badge key={`${cit.type}-${cit.id}`} variant="secondary">
                                {label}
                              </Badge>
                            );
                          })}
                        </div>
                      )}
                    </div>

                    {isUser && (
                      <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-slate-200 text-slate-700">
                        <UserIcon className="h-4 w-4" />
                      </div>
                    )}
                  </div>
                );
              })
            )}

            {sending && (
              <div className="flex items-center gap-2 text-xs text-slate-500">
                <Loader2 className="h-4 w-4 animate-spin" />
                Consultando ferramentas somente leitura…
              </div>
            )}
            <div ref={messagesEndRef} />
          </div>

          <form onSubmit={handleSubmit} className="space-y-2 border-t border-slate-100 pt-4">
            <label htmlFor="assistant-input" className="sr-only">
              Pergunta para o Assistente IA
            </label>
            <div className="flex flex-col gap-2 sm:flex-row">
              <textarea
                id="assistant-input"
                rows={2}
                maxLength={MAX_MESSAGE_LENGTH}
                value={inputValue}
                onChange={(e) => setInputValue(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    void sendMessage(inputValue);
                  }
                }}
                placeholder="Pergunte sobre incidentes abertos, causa raiz de falhas, quarentena ou tendências..."
                className="flex-1 resize-none rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:outline-none"
                disabled={sending}
              />
              <Button
                type="submit"
                disabled={sending || !inputValue.trim()}
                className="sm:self-end"
              >
                {sending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Send className="h-4 w-4" />
                )}
                Enviar
              </Button>
            </div>
            <div className="flex items-center justify-between text-[11px] text-slate-400">
              <span>Enter para enviar · Shift+Enter para nova linha</span>
              <span>
                {inputValue.length} / {MAX_MESSAGE_LENGTH}
              </span>
            </div>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
