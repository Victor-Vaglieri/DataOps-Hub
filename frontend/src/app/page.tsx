"use client";

import * as React from "react";
import Link from "next/link";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Database,
  Download,
  ExternalLink,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { useAuth } from "@/components/auth-context";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  fetchIncidents,
  fetchOverview,
  fetchRuns,
  fetchTimeseries,
  getReportExportUrl,
  triggerAdminSeed,
  type IncidentItem,
  type OverviewMetrics,
  type PipelineRunItem,
  type TimeseriesBucket,
  type TimeseriesPoint,
} from "@/lib/api";
import { formatDateTime, formatDuration, formatNumber } from "@/lib/utils";

type PeriodOption = "7d" | "14d" | "30d" | "all";

const PERIOD_OPTIONS: Array<{ value: PeriodOption; label: string; days?: number }> = [
  { value: "7d", label: "7d", days: 7 },
  { value: "14d", label: "14d", days: 14 },
  { value: "30d", label: "30d", days: 30 },
  { value: "all", label: "Tudo" },
];

function computePeriodFrom(period: PeriodOption): string | undefined {
  const option = PERIOD_OPTIONS.find((item) => item.value === period);
  if (!option?.days) return undefined;
  const dt = new Date();
  dt.setUTCDate(dt.getUTCDate() - option.days);
  return dt.toISOString();
}

function formatBucketLabel(bucket: string, granularity: TimeseriesBucket): string {
  if (granularity === "hour") {
    // 2026-12-01T10:00:00Z -> 12-01 10h
    const match = bucket.match(/^\d{4}-(\d{2}-\d{2})T(\d{2})/);
    if (match) return `${match[1]} ${match[2]}h`;
  }
  const dayMatch = bucket.match(/^\d{4}-(\d{2})-(\d{2})/);
  if (dayMatch) return `${dayMatch[2]}/${dayMatch[1]}`;
  return bucket;
}

function statusVariant(status: string): "success" | "warning" | "danger" | "secondary" {
  const normalized = status.toUpperCase();
  if (normalized === "SUCCESS") return "success";
  if (normalized === "PARTIAL_SUCCESS") return "warning";
  if (normalized === "FAILED") return "danger";
  return "secondary";
}

function severityVariant(severity: string): "danger" | "warning" | "info" | "secondary" {
  const normalized = severity.toLowerCase();
  if (normalized === "critical" || normalized === "high") return "danger";
  if (normalized === "medium") return "warning";
  if (normalized === "low") return "info";
  return "secondary";
}

