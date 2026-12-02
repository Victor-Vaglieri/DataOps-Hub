"use client";

import * as React from "react";
import Link from "next/link";
import {
  CalendarClock,
  CheckCircle2,
  Clock,
  Database,
  Eye,
  GitBranch,
  Loader2,
  Lock,
  LogIn,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  ShieldAlert,
  Table2,
  Trash2,
  X,
} from "lucide-react";

import { useAuth } from "@/components/auth-context";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  createPipeline,
  deletePipeline,
  fetchPipelines,
  fetchRun,
  fetchRunProcessedSample,
  fetchRuns,
  fetchSources,
  triggerPipeline,
  updatePipeline,
  type DataSourceItem,
  type PipelineCreatePayload,
  type PipelineItem,
  type PipelineRunItem,
  type PipelineUpdatePayload,
  type ProcessedSampleResponse,
  type ScheduleType,
} from "@/lib/api";

const TARGET_DATASET_REGEX = /^[a-z][a-z0-9_]{1,62}$/;
const SAMPLE_PAGE_SIZE = 15;
const POLL_INTERVAL_MS = 2000;
const MAX_POLL_ATTEMPTS = 30;

interface PipelineFormState {
  mode: "create" | "edit";
  pipelineId: string | null;
  name: string;
  description: string;
  sourceId: string;
  targetDataset: string;
  scheduleType: ScheduleType;
  scheduleExpr: string;
  isActive: boolean;
  expectedSchemaText: string;
  transformRulesText: string;
}

function createInitialForm(sources: DataSourceItem[]): PipelineFormState {
  return {
    mode: "create",
    pipelineId: null,
    name: "",
    description: "",
    sourceId: sources[0]?.id ?? "",
    targetDataset: "",
    scheduleType: "manual",
    scheduleExpr: "",
    isActive: true,
    expectedSchemaText: JSON.stringify(
      {
        columns: {
          order_id: { type: "str", nullable: false },
          amount: { type: "float", nullable: false },
        },
      },
      null,
      2
    ),
    transformRulesText: JSON.stringify(
      {
        trim: ["order_id"],
        cast: { amount: "float" },
        record_key_fields: ["order_id"],
      },
      null,
      2
    ),
  };
}

function formatDateTime(iso: string | null): string {
  if (!iso) {
    return "—";
  }
  try {
    return new Intl.DateTimeFormat("pt-BR", {
      dateStyle: "short",
      timeStyle: "short",
    }).format(new Date(iso));
  } catch {
    return iso;
  }
}

function formatScheduleLabel(pipeline: PipelineItem): string {
  if (pipeline.schedule_type === "manual") {
    return "manual";
  }
  return `${pipeline.schedule_type}: ${pipeline.schedule_expr ?? "—"}`;
}

function runStatusVariant(
  status: string
): "success" | "danger" | "warning" | "info" | "secondary" {
  const upper = status.toUpperCase();
  if (upper === "SUCCESS") {
    return "success";
  }
  if (upper === "FAILED") {
    return "danger";
  }
  if (upper === "PARTIAL_SUCCESS") {
    return "warning";
  }
  if (upper === "RUNNING" || upper === "PENDING") {
    return "info";
  }
  return "secondary";
}

function isTerminalRunStatus(status: string): boolean {
  const upper = status.toUpperCase();
  return upper === "SUCCESS" || upper === "PARTIAL_SUCCESS" || upper === "FAILED";
}

function createIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `ui-${crypto.randomUUID()}`;
  }
  return `ui-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function formatCellValue(value: unknown): string {
  if (value === null || value === undefined) {
    return "null";
  }
  if (typeof value === "object") {
    return JSON.stringify(value);
  }
  return String(value);
}

export default function PipelinesPage() {
  const { mode } = useAuth();
  const isAdmin = mode === "admin";

  const [pipelines, setPipelines] = React.useState<PipelineItem[]>([]);
  const [sources, setSources] = React.useState<DataSourceItem[]>([]);
  const [runs, setRuns] = React.useState<PipelineRunItem[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [banner, setBanner] = React.useState<{
    kind: "success" | "warning" | "error";
    text: string;
    runId?: string;
    pipelineName?: string;
  } | null>(null);

  // Per-pipeline active trigger/polling state
  const [activePolls, setActivePolls] = React.useState<
    Record<string, { runId: string; status: string }>
  >({});
  const pollTimersRef = React.useRef<Record<string, ReturnType<typeof setTimeout>>>({});

  // Admin Create/Edit Modal state
  const [formOpen, setFormOpen] = React.useState(false);
  const [formState, setFormState] = React.useState<PipelineFormState>(() => createInitialForm([]));
  const [formError, setFormError] = React.useState<string | null>(null);
  const [submitting, setSubmitting] = React.useState(false);
  const [deletingId, setDeletingId] = React.useState<string | null>(null);

  // Processed sample viewer modal state
  const [sampleModal, setSampleModal] = React.useState<{
    runId: string;
    pipelineName: string;
    loading: boolean;
    error: string | null;
    data: ProcessedSampleResponse | null;
    offset: number;
  } | null>(null);

  const clearAllPollTimers = React.useCallback(() => {
    for (const timer of Object.values(pollTimersRef.current)) {
      clearTimeout(timer);
    }
    pollTimersRef.current = {};
  }, []);

  React.useEffect(() => {
    return () => {
      clearAllPollTimers();
    };
  }, [clearAllPollTimers]);

  const loadData = React.useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [pipesRes, sourcesRes, runsRes] = await Promise.all([
        fetchPipelines(),
        fetchSources(),
        fetchRuns(50),
      ]);
      setPipelines(pipesRes.items);
      setSources(sourcesRes.items);
      setRuns(runsRes.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Erro ao carregar pipelines.");
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void loadData();
  }, [loadData]);

  const runsByPipeline = React.useMemo(() => {
    const grouped: Record<string, PipelineRunItem[]> = {};
    for (const run of runs) {
      if (!grouped[run.pipeline_id]) {
        grouped[run.pipeline_id] = [];
      }
      if (grouped[run.pipeline_id].length < 3) {
        grouped[run.pipeline_id].push(run);
      }
    }
    return grouped;
  }, [runs]);

  const openSampleModal = React.useCallback(
    async (runId: string, pipelineName: string, offset = 0) => {
      setSampleModal({
        runId,
        pipelineName,
        loading: true,
        error: null,
        data: null,
        offset,
      });
      try {
        const res = await fetchRunProcessedSample(runId, SAMPLE_PAGE_SIZE, offset);
        setSampleModal({
          runId,
          pipelineName,
          loading: false,
          error: null,
          data: res,
          offset,
        });
      } catch (err) {
        setSampleModal({
          runId,
          pipelineName,
          loading: false,
          error: err instanceof Error ? err.message : "Erro ao buscar amostra processada.",
          data: null,
          offset,
        });
      }
    },
    []
  );

  const pollRunUntilDone = React.useCallback(
    (pipelineId: string, pipelineName: string, runId: string, attempt = 1) => {
      const timer = setTimeout(async () => {
        try {
          const latestRun = await fetchRun(runId);
          setActivePolls((prev) => ({
            ...prev,
            [pipelineId]: { runId, status: latestRun.status },
          }));

          if (isTerminalRunStatus(latestRun.status) || attempt >= MAX_POLL_ATTEMPTS) {
            delete pollTimersRef.current[pipelineId];
            setActivePolls((prev) => {
              const next = { ...prev };
              delete next[pipelineId];
              return next;
            });
            const refreshedRuns = await fetchRuns(50);
            setRuns(refreshedRuns.items);

            if (latestRun.status === "SUCCESS") {
              setBanner({
                kind: "success",
                text: `Pipeline "${pipelineName}" finalizado com sucesso (${latestRun.rows_loaded} linhas carregadas em ${latestRun.duration_ms} ms).`,
                runId,
                pipelineName,
              });
            } else if (latestRun.status === "PARTIAL_SUCCESS") {
              setBanner({
                kind: "warning",
                text: `Pipeline "${pipelineName}" concluído parcialmente (${latestRun.rows_loaded} válidas, ${latestRun.rows_quarantined} em quarentena).`,
                runId,
                pipelineName,
              });
            } else if (latestRun.status === "FAILED") {
              setBanner({
                kind: "error",
                text: `Execução de "${pipelineName}" falhou: ${latestRun.error_summary ?? "verifique os logs do worker."}`,
                runId,
                pipelineName,
              });
            } else {
              setBanner({
                kind: "warning",
                text: `Execução de "${pipelineName}" segue em "${latestRun.status}". Atualize em instantes.`,
                runId,
                pipelineName,
              });
            }
            return;
          }

          pollRunUntilDone(pipelineId, pipelineName, runId, attempt + 1);
        } catch {
          delete pollTimersRef.current[pipelineId];
          setActivePolls((prev) => {
            const next = { ...prev };
            delete next[pipelineId];
            return next;
          });
        }
      }, POLL_INTERVAL_MS);

      pollTimersRef.current[pipelineId] = timer;
    },
    []
  );

  const handleTrigger = async (pipeline: PipelineItem) => {
    setBanner(null);
    if (pollTimersRef.current[pipeline.id]) {
      clearTimeout(pollTimersRef.current[pipeline.id]);
      delete pollTimersRef.current[pipeline.id];
    }

    try {
      const triggered = await triggerPipeline(pipeline.id, createIdempotencyKey());
      setActivePolls((prev) => ({
        ...prev,
        [pipeline.id]: { runId: triggered.run_id, status: triggered.status },
      }));
      setBanner({
        kind: "success",
        text: `Execução enfileirada para "${pipeline.name}" (Job ${triggered.job_id.slice(0, 8)}…). Aguardando worker…`,
        runId: triggered.run_id,
        pipelineName: pipeline.name,
      });
      pollRunUntilDone(pipeline.id, pipeline.name, triggered.run_id, 1);
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) {
        const retryNote = err.retryAfter ? ` Aguarde ${err.retryAfter}s antes de tentar novamente.` : "";
        setBanner({
          kind: "warning",
          text: `Rate limit atingido (HTTP 429): ${err.message}${retryNote}`,
        });
      } else {
        setBanner({
          kind: "error",
          text: err instanceof Error ? err.message : "Erro ao enfileirar execução do pipeline.",
        });
      }
    }
  };

  const openCreateModal = () => {
    setFormState(createInitialForm(sources));
    setFormError(null);
    setFormOpen(true);
  };

  const openEditModal = (pipeline: PipelineItem) => {
    setFormState({
      mode: "edit",
      pipelineId: pipeline.id,
      name: pipeline.name,
      description: pipeline.description ?? "",
      sourceId: pipeline.source_id || pipeline.data_source_id,
      targetDataset: pipeline.target_dataset,
      scheduleType: pipeline.schedule_type,
      scheduleExpr: pipeline.schedule_expr ?? "",
      isActive: pipeline.is_active,
      expectedSchemaText: JSON.stringify(pipeline.expected_schema_json ?? {}, null, 2),
      transformRulesText: JSON.stringify(pipeline.transform_rules_json ?? {}, null, 2),
    });
    setFormError(null);
    setFormOpen(true);
  };

  const handleSubmitForm = async (event: React.FormEvent) => {
    event.preventDefault();
    setFormError(null);

    if (!formState.name.trim()) {
      setFormError("Informe o nome do pipeline.");
      return;
    }
    if (!formState.sourceId) {
      setFormError("Selecione uma fonte de dados.");
      return;
    }
    if (!TARGET_DATASET_REGEX.test(formState.targetDataset.trim())) {
      setFormError(
        "target_dataset deve começar com letra minúscula e conter apenas [a-z0-9_] (2 a 63 caracteres)."
      );
      return;
    }
    if (formState.scheduleType !== "manual" && !formState.scheduleExpr.trim()) {
      setFormError(`Informe a expressão para agendamento do tipo "${formState.scheduleType}".`);
      return;
    }

    let parsedSchema: Record<string, unknown>;
    let parsedRules: Record<string, unknown>;
    try {
      const raw = JSON.parse(formState.expectedSchemaText.trim() || "{}") as unknown;
      if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
        throw new Error("expected_schema_json deve ser um objeto JSON.");
      }
      parsedSchema = raw as Record<string, unknown>;
    } catch (err) {
      setFormError(
        `JSON inválido em Expected Schema (Pandera): ${err instanceof Error ? err.message : "verifique a sintaxe."}`
      );
      return;
    }

    try {
      const raw = JSON.parse(formState.transformRulesText.trim() || "{}") as unknown;
      if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
        throw new Error("transform_rules_json deve ser um objeto JSON.");
      }
      parsedRules = raw as Record<string, unknown>;
    } catch (err) {
      setFormError(
        `JSON inválido em Regras de Transformação: ${err instanceof Error ? err.message : "verifique a sintaxe."}`
      );
      return;
    }

    setSubmitting(true);
    try {
      const scheduleExpr =
        formState.scheduleType === "manual" ? null : formState.scheduleExpr.trim();

      if (formState.mode === "create") {
        const payload: PipelineCreatePayload = {
          name: formState.name.trim(),
          description: formState.description.trim() || null,
          source_id: formState.sourceId,
          target_dataset: formState.targetDataset.trim(),
          schedule_type: formState.scheduleType,
          schedule_expr: scheduleExpr,
          is_active: formState.isActive,
          expected_schema_json: parsedSchema,
          transform_rules_json: parsedRules,
        };
        await createPipeline(payload);
        setBanner({
          kind: "success",
          text: `Pipeline "${payload.name}" criado com sucesso.`,
        });
      } else if (formState.pipelineId) {
        const payload: PipelineUpdatePayload = {
          name: formState.name.trim(),
          description: formState.description.trim() || null,
          source_id: formState.sourceId,
          target_dataset: formState.targetDataset.trim(),
          schedule_type: formState.scheduleType,
          schedule_expr: scheduleExpr,
          is_active: formState.isActive,
          expected_schema_json: parsedSchema,
          transform_rules_json: parsedRules,
        };
        await updatePipeline(formState.pipelineId, payload);
        setBanner({
          kind: "success",
          text: `Pipeline "${payload.name}" atualizado com sucesso.`,
        });
      }

      setFormOpen(false);
      await loadData();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Erro ao salvar pipeline.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (pipeline: PipelineItem) => {
    if (pipeline.is_demo_seed) {
      return;
    }
    if (!window.confirm(`Deseja realmente excluir o pipeline "${pipeline.name}"?`)) {
      return;
    }
    setDeletingId(pipeline.id);
    setBanner(null);
    try {
      await deletePipeline(pipeline.id);
      setBanner({
        kind: "success",
        text: `Pipeline "${pipeline.name}" excluído com sucesso.`,
      });
      await loadData();
    } catch (err) {
      setBanner({
        kind: "error",
        text: err instanceof Error ? err.message : "Erro ao excluir pipeline.",
      });
    } finally {
      setDeletingId(null);
    }
  };

  const sampleColumns = React.useMemo(() => {
    if (!sampleModal?.data || sampleModal.data.items.length === 0) {
      return [];
    }
    const colSet = new Set<string>();
    for (const item of sampleModal.data.items) {
      for (const key of Object.keys(item.processed_payload)) {
        colSet.add(key);
      }
    }
    return Array.from(colSet);
  }, [sampleModal]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Pipelines &amp; Execução</h1>
          <p className="mt-1 text-sm text-slate-600">
            Motor Pandas + Pandera em chunks, fila PostgreSQL <code>SKIP LOCKED</code>, agendamento e
            amostra processada em JSONB.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant={isAdmin ? "success" : "info"}>
            {isAdmin ? "Modo Admin · CRUD + Trigger" : "Modo Demo · Trigger em Demo Seed"}
          </Badge>
          <Button variant="outline" size="sm" onClick={() => void loadData()}>
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            Atualizar
          </Button>
          {isAdmin ? (
            <Button size="sm" onClick={openCreateModal}>
              <Plus className="h-4 w-4" />
              Novo Pipeline
            </Button>
          ) : (
            <Link
              href="/login"
              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <LogIn className="h-3.5 w-3.5" />
              Entrar como Admin para criar/editar
            </Link>
          )}
        </div>
      </div>

      {!isAdmin && (
        <div className="flex items-start gap-3 rounded-xl border border-sky-200 bg-sky-50 px-4 py-3 text-xs text-sky-900">
          <Lock className="mt-0.5 h-4 w-4 shrink-0 text-sky-700" />
          <div>
            <span className="font-semibold">Modo Demo ativo:</span> você pode visualizar todos os
            pipelines, disparar execuções em pipelines marcados como <strong>Demo Seed</strong> (com
            rate limit persistente em PostgreSQL) e inspecionar amostras processadas. Criação, edição e
            exclusão exigem autenticação Admin.
          </div>
        </div>
      )}

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      {banner && (
        <div
          className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border px-4 py-3 text-sm ${
            banner.kind === "success"
              ? "border-emerald-200 bg-emerald-50 text-emerald-900"
              : banner.kind === "warning"
                ? "border-amber-200 bg-amber-50 text-amber-900"
                : "border-rose-200 bg-rose-50 text-rose-900"
          }`}
        >
          <div className="flex items-center gap-2">
            {banner.kind === "success" ? (
              <CheckCircle2 className="h-4 w-4 shrink-0" />
            ) : (
              <ShieldAlert className="h-4 w-4 shrink-0" />
            )}
            <span>{banner.text}</span>
          </div>
          <div className="flex items-center gap-2">
            {banner.runId && banner.pipelineName && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => void openSampleModal(banner.runId!, banner.pipelineName!, 0)}
              >
                <Table2 className="h-3.5 w-3.5" />
                Ver Amostra Processada
              </Button>
            )}
            <button
              type="button"
              onClick={() => setBanner(null)}
              className="rounded p-1 hover:bg-black/5"
              aria-label="Fechar aviso"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>
      )}

      <div className="grid gap-5 lg:grid-cols-2">
        {loading ? (
          [1, 2, 3].map((idx) => (
            <div key={idx} className="h-72 animate-pulse rounded-xl bg-slate-200/70" />
          ))
        ) : pipelines.length === 0 ? (
          <Card className="lg:col-span-2">
            <CardContent className="p-8 text-center text-sm text-slate-500">
              Nenhum pipeline cadastrado no banco.
            </CardContent>
          </Card>
        ) : (
          pipelines.map((pipeline) => {
            const recentRuns = runsByPipeline[pipeline.id] ?? [];
            const activePoll = activePolls[pipeline.id];
            const canTrigger =
              pipeline.is_active && (isAdmin || pipeline.is_demo_seed) && !activePoll;

            return (
              <Card key={pipeline.id} className="flex flex-col justify-between">
                <div>
                  <CardHeader>
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <GitBranch className="h-4 w-4 text-slate-500" />
                        <CardTitle>{pipeline.name}</CardTitle>
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        {pipeline.is_demo_seed && <Badge variant="info">Demo Seed</Badge>}
                        <Badge variant={pipeline.is_active ? "success" : "secondary"}>
                          {pipeline.is_active ? "Ativo" : "Inativo"}
                        </Badge>
                      </div>
                    </div>
                    <CardDescription>{pipeline.description ?? "Sem descrição."}</CardDescription>
                  </CardHeader>

                  <CardContent className="space-y-4">
                    <div className="grid gap-2 rounded-lg bg-slate-50 p-3 text-xs text-slate-600 sm:grid-cols-2">
                      <div className="space-y-0.5">
                        <span className="flex items-center gap-1 text-[11px] uppercase tracking-wide text-slate-400">
                          <Database className="h-3 w-3" /> Fonte
                        </span>
                        <p className="font-medium text-slate-900">
                          {pipeline.data_source_name ?? "—"}{" "}
                          <span className="text-slate-500">({pipeline.source_type ?? "n/a"})</span>
                        </p>
                      </div>

                      <div className="space-y-0.5">
                        <span className="flex items-center gap-1 text-[11px] uppercase tracking-wide text-slate-400">
                          <Table2 className="h-3 w-3" /> Target Dataset
                        </span>
                        <code className="inline-block rounded bg-white px-1.5 py-0.5 text-[11px] font-medium text-slate-800 ring-1 ring-slate-200">
                          {pipeline.target_dataset}
                        </code>
                      </div>

                      <div className="space-y-0.5">
                        <span className="flex items-center gap-1 text-[11px] uppercase tracking-wide text-slate-400">
                          <Clock className="h-3 w-3" /> Agendamento
                        </span>
                        <code className="inline-block rounded bg-white px-1.5 py-0.5 text-[11px] text-slate-800 ring-1 ring-slate-200">
                          {formatScheduleLabel(pipeline)}
                        </code>
                      </div>

                      <div className="space-y-0.5">
                        <span className="flex items-center gap-1 text-[11px] uppercase tracking-wide text-slate-400">
                          <CalendarClock className="h-3 w-3" /> Próxima Execução
                        </span>
                        <p className="font-medium text-slate-800">
                          {formatDateTime(pipeline.next_run_at)}
                        </p>
                      </div>
                    </div>

                    {activePoll && (
                      <div className="flex items-center justify-between rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-xs text-sky-900">
                        <span className="flex items-center gap-2 font-medium">
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          Run {activePoll.runId.slice(0, 8)}… em {activePoll.status}
                        </span>
                        <Badge variant="info">Polling ativo</Badge>
                      </div>
                    )}

                    <div className="space-y-2">
                      <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">
                        Histórico Recente
                      </p>
                      {recentRuns.length === 0 ? (
                        <p className="text-xs text-slate-400">
                          Nenhuma execução registrada ainda.
                        </p>
                      ) : (
                        <div className="space-y-1.5">
                          {recentRuns.map((run) => (
                            <div
                              key={run.id}
                              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200/80 px-2.5 py-1.5 text-xs"
                            >
                              <div className="flex items-center gap-2">
                                <Badge variant={runStatusVariant(run.status)}>{run.status}</Badge>
                                <span className="text-slate-600">
                                  {run.rows_loaded || run.rows_processed}/{run.rows_extracted} linhas
                                </span>
                                <span className="text-slate-400">· {run.duration_ms} ms</span>
                              </div>
                              <div className="flex items-center gap-2">
                                <span className="text-[11px] text-slate-400">
                                  {formatDateTime(run.started_at)}
                                </span>
                                <Link
                                  href={`/runs/${run.id}`}
                                  className="inline-flex h-6 items-center rounded-md px-2 text-[11px] font-medium text-sky-700 hover:bg-sky-50"
                                >
                                  Detalhes
                                </Link>
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  className="h-6 px-2 text-[11px]"
                                  onClick={() => void openSampleModal(run.id, pipeline.name, 0)}
                                >
                                  <Eye className="h-3 w-3" />
                                  Amostra
                                </Button>
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  </CardContent>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 px-6 py-3">
                  <Button
                    size="sm"
                    disabled={!canTrigger}
                    onClick={() => void handleTrigger(pipeline)}
                    title={
                      !pipeline.is_active
                        ? "Pipeline inativo"
                        : !isAdmin && !pipeline.is_demo_seed
                          ? "Apenas pipelines Demo Seed podem ser executados no Modo Demo"
                          : "Enfileirar execução assíncrona no Worker"
                    }
                  >
                    {activePoll ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Play className="h-3.5 w-3.5" />
                    )}
                    {activePoll ? "Processando…" : "Executar agora"}
                  </Button>

                  <div className="flex items-center gap-1.5">
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={!isAdmin}
                      onClick={() => openEditModal(pipeline)}
                      title={isAdmin ? "Editar pipeline" : "Requer login Admin"}
                    >
                      <Pencil className="h-3.5 w-3.5" />
                      Editar
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={!isAdmin || pipeline.is_demo_seed || deletingId === pipeline.id}
                      onClick={() => void handleDelete(pipeline)}
                      title={
                        !isAdmin
                          ? "Requer login Admin"
                          : pipeline.is_demo_seed
                            ? "Pipelines Demo Seed são protegidos contra exclusão"
                            : "Excluir pipeline customizado"
                      }
                    >
                      {pipeline.is_demo_seed ? (
                        <Lock className="h-3.5 w-3.5 text-slate-400" />
                      ) : (
                        <Trash2 className="h-3.5 w-3.5 text-rose-600" />
                      )}
                      Excluir
                    </Button>
                  </div>
                </div>
              </Card>
            );
          })
        )}
      </div>

      {/* Modal: Processed Sample Viewer */}
      {sampleModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="flex max-h-[85vh] w-full max-w-5xl flex-col rounded-2xl bg-white shadow-xl">
            <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4">
              <div>
                <h2 className="text-lg font-semibold text-slate-900">
                  Amostra de Dados Processados · {sampleModal.pipelineName}
                </h2>
                <p className="text-xs text-slate-500">
                  Run ID: <code>{sampleModal.runId}</code>
                  {sampleModal.data ? ` · ${sampleModal.data.total} registro(s) no PostgreSQL` : ""}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setSampleModal(null)}
                className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100"
                aria-label="Fechar amostra"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            <div className="flex-1 overflow-auto p-6">
              {sampleModal.loading ? (
                <div className="flex items-center justify-center py-12 text-sm text-slate-500">
                  <Loader2 className="mr-2 h-4 w-4 animate-spin" /> Carregando registros processados…
                </div>
              ) : sampleModal.error ? (
                <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
                  {sampleModal.error}
                </div>
              ) : !sampleModal.data || sampleModal.data.items.length === 0 ? (
                <div className="rounded-lg border border-slate-200 bg-slate-50 px-6 py-10 text-center text-sm text-slate-600">
                  Nenhum registro processado encontrado em <code>dataset_processed_records</code>{" "}
                  para esta execução. Execute o pipeline via botão <strong>Executar agora</strong>{" "}
                  para gerar registros reais pelo Worker.
                </div>
              ) : (
                <div className="overflow-x-auto rounded-lg border border-slate-200">
                  <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                    <thead className="bg-slate-50 text-[11px] uppercase text-slate-500">
                      <tr>
                        <th className="px-3 py-2 font-semibold"># Linha</th>
                        <th className="px-3 py-2 font-semibold">Record Key</th>
                        {sampleColumns.map((col) => (
                          <th key={col} className="px-3 py-2 font-semibold">
                            {col}
                          </th>
                        ))}
                        <th className="px-3 py-2 font-semibold">Processado em</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 bg-white">
                      {sampleModal.data.items.map((item) => (
                        <tr key={`${item.row_number}-${item.record_key ?? ""}`} className="hover:bg-slate-50">
                          <td className="whitespace-nowrap px-3 py-2 font-mono text-slate-700">
                            {item.row_number}
                          </td>
                          <td
                            className="max-w-[140px] truncate px-3 py-2 font-mono text-[11px] text-slate-500"
                            title={item.record_key ?? ""}
                          >
                            {item.record_key ? `${item.record_key.slice(0, 12)}…` : "—"}
                          </td>
                          {sampleColumns.map((col) => (
                            <td key={col} className="max-w-[220px] truncate px-3 py-2 text-slate-800">
                              {formatCellValue(item.processed_payload[col])}
                            </td>
                          ))}
                          <td className="whitespace-nowrap px-3 py-2 text-slate-500">
                            {formatDateTime(item.processed_at)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            {sampleModal.data && sampleModal.data.total > SAMPLE_PAGE_SIZE && (
              <div className="flex items-center justify-between border-t border-slate-200 px-6 py-3 text-xs text-slate-600">
                <span>
                  Exibindo {sampleModal.offset + 1}–
                  {Math.min(sampleModal.offset + SAMPLE_PAGE_SIZE, sampleModal.data.total)} de{" "}
                  {sampleModal.data.total}
                </span>
                <div className="flex items-center gap-2">
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={sampleModal.offset === 0}
                    onClick={() =>
                      void openSampleModal(
                        sampleModal.runId,
                        sampleModal.pipelineName,
                        Math.max(sampleModal.offset - SAMPLE_PAGE_SIZE, 0)
                      )
                    }
                  >
                    Anterior
                  </Button>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={sampleModal.offset + SAMPLE_PAGE_SIZE >= sampleModal.data.total}
                    onClick={() =>
                      void openSampleModal(
                        sampleModal.runId,
                        sampleModal.pipelineName,
                        sampleModal.offset + SAMPLE_PAGE_SIZE
                      )
                    }
                  >
                    Próxima
                  </Button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Modal: Admin Create / Edit Pipeline */}
      {formOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="flex max-h-[90vh] w-full max-w-2xl flex-col rounded-2xl bg-white shadow-xl">
            <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4">
              <h2 className="text-lg font-semibold text-slate-900">
                {formState.mode === "create" ? "Novo Pipeline" : "Editar Pipeline"}
              </h2>
              <button
                type="button"
                onClick={() => setFormOpen(false)}
                className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100"
                aria-label="Fechar formulário"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            <form onSubmit={(e) => void handleSubmitForm(e)} className="flex-1 space-y-4 overflow-auto p-6">
              {formError && (
                <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
                  {formError}
                </div>
              )}

              <div className="grid gap-4 sm:grid-cols-2">
                <label className="space-y-1 text-xs font-medium text-slate-700">
                  <span>Nome *</span>
                  <input
                    type="text"
                    required
                    value={formState.name}
                    onChange={(e) => setFormState((s) => ({ ...s, name: e.target.value }))}
                    placeholder="Orders Clean Pipeline"
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
                  />
                </label>

                <label className="space-y-1 text-xs font-medium text-slate-700">
                  <span>Target Dataset *</span>
                  <input
                    type="text"
                    required
                    value={formState.targetDataset}
                    onChange={(e) => setFormState((s) => ({ ...s, targetDataset: e.target.value }))}
                    placeholder="orders_clean_v1"
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
                  />
                </label>
              </div>

              <label className="block space-y-1 text-xs font-medium text-slate-700">
                <span>Descrição</span>
                <input
                  type="text"
                  value={formState.description}
                  onChange={(e) => setFormState((s) => ({ ...s, description: e.target.value }))}
                  placeholder="Normalização e validação Pandera de pedidos"
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
                />
              </label>

              <div className="grid gap-4 sm:grid-cols-3">
                <label className="space-y-1 text-xs font-medium text-slate-700">
                  <span>Fonte de Dados *</span>
                  <select
                    value={formState.sourceId}
                    onChange={(e) => setFormState((s) => ({ ...s, sourceId: e.target.value }))}
                    className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
                  >
                    {sources.map((src) => (
                      <option key={src.id} value={src.id}>
                        {src.name} ({src.source_type})
                      </option>
                    ))}
                  </select>
                </label>

                <label className="space-y-1 text-xs font-medium text-slate-700">
                  <span>Agendamento</span>
                  <select
                    value={formState.scheduleType}
                    onChange={(e) =>
                      setFormState((s) => ({
                        ...s,
                        scheduleType: e.target.value as ScheduleType,
                        scheduleExpr: e.target.value === "manual" ? "" : s.scheduleExpr,
                      }))
                    }
                    className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-slate-900 focus:outline-none"
                  >
                    <option value="manual">Manual</option>
                    <option value="interval">Intervalo (ex.: 15m)</option>
                    <option value="cron">Cron 5 campos</option>
                  </select>
                </label>

                <label className="space-y-1 text-xs font-medium text-slate-700">
                  <span>Expressão</span>
                  <input
                    type="text"
                    disabled={formState.scheduleType === "manual"}
                    value={formState.scheduleExpr}
                    onChange={(e) => setFormState((s) => ({ ...s, scheduleExpr: e.target.value }))}
                    placeholder={
                      formState.scheduleType === "interval"
                        ? "15m"
                        : formState.scheduleType === "cron"
                          ? "*/30 * * * *"
                          : "—"
                    }
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm text-slate-900 disabled:bg-slate-100 focus:border-slate-900 focus:outline-none"
                  />
                </label>
              </div>

              <label className="flex items-center gap-2 text-xs font-medium text-slate-700">
                <input
                  type="checkbox"
                  checked={formState.isActive}
                  onChange={(e) => setFormState((s) => ({ ...s, isActive: e.target.checked }))}
                  className="h-4 w-4 rounded border-slate-300"
                />
                Pipeline ativo (permite disparo manual e agendamento)
              </label>

              <div className="grid gap-4 sm:grid-cols-2">
                <label className="space-y-1 text-xs font-medium text-slate-700">
                  <span>Expected Schema (Pandera JSON)</span>
                  <textarea
                    rows={7}
                    value={formState.expectedSchemaText}
                    onChange={(e) =>
                      setFormState((s) => ({ ...s, expectedSchemaText: e.target.value }))
                    }
                    className="w-full rounded-lg border border-slate-300 p-2.5 font-mono text-xs text-slate-900 focus:border-slate-900 focus:outline-none"
                  />
                </label>

                <label className="space-y-1 text-xs font-medium text-slate-700">
                  <span>Regras de Transformação (JSON)</span>
                  <textarea
                    rows={7}
                    value={formState.transformRulesText}
                    onChange={(e) =>
                      setFormState((s) => ({ ...s, transformRulesText: e.target.value }))
                    }
                    className="w-full rounded-lg border border-slate-300 p-2.5 font-mono text-xs text-slate-900 focus:border-slate-900 focus:outline-none"
                  />
                </label>
              </div>

              <div className="flex items-center justify-end gap-2 border-t border-slate-200 pt-4">
                <Button type="button" variant="outline" onClick={() => setFormOpen(false)}>
                  Cancelar
                </Button>
                <Button type="submit" disabled={submitting}>
                  {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
                  {formState.mode === "create" ? "Criar Pipeline" : "Salvar Alterações"}
                </Button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
