"use client";

import * as React from "react";
import Link from "next/link";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Database,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";

import { useAuth } from "@/components/auth-context";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  fetchIncidents,
  fetchOverview,
  fetchRuns,
  triggerAdminSeed,
  type IncidentItem,
  type OverviewMetrics,
  type PipelineRunItem,
} from "@/lib/api";
import { formatDateTime, formatDuration, formatNumber } from "@/lib/utils";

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
  const [runs, setRuns] = React.useState<PipelineRunItem[]>([]);
  const [incidents, setIncidents] = React.useState<IncidentItem[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [seeding, setSeeding] = React.useState(false);
  const [seedMessage, setSeedMessage] = React.useState<string | null>(null);

  const loadData = React.useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [overviewRes, runsRes, incidentsRes] = await Promise.all([
        fetchOverview(),
        fetchRuns(15),
        fetchIncidents(),
      ]);
      setOverview(overviewRes);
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
  }, []);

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

  const openIncidentsList = incidents.filter((item) => item.status.toLowerCase() === "open");

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Overview Operacional</h1>
          <p className="mt-1 text-sm text-slate-600">
            Saúde consolidada dos pipelines, qualidade de dados e incidentes ativos.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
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

      {/* Main Content Grid: Recent Runs Table + Open Incidents */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>Execuções Recentes</CardTitle>
            <CardDescription>
              Últimas execuções registradas em PostgreSQL com contagens de processamento e quarentena.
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
                      <th className="pb-2.5 font-medium">Início</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {runs.map((run) => (
                      <tr key={run.id} className="hover:bg-slate-50/70">
                        <td className="py-3 pr-4 font-medium text-slate-900">
                          {run.pipeline_name ?? run.pipeline_id}
                        </td>
                        <td className="py-3 pr-4">
                          <Badge variant={statusVariant(run.status)}>{run.status}</Badge>
                        </td>
                        <td className="py-3 pr-4 text-slate-700">
                          {formatNumber(run.rows_processed)} /{" "}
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
                        <td className="py-3 text-xs text-slate-500">
                          {formatDateTime(run.started_at)}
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
            <CardDescription>
              Alertas ativos aguardando triagem operacional.
            </CardDescription>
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
                    <Badge variant={severityVariant(inc.severity)}>
                      {inc.severity.toUpperCase()}
                    </Badge>
                    <span className="text-[11px] text-slate-500">
                      {formatDateTime(inc.opened_at)}
                    </span>
                  </div>
                  <p className="mt-2 text-sm font-semibold text-slate-900">{inc.title}</p>
                  <p className="mt-1 text-xs text-slate-600">{inc.description}</p>
                  {inc.pipeline_name && (
                    <p className="mt-2 text-[11px] font-medium text-slate-500">
                      Pipeline: {inc.pipeline_name}
                    </p>
                  )}
                </div>
              ))
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
