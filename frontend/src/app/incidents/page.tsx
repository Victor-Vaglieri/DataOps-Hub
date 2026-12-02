"use client";

import * as React from "react";
import Link from "next/link";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  ExternalLink,
  Loader2,
  Lock,
  RefreshCw,
  RotateCcw,
} from "lucide-react";

import { useAuth } from "@/components/auth-context";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  fetchIncidents,
  updateIncident,
  type IncidentItem,
  type IncidentStatus,
} from "@/lib/api";
import { formatDateTime } from "@/lib/utils";

const STATUS_FILTERS = [
  { value: "", label: "Todos os status" },
  { value: "open", label: "Aberto" },
  { value: "acknowledged", label: "Reconhecido" },
  { value: "resolved", label: "Resolvido" },
];

const SEVERITY_FILTERS = [
  { value: "", label: "Todas severidades" },
  { value: "critical", label: "Critical" },
  { value: "high", label: "High" },
  { value: "medium", label: "Medium" },
  { value: "low", label: "Low" },
];

const CATEGORY_FILTERS = [
  { value: "", label: "Todas categorias" },
  { value: "data_quality", label: "data_quality" },
  { value: "schema_drift", label: "schema_drift" },
  { value: "pipeline_failure", label: "pipeline_failure" },
];

function severityBadge(severity: string): "danger" | "warning" | "info" | "secondary" {
  const normalized = severity.toLowerCase();
  if (normalized === "critical" || normalized === "high") return "danger";
  if (normalized === "medium") return "warning";
  if (normalized === "low") return "info";
  return "secondary";
}

function statusBadge(status: string): "danger" | "warning" | "success" | "secondary" {
  const normalized = status.toLowerCase();
  if (normalized === "open") return "danger";
  if (normalized === "acknowledged") return "warning";
  if (normalized === "resolved") return "success";
  return "secondary";
}

function statusLabel(status: string): string {
  const normalized = status.toLowerCase();
  if (normalized === "open") return "ABERTO";
  if (normalized === "acknowledged") return "RECONHECIDO";
  if (normalized === "resolved") return "RESOLVIDO";
  return normalized.toUpperCase();
}

