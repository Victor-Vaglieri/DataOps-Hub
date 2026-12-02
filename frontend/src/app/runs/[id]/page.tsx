"use client";

import * as React from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  FileWarning,
  Layers,
  Loader2,
  RefreshCw,
  ScrollText,
  ShieldAlert,
  Table2,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  fetchRun,
  fetchRunLogs,
  fetchRunProcessedSample,
  fetchRunQuality,
  fetchRunQuarantine,
  type PipelineRunDetail,
  type ProcessedSampleResponse,
  type QualityReportItem,
  type QuarantineListResponse,
  type RunLogListResponse,
} from "@/lib/api";
import { formatDateTime, formatDuration, formatNumber } from "@/lib/utils";

type TabId = "quality" | "quarantine" | "logs" | "sample";

const QUARANTINE_PAGE_SIZE = 15;
const LOGS_PAGE_SIZE = 50;
const SAMPLE_PAGE_SIZE = 20;

const RULE_TYPE_OPTIONS = [
  { value: "", label: "Todas as regras" },
  { value: "not_null", label: "not_null" },
  { value: "duplicate", label: "duplicate" },
  { value: "type_mismatch", label: "type_mismatch" },
  { value: "format", label: "format" },
  { value: "consistency", label: "consistency" },
  { value: "schema_drift", label: "schema_drift" },
];

const LOG_LEVEL_OPTIONS = [
  { value: "", label: "Todos os níveis" },
  { value: "INFO", label: "INFO" },
  { value: "WARNING", label: "WARNING" },
  { value: "ERROR", label: "ERROR" },
];

function statusVariant(status: string): "success" | "warning" | "danger" | "info" | "secondary" {
  const normalized = status.toUpperCase();
  if (normalized === "SUCCESS") return "success";
  if (normalized === "PARTIAL_SUCCESS") return "warning";
  if (normalized === "FAILED") return "danger";
  if (normalized === "RUNNING" || normalized === "PENDING") return "info";
  return "secondary";
}

function logLevelVariant(level: string): "danger" | "warning" | "info" | "secondary" {
  const normalized = level.toUpperCase();
  if (normalized === "ERROR") return "danger";
  if (normalized === "WARNING" || normalized === "WARN") return "warning";
  if (normalized === "INFO") return "info";
  return "secondary";
}

function severityVariant(severity: string): "danger" | "warning" | "info" | "secondary" {
  const normalized = severity.toLowerCase();
  if (normalized === "critical" || normalized === "high") return "danger";
  if (normalized === "medium") return "warning";
  if (normalized === "low") return "info";
  return "secondary";
}

function formatCellValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export default function RunDetailPage() {
  const params = useParams<{ id: string }>();
  const runId = typeof params?.id === "string" ? params.id : "";

  const [activeTab, setActiveTab] = React.useState<TabId>("quality");
  const [runDetail, setRunDetail] = React.useState<PipelineRunDetail | null>(null);
  const [quality, setQuality] = React.useState<QualityReportItem | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  // Quarantine tab state
  const [quarantine, setQuarantine] = React.useState<QuarantineListResponse | null>(null);
  const [quarantineRuleType, setQuarantineRuleType] = React.useState("");
  const [quarantineOffset, setQuarantineOffset] = React.useState(0);
  const [quarantineLoading, setQuarantineLoading] = React.useState(false);

  // Logs tab state
  const [logs, setLogs] = React.useState<RunLogListResponse | null>(null);
  const [logLevel, setLogLevel] = React.useState("");
  const [logsOffset, setLogsOffset] = React.useState(0);
  const [logsLoading, setLogsLoading] = React.useState(false);

  // Processed sample tab state
  const [sample, setSample] = React.useState<ProcessedSampleResponse | null>(null);
  const [sampleOffset, setSampleOffset] = React.useState(0);
  const [sampleLoading, setSampleLoading] = React.useState(false);

  const loadRunOverview = React.useCallback(async () => {
    if (!runId) return;
    setLoading(true);
    setError(null);
    try {
      const detail = await fetchRun(runId);
      setRunDetail(detail);
      if (detail.quality_report) {
        setQuality(detail.quality_report);
      } else {
        try {
          const report = await fetchRunQuality(runId);
          setQuality(report);
        } catch (err) {
          if (err instanceof ApiError && err.status === 404) {
            setQuality(null);
          } else {
            throw err;
          }
        }
      }
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Não foi possível carregar os detalhes da execução."
      );
    } finally {
      setLoading(false);
    }
  }, [runId]);

  const loadQuarantine = React.useCallback(async () => {
    if (!runId) return;
    setQuarantineLoading(true);
    try {
      const res = await fetchRunQuarantine(runId, {
        ruleType: quarantineRuleType || undefined,
        limit: QUARANTINE_PAGE_SIZE,
        offset: quarantineOffset,
      });
      setQuarantine(res);
    } catch {
      setQuarantine(null);
    } finally {
      setQuarantineLoading(false);
    }
  }, [runId, quarantineRuleType, quarantineOffset]);

  const loadLogs = React.useCallback(async () => {
    if (!runId) return;
    setLogsLoading(true);
    try {
      const res = await fetchRunLogs(runId, {
        level: logLevel || undefined,
        limit: LOGS_PAGE_SIZE,
        offset: logsOffset,
      });
      setLogs(res);
    } catch {
      setLogs(null);
    } finally {
      setLogsLoading(false);
    }
  }, [runId, logLevel, logsOffset]);

  const loadSample = React.useCallback(async () => {
    if (!runId) return;
    setSampleLoading(true);
    try {
      const res = await fetchRunProcessedSample(runId, SAMPLE_PAGE_SIZE, sampleOffset);
      setSample(res);
    } catch {
      setSample(null);
    } finally {
      setSampleLoading(false);
    }
  }, [runId, sampleOffset]);

  React.useEffect(() => {
    void loadRunOverview();
  }, [loadRunOverview]);

  React.useEffect(() => {
    void loadQuarantine();
  }, [loadQuarantine]);

  React.useEffect(() => {
    void loadLogs();
  }, [loadLogs]);

  React.useEffect(() => {
    void loadSample();
  }, [loadSample]);

  const handleRefreshAll = () => {
    void Promise.all([loadRunOverview(), loadQuarantine(), loadLogs(), loadSample()]);
  };

  const sampleColumns = React.useMemo(() => {
    if (!sample?.items?.length) return [];
    const cols = new Set<string>();
    for (const item of sample.items) {
      for (const key of Object.keys(item.processed_payload || {})) {
        cols.add(key);
      }
    }
    return Array.from(cols);
  }, [sample]);

  const driftDetails = quality?.schema_drift_details;
  const addedCols = driftDetails?.added_columns ?? [];
  const missingCols = driftDetails?.missing_columns ?? [];
  const typeChanges = driftDetails?.type_changes ?? [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="space-y-1">
          <Link
            href="/"
            className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-600 hover:text-slate-900"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Voltar ao Overview
          </Link>
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-2xl font-bold tracking-tight text-slate-900">
              {runDetail?.pipeline_name ?? "Detalhe da Execução"}
            </h1>
            {runDetail && (
              <Badge variant={statusVariant(runDetail.status)}>{runDetail.status}</Badge>
            )}
            {runDetail?.schema_drift_detected && (
              <Badge variant="danger">Schema Drift Detectado</Badge>
            )}
          </div>
          <p className="text-xs text-slate-500">
            Run ID: <code className="rounded bg-slate-100 px-1.5 py-0.5">{runId}</code>
            {runDetail
              ? ` · Trigger: ${runDetail.trigger_type} · Tentativa #${runDetail.attempt} · Início: ${formatDateTime(runDetail.started_at)}`
              : ""}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href={`/assistant?run_id=${encodeURIComponent(runId)}`}
            className="inline-flex h-8 items-center gap-1.5 rounded-md border border-sky-200 bg-sky-50 px-3 text-xs font-medium text-sky-900 hover:bg-sky-100"
          >
            Investigar com Assistente IA
          </Link>
          <Button variant="outline" size="sm" onClick={handleRefreshAll} disabled={loading}>
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            Atualizar
          </Button>
        </div>
      </div>

      {error && (
        <Card className="border-rose-200 bg-rose-50">
          <CardContent className="flex items-start gap-3 p-5">
            <ShieldAlert className="mt-0.5 h-5 w-5 text-rose-600" />
            <div>
              <p className="text-sm font-semibold text-rose-900">Erro ao carregar execução</p>
              <p className="text-xs text-rose-700">{error}</p>
            </div>
          </CardContent>
        </Card>
      )}

      {runDetail?.error_summary && (
        <div
          className={`rounded-lg border px-4 py-3 text-sm ${
            runDetail.status === "FAILED"
              ? "border-rose-200 bg-rose-50 text-rose-900"
              : "border-amber-200 bg-amber-50 text-amber-900"
          }`}
        >
          <strong>Resumo:</strong> {runDetail.error_summary}
        </div>
      )}

      {/* Summary KPIs */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Extraídas</CardDescription>
            <CardTitle className="text-xl">
              {loading ? "—" : formatNumber(runDetail?.rows_extracted ?? 0)}
            </CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Carregadas</CardDescription>
            <CardTitle className="text-xl text-emerald-700">
              {loading ? "—" : formatNumber(runDetail?.rows_loaded ?? 0)}
            </CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Quarentena</CardDescription>
            <CardTitle className="text-xl text-amber-700">
              {loading ? "—" : formatNumber(runDetail?.rows_quarantined ?? 0)}
            </CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Quality Score</CardDescription>
            <CardTitle className="text-xl">
              {loading
                ? "—"
                : runDetail?.quality_score !== null && runDetail?.quality_score !== undefined
                  ? `${runDetail.quality_score.toFixed(1)}%`
                  : "—"}
            </CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Duração</CardDescription>
            <CardTitle className="text-xl">
              {loading ? "—" : formatDuration(runDetail?.duration_ms ?? 0)}
            </CardTitle>
          </CardHeader>
        </Card>
      </div>

      {/* Linked Incidents Banner */}
      {runDetail && runDetail.incidents.length > 0 && (
        <Card className="border-amber-200 bg-amber-50/40">
          <CardHeader className="pb-3">
            <CardTitle className="flex items-center gap-2 text-base">
              <AlertTriangle className="h-4 w-4 text-amber-600" />
              Incidentes Vinculados ({runDetail.incidents.length})
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-2">
            {runDetail.incidents.map((inc) => (
              <div
                key={inc.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-200/80 bg-white px-3 py-2 text-xs"
              >
                <div className="space-y-0.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant={severityVariant(inc.severity)}>
                      {inc.severity.toUpperCase()}
                    </Badge>
                    <Badge variant="secondary">{inc.category}</Badge>
                    <span className="font-semibold text-slate-900">{inc.title}</span>
                  </div>
                  <p className="text-slate-600">{inc.description}</p>
                </div>
                <div className="flex items-center gap-2">
                  <Badge variant={inc.status === "resolved" ? "success" : "warning"}>
                    {inc.status.toUpperCase()}
                  </Badge>
                  <Link
                    href="/incidents"
                    className="font-medium text-slate-700 underline-offset-4 hover:underline"
                  >
                    Triagem →
                  </Link>
                </div>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {/* Tab Navigation */}
      <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-2">
        <Button
          variant={activeTab === "quality" ? "default" : "ghost"}
          size="sm"
          onClick={() => setActiveTab("quality")}
        >
          <Layers className="h-4 w-4" />
          Qualidade &amp; Schema Drift
        </Button>
        <Button
          variant={activeTab === "quarantine" ? "default" : "ghost"}
          size="sm"
          onClick={() => setActiveTab("quarantine")}
        >
          <FileWarning className="h-4 w-4" />
          Quarentena ({quarantine?.total ?? runDetail?.rows_quarantined ?? 0})
        </Button>
        <Button
          variant={activeTab === "logs" ? "default" : "ghost"}
          size="sm"
          onClick={() => setActiveTab("logs")}
        >
          <ScrollText className="h-4 w-4" />
          Logs Estruturados ({logs?.total ?? 0})
        </Button>
        <Button
          variant={activeTab === "sample" ? "default" : "ghost"}
          size="sm"
          onClick={() => setActiveTab("sample")}
        >
          <Table2 className="h-4 w-4" />
          Amostra Processada ({sample?.total ?? 0})
        </Button>
      </div>

      {/* Tab 1: Quality & Schema Drift */}
      {activeTab === "quality" && (
        <div className="grid gap-6 lg:grid-cols-2">
          <Card>
            <CardHeader>
              <CardTitle>Resumo de Qualidade (Pandera)</CardTitle>
              <CardDescription>
                Distribuição de violações detectadas durante a validação declarativa.
              </CardDescription>
            </CardHeader>
            <CardContent>
              {!quality ? (
                <p className="py-6 text-sm text-slate-500">
                  Relatório de qualidade ainda não disponível para esta execução.
                </p>
              ) : (
                <div className="space-y-4">
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                    <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                      <p className="text-[11px] uppercase text-slate-500">Duplicados</p>
                      <p className="mt-1 text-lg font-bold text-slate-900">
                        {formatNumber(quality.duplicate_rows)}
                      </p>
                    </div>
                    <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                      <p className="text-[11px] uppercase text-slate-500">Nulos</p>
                      <p className="mt-1 text-lg font-bold text-slate-900">
                        {formatNumber(quality.null_violations)}
                      </p>
                    </div>
                    <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                      <p className="text-[11px] uppercase text-slate-500">Tipo / Formato</p>
                      <p className="mt-1 text-lg font-bold text-slate-900">
                        {formatNumber(quality.type_violations)}
                      </p>
                    </div>
                    <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                      <p className="text-[11px] uppercase text-slate-500">Consistência</p>
                      <p className="mt-1 text-lg font-bold text-slate-900">
                        {formatNumber(quality.consistency_violations)}
                      </p>
                    </div>
                  </div>

                  <div>
                    <p className="mb-1.5 text-xs font-semibold text-slate-700">
                      Resultados por Regra (JSON)
                    </p>
                    <pre className="max-h-56 overflow-auto rounded-lg border border-slate-200 bg-slate-900 p-3 text-xs text-slate-100">
                      {JSON.stringify(quality.rule_results_json, null, 2)}
                    </pre>
                  </div>
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between gap-2">
                <span>Diagnóstico de Schema Drift</span>
                {quality?.schema_drift_detected ? (
                  <Badge variant="danger">Drift Detectado</Badge>
                ) : (
                  <Badge variant="success">Contrato Íntegro</Badge>
                )}
              </CardTitle>
              <CardDescription>
                Comparação entre colunas/tipos recebidos e o contrato esperado do pipeline.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              {!quality || !quality.schema_drift_detected ? (
                <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-900">
                  <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                  Nenhuma divergência estrutural (colunas adicionadas, ausentes ou tipos) detectada.
                </div>
              ) : (
                <>
                  <div className="space-y-2">
                    <p className="text-xs font-semibold text-slate-700">
                      Colunas Ausentes ({missingCols.length})
                    </p>
                    {missingCols.length === 0 ? (
                      <p className="text-xs text-slate-400">Nenhuma coluna obrigatória ausente.</p>
                    ) : (
                      <div className="flex flex-wrap gap-1.5">
                        {missingCols.map((col) => (
                          <Badge key={col} variant="danger">
                            - {col}
                          </Badge>
                        ))}
                      </div>
                    )}
                  </div>

                  <div className="space-y-2">
                    <p className="text-xs font-semibold text-slate-700">
                      Colunas Adicionadas ({addedCols.length})
                    </p>
                    {addedCols.length === 0 ? (
                      <p className="text-xs text-slate-400">Nenhuma coluna inesperada adicionada.</p>
                    ) : (
                      <div className="flex flex-wrap gap-1.5">
                        {addedCols.map((col) => (
                          <Badge key={col} variant="warning">
                            + {col}
                          </Badge>
                        ))}
                      </div>
                    )}
                  </div>

                  <div className="space-y-2">
                    <p className="text-xs font-semibold text-slate-700">
                      Mudanças de Tipo ({typeChanges.length})
                    </p>
                    {typeChanges.length === 0 ? (
                      <p className="text-xs text-slate-400">Nenhuma mudança de tipo.</p>
                    ) : (
                      <div className="overflow-x-auto rounded-lg border border-slate-200">
                        <table className="w-full text-left text-xs">
                          <thead className="bg-slate-50 text-slate-500">
                            <tr>
                              <th className="px-3 py-2">Coluna</th>
                              <th className="px-3 py-2">Esperado</th>
                              <th className="px-3 py-2">Encontrado</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-slate-100">
                            {typeChanges.map((change) => (
                              <tr key={change.column}>
                                <td className="px-3 py-2 font-mono font-medium text-slate-900">
                                  {change.column}
                                </td>
                                <td className="px-3 py-2 font-mono text-emerald-700">
                                  {change.expected_type}
                                </td>
                                <td className="px-3 py-2 font-mono text-rose-700">
                                  {change.actual_type}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                </>
              )}
            </CardContent>
          </Card>
        </div>
      )}

      {/* Tab 2: Quarantine Records */}
      {activeTab === "quarantine" && (
        <Card>
          <CardHeader className="flex flex-wrap flex-row items-center justify-between gap-4">
            <div>
              <CardTitle>Registros em Quarentena</CardTitle>
              <CardDescription>
                Linhas rejeitadas rastreáveis pelo número da linha original em{" "}
                <code>dataset_raw_records</code>.
              </CardDescription>
            </div>
            <div className="flex items-center gap-2">
              <label htmlFor="rule-type-filter" className="text-xs font-medium text-slate-600">
                Regra:
              </label>
              <select
                id="rule-type-filter"
                value={quarantineRuleType}
                onChange={(e) => {
                  setQuarantineRuleType(e.target.value);
                  setQuarantineOffset(0);
                }}
                className="rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700"
              >
                {RULE_TYPE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
          </CardHeader>
          <CardContent>
            {quarantineLoading ? (
              <div className="flex items-center justify-center py-10 text-sm text-slate-500">
                <Loader2 className="mr-2 h-4 w-4 animate-spin" /> Carregando quarentena…
              </div>
            ) : !quarantine || quarantine.items.length === 0 ? (
              <p className="py-8 text-center text-sm text-slate-500">
                Nenhum registro em quarentena para os filtros aplicados.
              </p>
            ) : (
              <div className="space-y-4">
                <div className="overflow-x-auto rounded-lg border border-slate-200">
                  <table className="w-full text-left text-xs">
                    <thead className="bg-slate-50 text-[11px] uppercase text-slate-500">
                      <tr>
                        <th className="px-3 py-2.5 font-semibold">Linha</th>
                        <th className="px-3 py-2.5 font-semibold">Regra</th>
                        <th className="px-3 py-2.5 font-semibold">Coluna</th>
                        <th className="px-3 py-2.5 font-semibold">Motivo</th>
                        <th className="px-3 py-2.5 font-semibold">Snapshot Original</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 bg-white">
                      {quarantine.items.map((item) => (
                        <tr key={item.id} className="align-top hover:bg-slate-50/70">
                          <td className="whitespace-nowrap px-3 py-2.5 font-mono font-semibold text-slate-900">
                            #{item.row_number}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2.5">
                            <Badge variant="warning">{item.rule_type}</Badge>
                          </td>
                          <td className="whitespace-nowrap px-3 py-2.5 font-mono text-slate-700">
                            {item.column_name ?? "—"}
                          </td>
                          <td className="max-w-xs px-3 py-2.5 text-slate-700">{item.reason}</td>
                          <td className="max-w-md px-3 py-2.5">
                            <pre className="overflow-x-auto rounded bg-slate-100 px-2 py-1 text-[11px] text-slate-800">
                              {JSON.stringify(item.raw_snapshot)}
                            </pre>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {quarantine.total > QUARANTINE_PAGE_SIZE && (
                  <div className="flex items-center justify-between text-xs text-slate-600">
                    <span>
                      Exibindo {quarantineOffset + 1}–
                      {Math.min(quarantineOffset + QUARANTINE_PAGE_SIZE, quarantine.total)} de{" "}
                      {quarantine.total}
                    </span>
                    <div className="flex items-center gap-2">
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={quarantineOffset === 0}
                        onClick={() =>
                          setQuarantineOffset((prev) => Math.max(prev - QUARANTINE_PAGE_SIZE, 0))
                        }
                      >
                        Anterior
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={quarantineOffset + QUARANTINE_PAGE_SIZE >= quarantine.total}
                        onClick={() => setQuarantineOffset((prev) => prev + QUARANTINE_PAGE_SIZE)}
                      >
                        Próxima
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {/* Tab 3: Structured Logs */}
      {activeTab === "logs" && (
        <Card>
          <CardHeader className="flex flex-wrap flex-row items-center justify-between gap-4">
            <div>
              <CardTitle>Logs Estruturados da Execução</CardTitle>
              <CardDescription>
                Eventos sanitizados registrados por etapa do worker (extract, quality, load, complete).
              </CardDescription>
            </div>
            <div className="flex items-center gap-2">
              <label htmlFor="log-level-filter" className="text-xs font-medium text-slate-600">
                Nível:
              </label>
              <select
                id="log-level-filter"
                value={logLevel}
                onChange={(e) => {
                  setLogLevel(e.target.value);
                  setLogsOffset(0);
                }}
                className="rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700"
              >
                {LOG_LEVEL_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
          </CardHeader>
          <CardContent>
            {logsLoading ? (
              <div className="flex items-center justify-center py-10 text-sm text-slate-500">
                <Loader2 className="mr-2 h-4 w-4 animate-spin" /> Carregando logs…
              </div>
            ) : !logs || logs.items.length === 0 ? (
              <p className="py-8 text-center text-sm text-slate-500">
                Nenhum log encontrado para o filtro selecionado.
              </p>
            ) : (
              <div className="space-y-2.5">
                {logs.items.map((entry) => (
                  <div
                    key={entry.id}
                    className="rounded-lg border border-slate-200 bg-slate-50/60 p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Badge variant={logLevelVariant(entry.level)}>
                          {entry.level.toUpperCase()}
                        </Badge>
                        <span className="rounded bg-slate-200/80 px-1.5 py-0.5 font-mono text-[11px] text-slate-700">
                          {entry.stage}
                        </span>
                      </div>
                      <span className="text-[11px] text-slate-500">
                        {formatDateTime(entry.logged_at)}
                      </span>
                    </div>
                    <p className="mt-2 font-medium text-slate-900">{entry.message}</p>
                    {entry.context_json && Object.keys(entry.context_json).length > 0 && (
                      <pre className="mt-2 overflow-x-auto rounded bg-white p-2 text-[11px] text-slate-700">
                        {JSON.stringify(entry.context_json)}
                      </pre>
                    )}
                  </div>
                ))}

                {logs.total > LOGS_PAGE_SIZE && (
                  <div className="flex items-center justify-between pt-2 text-xs text-slate-600">
                    <span>
                      Exibindo {logsOffset + 1}–{Math.min(logsOffset + LOGS_PAGE_SIZE, logs.total)}{" "}
                      de {logs.total}
                    </span>
                    <div className="flex items-center gap-2">
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={logsOffset === 0}
                        onClick={() => setLogsOffset((prev) => Math.max(prev - LOGS_PAGE_SIZE, 0))}
                      >
                        Anterior
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={logsOffset + LOGS_PAGE_SIZE >= logs.total}
                        onClick={() => setLogsOffset((prev) => prev + LOGS_PAGE_SIZE)}
                      >
                        Próxima
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {/* Tab 4: Processed Sample */}
      {activeTab === "sample" && (
        <Card>
          <CardHeader>
            <CardTitle>Amostra Processada</CardTitle>
            <CardDescription>
              Registros válidos persistidos em <code>dataset_processed_records</code>.
            </CardDescription>
          </CardHeader>
          <CardContent>
            {sampleLoading ? (
              <div className="flex items-center justify-center py-10 text-sm text-slate-500">
                <Loader2 className="mr-2 h-4 w-4 animate-spin" /> Carregando amostra processada…
              </div>
            ) : !sample || sample.items.length === 0 ? (
              <p className="py-8 text-center text-sm text-slate-500">
                Nenhum registro processado encontrado para esta execução.
              </p>
            ) : (
              <div className="space-y-4">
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
                      {sample.items.map((item) => (
                        <tr key={`${item.row_number}-${item.record_key ?? ""}`}>
                          <td className="whitespace-nowrap px-3 py-2 font-mono text-slate-700">
                            {item.row_number}
                          </td>
                          <td className="max-w-[140px] truncate px-3 py-2 font-mono text-[11px] text-slate-500">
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

                {sample.total > SAMPLE_PAGE_SIZE && (
                  <div className="flex items-center justify-between text-xs text-slate-600">
                    <span>
                      Exibindo {sampleOffset + 1}–
                      {Math.min(sampleOffset + SAMPLE_PAGE_SIZE, sample.total)} de {sample.total}
                    </span>
                    <div className="flex items-center gap-2">
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={sampleOffset === 0}
                        onClick={() =>
                          setSampleOffset((prev) => Math.max(prev - SAMPLE_PAGE_SIZE, 0))
                        }
                      >
                        Anterior
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={sampleOffset + SAMPLE_PAGE_SIZE >= sample.total}
                        onClick={() => setSampleOffset((prev) => prev + SAMPLE_PAGE_SIZE)}
                      >
                        Próxima
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