export default function OverviewPage() {
  const { mode } = useAuth();
  const [overview, setOverview] = React.useState<OverviewMetrics | null>(null);
  const [timeseries, setTimeseries] = React.useState<TimeseriesPoint[]>([]);
  const [runs, setRuns] = React.useState<PipelineRunItem[]>([]);
  const [incidents, setIncidents] = React.useState<IncidentItem[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [seeding, setSeeding] = React.useState(false);
  const [seedMessage, setSeedMessage] = React.useState<string | null>(null);

  const [period, setPeriod] = React.useState<PeriodOption>("all");
  const [bucket, setBucket] = React.useState<TimeseriesBucket>("day");

  const periodFrom = React.useMemo(() => computePeriodFrom(period), [period]);

  const loadData = React.useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const dateFilter = periodFrom ? { from: periodFrom } : undefined;
      const [overviewRes, timeseriesRes, runsRes, incidentsRes] = await Promise.all([
        fetchOverview(dateFilter),
        fetchTimeseries({ bucket, from: periodFrom }),
        fetchRuns(15),
        fetchIncidents(),
      ]);
      setOverview(overviewRes);
      setTimeseries(timeseriesRes.items);
      setRuns(runsRes.items);
      setIncidents(incidentsRes.items);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Não foi possível carregar os indicadores do DataOps Hub."
      );
    } finally {
      setLoading(false);
    }
  }, [bucket, periodFrom]);

  React.useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleAdminSeed = async () => {
    setSeeding(true);
    setSeedMessage(null);
    try {
      const res = await triggerAdminSeed();
      const totalNew = Object.values(res.created).reduce((acc, v) => acc + v, 0);
      setSeedMessage(
        totalNew === 0
          ? "Seed idempotente verificado: nenhum registro duplicado."
          : `Seed executado com sucesso (${totalNew} registros criados).`
      );
      await loadData();
    } catch (err) {
      setSeedMessage(err instanceof Error ? err.message : "Erro ao executar seed.");
    } finally {
      setSeeding(false);
    }
  };

  const chartData = React.useMemo(
    () =>
      timeseries.map((pt) => ({
        ...pt,
        label: formatBucketLabel(pt.bucket, bucket),
      })),
    [timeseries, bucket]
  );

  const exportJsonUrl = getReportExportUrl("json", periodFrom ? { from: periodFrom } : undefined);
  const exportCsvUrl = getReportExportUrl("csv", periodFrom ? { from: periodFrom } : undefined);
  const openIncidentsList = incidents.filter((item) => item.status.toLowerCase() === "open");

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Overview Operacional</h1>
          <p className="mt-1 text-sm text-slate-600">
            Saúde consolidada dos pipelines, evolução temporal, qualidade Pandera e incidentes ativos.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <a
            href={exportJsonUrl}
            download
            className="inline-flex h-8 items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 text-xs font-medium text-slate-700 hover:bg-slate-100"
          >
            <Download className="h-3.5 w-3.5" />
            Exportar JSON
          </a>
          <a
            href={exportCsvUrl}
            download
            className="inline-flex h-8 items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 text-xs font-medium text-slate-700 hover:bg-slate-100"
          >
            <Download className="h-3.5 w-3.5" />
            Exportar CSV
          </a>
          {mode === "admin" && (
            <Button variant="secondary" size="sm" onClick={handleAdminSeed} disabled={seeding}>
              <Database className="h-4 w-4" />
              {seeding ? "Executando Seed..." : "Executar Seed Idempotente"}
            </Button>
          )}
          <Button variant="outline" size="sm" onClick={() => void loadData()} disabled={loading}>
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            Atualizar
          </Button>
        </div>
      </div>

      {seedMessage && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900">
          {seedMessage}
        </div>
      )}

      {error && (
        <Card className="border-rose-200 bg-rose-50">
          <CardContent className="flex flex-wrap items-center justify-between gap-4 p-5">
            <div className="flex items-start gap-3">
              <ShieldAlert className="mt-0.5 h-5 w-5 text-rose-600" />
              <div>
                <p className="text-sm font-semibold text-rose-900">Falha ao consultar a API</p>
                <p className="text-xs text-rose-700">{error}</p>
              </div>
            </div>
            <Button variant="outline" size="sm" onClick={() => void loadData()}>
              Tentar novamente
            </Button>
          </CardContent>
        </Card>
      )}

      {/* Period & Bucket Selector */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-medium text-slate-600">Período:</span>
          {PERIOD_OPTIONS.map((opt) => (
            <Button
              key={opt.value}
              size="sm"
              variant={period === opt.value ? "default" : "outline"}
              className="h-7 px-2.5 text-xs"
              onClick={() => setPeriod(opt.value)}
            >
              {opt.label}
            </Button>
          ))}
        </div>

        <div className="flex items-center gap-2">
          <span className="text-xs font-medium text-slate-600">Agrupamento:</span>
          <Button
            size="sm"
            variant={bucket === "day" ? "default" : "outline"}
            className="h-7 px-2.5 text-xs"
            onClick={() => setBucket("day")}
          >
            Dia
          </Button>
          <Button
            size="sm"
            variant={bucket === "hour" ? "default" : "outline"}
            className="h-7 px-2.5 text-xs"
            onClick={() => setBucket("hour")}
          >
            Hora
          </Button>
        </div>
      </div>

      {/* KPI Cards */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription className="flex items-center justify-between">
              <span>Execuções Totais</span>
              <Activity className="h-4 w-4 text-slate-400" />
            </CardDescription>
            <CardTitle className="text-2xl">
              {loading ? "—" : formatNumber(overview?.total_runs ?? 0)}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-xs text-slate-500">
              {overview
                ? `${overview.success_count} OK · ${overview.partial_success_count} Parcial · ${overview.failed_count} Falha`
                : "Aguardando métricas SQL..."}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardDescription className="flex items-center justify-between">
              <span>Taxa de Sucesso</span>
              <CheckCircle2 className="h-4 w-4 text-emerald-500" />
            </CardDescription>
            <CardTitle className="text-2xl">
              {loading ? "—" : `${(overview?.success_rate ?? 0).toFixed(1)}%`}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-xs text-slate-500">
              Duração média:{" "}
              <strong>{overview ? formatDuration(overview.avg_duration_ms) : "—"}</strong>
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardDescription className="flex items-center justify-between">
              <span>Registros Processados</span>
              <Clock className="h-4 w-4 text-sky-500" />
            </CardDescription>
            <CardTitle className="text-2xl">
              {loading ? "—" : formatNumber(overview?.total_rows_processed ?? 0)}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-xs text-slate-500">
              Quarentena:{" "}
              <strong className="text-amber-700">
                {formatNumber(overview?.total_rows_quarantined ?? 0)}
              </strong>{" "}
              registros isolados
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardDescription className="flex items-center justify-between">
              <span>Incidentes Abertos</span>
              <AlertTriangle className="h-4 w-4 text-rose-500" />
            </CardDescription>
            <CardTitle className="text-2xl">
              {loading ? "—" : formatNumber(overview?.open_incidents ?? 0)}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <Link
              href="/incidents"
              className="text-xs font-medium text-slate-700 underline-offset-4 hover:underline"
            >
              Ver painel de incidentes →
            </Link>
          </CardContent>
        </Card>
      </div>

      {/* Recharts Analytics Time-Series Section */}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Evolução de Execuções por Status</CardTitle>
            <CardDescription>
              Série temporal agregada em SQL ({bucket === "day" ? "por dia" : "por hora"}).
            </CardDescription>
          </CardHeader>
          <CardContent>
            {loading ? (
              <div className="h-64 animate-pulse rounded-lg bg-slate-100" />
            ) : chartData.length === 0 ? (
              <div className="flex h-64 items-center justify-center text-sm text-slate-500">
                Sem execuções no período selecionado.
              </div>
            ) : (
              <div className="h-64 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={chartData} margin={{ top: 8, right: 12, left: -12, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                    <XAxis dataKey="label" tick={{ fontSize: 11, fill: "#64748b" }} />
                    <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: "#64748b" }} />
                    <Tooltip />
                    <Legend wrapperStyle={{ fontSize: 12 }} />
                    <Bar dataKey="success_count" name="Sucesso" stackId="runs" fill="#10b981" />
                    <Bar
                      dataKey="partial_success_count"
                      name="Parcial"
                      stackId="runs"
                      fill="#f59e0b"
                    />
                    <Bar dataKey="failed_count" name="Falha" stackId="runs" fill="#ef4444" />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Volume Carregado vs. Quarentena</CardTitle>
            <CardDescription>
              Linhas válidas persistidas comparadas aos registros rejeitados pelo Pandera.
            </CardDescription>
          </CardHeader>
          <CardContent>
            {loading ? (
              <div className="h-64 animate-pulse rounded-lg bg-slate-100" />
            ) : chartData.length === 0 ? (
              <div className="flex h-64 items-center justify-center text-sm text-slate-500">
                Sem dados volumétricos no período selecionado.
              </div>
            ) : (
              <div className="h-64 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart data={chartData} margin={{ top: 8, right: 12, left: -12, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                    <XAxis dataKey="label" tick={{ fontSize: 11, fill: "#64748b" }} />
                    <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: "#64748b" }} />
                    <Tooltip />
                    <Legend wrapperStyle={{ fontSize: 12 }} />
                    <Area
                      type="monotone"
                      dataKey="rows_loaded"
                      name="Linhas Carregadas"
                      stroke="#0ea5e9"
                      fill="#bae6fd"
                      fillOpacity={0.5}
                    />
                    <Area
                      type="monotone"
                      dataKey="rows_quarantined"
                      name="Quarentena"
                      stroke="#d97706"
                      fill="#fde68a"
                      fillOpacity={0.6}
                    />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      {/* Main Content Grid: Recent Runs Table + Open Incidents */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>Execuções Recentes</CardTitle>
            <CardDescription>
              Clique em uma execução para inspecionar qualidade, schema drift, quarentena e logs.
            </CardDescription>
          </CardHeader>
          <CardContent>
            {loading ? (
              <div className="space-y-3">
                {[1, 2, 3, 4].map((row) => (
                  <div key={row} className="h-10 animate-pulse rounded-md bg-slate-100" />
                ))}
              </div>
            ) : runs.length === 0 ? (
              <p className="py-8 text-center text-sm text-slate-500">
                Nenhuma execução encontrada. Execute o seed inicial para popular o ambiente demo.
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead>
                    <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                      <th className="pb-2.5 pr-4 font-medium">Pipeline</th>
                      <th className="pb-2.5 pr-4 font-medium">Status</th>
                      <th className="pb-2.5 pr-4 font-medium">Processadas / Quarentena</th>
                      <th className="pb-2.5 pr-4 font-medium">Score</th>
                      <th className="pb-2.5 pr-4 font-medium">Duração</th>
                      <th className="pb-2.5 pr-3 font-medium">Início</th>
                      <th className="pb-2.5 font-medium">Detalhes</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {runs.map((run) => (
                      <tr key={run.id} className="hover:bg-slate-50/70">
                        <td className="py-3 pr-4 font-medium text-slate-900">
                          <Link
                            href={`/runs/${run.id}`}
                            className="hover:text-sky-700 hover:underline"
                          >
                            {run.pipeline_name ?? run.pipeline_id}
                          </Link>
                          {run.schema_drift_detected && (
                            <Badge variant="danger" className="ml-2 text-[10px]">
                              Drift
                            </Badge>
                          )}
                        </td>
                        <td className="py-3 pr-4">
                          <Badge variant={statusVariant(run.status)}>{run.status}</Badge>
                        </td>
                        <td className="py-3 pr-4 text-slate-700">
                          {formatNumber(run.rows_loaded || run.rows_processed)} /{" "}
                          <span
                            className={
                              run.rows_quarantined > 0
                                ? "font-semibold text-amber-700"
                                : "text-slate-400"
                            }
                          >
                            {formatNumber(run.rows_quarantined)}
                          </span>
                        </td>
                        <td className="py-3 pr-4 text-slate-700">
                          {run.quality_score !== null ? `${run.quality_score.toFixed(1)}%` : "—"}
                        </td>
                        <td className="py-3 pr-4 text-slate-600">
                          {formatDuration(run.duration_ms)}
                        </td>
                        <td className="py-3 pr-3 text-xs text-slate-500">
                          {formatDateTime(run.started_at)}
                        </td>
                        <td className="py-3">
                          <Link
                            href={`/runs/${run.id}`}
                            className="inline-flex items-center gap-1 text-xs font-medium text-sky-700 hover:underline"
                          >
                            Abrir
                            <ExternalLink className="h-3 w-3" />
                          </Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Incidentes Abertos</CardTitle>
            <CardDescription>Alertas ativos aguardando triagem operacional.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {loading ? (
              <div className="space-y-3">
                {[1, 2].map((item) => (
                  <div key={item} className="h-20 animate-pulse rounded-lg bg-slate-100" />
                ))}
              </div>
            ) : openIncidentsList.length === 0 ? (
              <p className="py-6 text-center text-sm text-slate-500">
                Nenhum incidente aberto no momento.
              </p>
            ) : (
              openIncidentsList.map((inc) => (
                <div
                  key={inc.id}
                  className="rounded-lg border border-slate-200 bg-slate-50/60 p-3.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <Badge variant={severityVariant(inc.severity)}>
                        {inc.severity.toUpperCase()}
                      </Badge>
                      <Badge variant="secondary">{inc.category}</Badge>
                    </div>
                    <span className="text-[11px] text-slate-500">
                      {formatDateTime(inc.opened_at)}
                    </span>
                  </div>
                  <p className="mt-2 text-sm font-semibold text-slate-900">{inc.title}</p>
                  <p className="mt-1 text-xs text-slate-600">{inc.description}</p>
                  <div className="mt-2 flex items-center justify-between gap-2 text-[11px]">
                    <span className="font-medium text-slate-500">
                      Pipeline: {inc.pipeline_name ?? "—"}
                    </span>
                    {inc.pipeline_run_id && (
                      <Link
                        href={`/runs/${inc.pipeline_run_id}`}
                        className="font-medium text-sky-700 hover:underline"
                      >
                        Ver execução →
                      </Link>
                    )}
                  </div>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