export default function IncidentsPage() {
  const { mode } = useAuth();
  const isAdmin = mode === "admin";

  const [incidents, setIncidents] = React.useState<IncidentItem[]>([]);
  const [total, setTotal] = React.useState(0);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [feedback, setFeedback] = React.useState<string | null>(null);

  // Filters
  const [statusFilter, setStatusFilter] = React.useState("");
  const [severityFilter, setSeverityFilter] = React.useState("");
  const [categoryFilter, setCategoryFilter] = React.useState("");

  // Per-incident mutation state & root cause draft
  const [updatingId, setUpdatingId] = React.useState<string | null>(null);
  const [resolvingId, setResolvingId] = React.useState<string | null>(null);
  const [rootCauseDraft, setRootCauseDraft] = React.useState("");

  const loadIncidents = React.useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchIncidents({
        status: statusFilter || undefined,
        severity: severityFilter || undefined,
        category: categoryFilter || undefined,
        limit: 100,
      });
      setIncidents(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Erro ao carregar incidentes.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter, severityFilter, categoryFilter]);

  React.useEffect(() => {
    void loadIncidents();
  }, [loadIncidents]);

  const handleTransition = async (
    incidentId: string,
    nextStatus: IncidentStatus,
    rootCause?: string
  ) => {
    setUpdatingId(incidentId);
    setError(null);
    setFeedback(null);
    try {
      const payload =
        rootCause !== undefined
          ? { status: nextStatus, root_cause: rootCause.trim() || null }
          : { status: nextStatus };
      const updated = await updateIncident(incidentId, payload);
      setIncidents((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
      setResolvingId(null);
      setRootCauseDraft("");
      setFeedback(`Incidente atualizado para '${statusLabel(updated.status)}'.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Falha ao atualizar status do incidente.");
    } finally {
      setUpdatingId(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Incidentes</h1>
          <p className="mt-1 text-sm text-slate-600">
            Triagem operacional de alertas gerados por falhas de pipeline, quarentena e schema drift.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {!isAdmin && (
            <Badge variant="warning" className="gap-1">
              <Lock className="h-3 w-3" />
              Modo Demo (Somente Leitura)
            </Badge>
          )}
          <Button variant="outline" size="sm" onClick={() => void loadIncidents()} disabled={loading}>
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            Atualizar
          </Button>
        </div>
      </div>

      {/* Filters Bar */}
      <Card>
        <CardContent className="flex flex-wrap items-center justify-between gap-3 p-4">
          <div className="flex flex-wrap items-center gap-3">
            <select
              aria-label="Filtrar por status"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-700"
            >
              {STATUS_FILTERS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>

            <select
              aria-label="Filtrar por severidade"
              value={severityFilter}
              onChange={(e) => setSeverityFilter(e.target.value)}
              className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-700"
            >
              {SEVERITY_FILTERS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>

            <select
              aria-label="Filtrar por categoria"
              value={categoryFilter}
              onChange={(e) => setCategoryFilter(e.target.value)}
              className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-700"
            >
              {CATEGORY_FILTERS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>

            {(statusFilter || severityFilter || categoryFilter) && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  setStatusFilter("");
                  setSeverityFilter("");
                  setCategoryFilter("");
                }}
              >
                Limpar filtros
              </Button>
            )}
          </div>

          <span className="text-xs text-slate-500">
            {total} incidente{total === 1 ? "" : "s"} encontrado{total === 1 ? "" : "s"}
          </span>
        </CardContent>
      </Card>

      {feedback && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900">
          {feedback}
        </div>
      )}

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      <div className="space-y-3">
        {loading ? (
          [1, 2, 3].map((idx) => (
            <div key={idx} className="h-32 animate-pulse rounded-xl bg-slate-200/70" />
          ))
        ) : incidents.length === 0 ? (
          <Card>
            <CardContent className="p-8 text-center text-sm text-slate-500">
              Nenhum incidente encontrado para os filtros atuais.
            </CardContent>
          </Card>
        ) : (
          incidents.map((incident) => {
            const normalizedStatus = incident.status.toLowerCase();
            const isUpdating = updatingId === incident.id;
            const isResolvingThis = resolvingId === incident.id;

            return (
              <Card key={incident.id}>
                <CardHeader className="pb-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      {normalizedStatus === "resolved" ? (
                        <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                      ) : normalizedStatus === "acknowledged" ? (
                        <Clock className="h-4 w-4 text-amber-600" />
                      ) : (
                        <AlertTriangle className="h-4 w-4 text-rose-600" />
                      )}
                      <CardTitle className="text-base">{incident.title}</CardTitle>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant="secondary">{incident.category}</Badge>
                      <Badge variant={severityBadge(incident.severity)}>
                        {incident.severity.toUpperCase()}
                      </Badge>
                      <Badge variant={statusBadge(incident.status)}>
                        {statusLabel(incident.status)}
                      </Badge>
                    </div>
                  </div>
                  <CardDescription>{incident.description}</CardDescription>
                </CardHeader>

                <CardContent className="space-y-3 text-xs text-slate-500">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-4">
                      <span>
                        Pipeline:{" "}
                        <strong className="text-slate-700">{incident.pipeline_name ?? "—"}</strong>
                      </span>
                      <span>Aberto em: {formatDateTime(incident.opened_at)}</span>
                      {incident.resolved_at && (
                        <span>
                          Resolvido em: {formatDateTime(incident.resolved_at)}
                          {incident.resolved_by_email ? ` por ${incident.resolved_by_email}` : ""}
                        </span>
                      )}
                    </div>

                    {incident.pipeline_run_id && (
                      <Link
                        href={`/runs/${incident.pipeline_run_id}`}
                        className="inline-flex items-center gap-1 font-medium text-slate-700 underline-offset-4 hover:underline"
                      >
                        Ver execução
                        <ExternalLink className="h-3 w-3" />
                      </Link>
                    )}
                  </div>

                  {incident.root_cause && (
                    <div className="rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-slate-700">
                      <strong>Causa raiz:</strong> {incident.root_cause}
                    </div>
                  )}

                  {/* Admin-only lifecycle actions */}
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-3">
                    {!isAdmin ? (
                      <span className="inline-flex items-center gap-1.5 text-[11px] text-slate-400">
                        <Lock className="h-3 w-3" />
                        Faça login como Admin para reconhecer, resolver ou reabrir incidentes.
                      </span>
                    ) : isResolvingThis ? (
                      <div className="flex w-full flex-col gap-2 sm:flex-row sm:items-center">
                        <input
                          type="text"
                          value={rootCauseDraft}
                          onChange={(e) => setRootCauseDraft(e.target.value)}
                          placeholder="Descreva a causa raiz (opcional)…"
                          className="flex-1 rounded-md border border-slate-300 px-3 py-1.5 text-xs text-slate-900"
                        />
                        <div className="flex items-center gap-2">
                          <Button
                            size="sm"
                            disabled={isUpdating}
                            onClick={() =>
                              void handleTransition(incident.id, "resolved", rootCauseDraft)
                            }
                          >
                            {isUpdating ? (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                              <CheckCircle2 className="h-3.5 w-3.5" />
                            )}
                            Confirmar Resolução
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => {
                              setResolvingId(null);
                              setRootCauseDraft("");
                            }}
                          >
                            Cancelar
                          </Button>
                        </div>
                      </div>
                    ) : (
                      <div className="flex flex-wrap items-center gap-2">
                        {normalizedStatus === "open" && (
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={isUpdating}
                            onClick={() => void handleTransition(incident.id, "acknowledged")}
                          >
                            {isUpdating ? (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                              <Clock className="h-3.5 w-3.5" />
                            )}
                            Reconhecer
                          </Button>
                        )}
                        {normalizedStatus !== "resolved" && (
                          <Button
                            variant="default"
                            size="sm"
                            disabled={isUpdating}
                            onClick={() => {
                              setResolvingId(incident.id);
                              setRootCauseDraft(incident.root_cause ?? "");
                            }}
                          >
                            <CheckCircle2 className="h-3.5 w-3.5" />
                            Resolver
                          </Button>
                        )}
                        {normalizedStatus !== "open" && (
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={isUpdating}
                            onClick={() => void handleTransition(incident.id, "open")}
                          >
                            {isUpdating ? (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                              <RotateCcw className="h-3.5 w-3.5" />
                            )}
                            Reabrir
                          </Button>
                        )}
                      </div>
                    )}
                  </div>
                </CardContent>
              </Card>
            );
          })
        )}
      </div>
    </div>
  );
}
