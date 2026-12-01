"use client";

import * as React from "react";
import { AlertTriangle, CheckCircle2, RefreshCw } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { fetchIncidents, type IncidentItem } from "@/lib/api";
import { formatDateTime } from "@/lib/utils";

function severityBadge(severity: string): "danger" | "warning" | "info" | "secondary" {
  const normalized = severity.toLowerCase();
  if (normalized === "critical" || normalized === "high") return "danger";
  if (normalized === "medium") return "warning";
  if (normalized === "low") return "info";
  return "secondary";
}

export default function IncidentsPage() {
  const [incidents, setIncidents] = React.useState<IncidentItem[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  const loadIncidents = React.useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchIncidents();
      setIncidents(res.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Erro ao carregar incidentes.");
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void loadIncidents();
  }, [loadIncidents]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Incidentes</h1>
          <p className="mt-1 text-sm text-slate-600">
            Histórico de incidentes operacionais abertos e resolvidos (triagem e resolução Admin
            previstas no Slice 3).
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Badge variant="info">Leitura Slice 1 · Triagem Slice 3</Badge>
          <Button variant="outline" size="sm" onClick={() => void loadIncidents()}>
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            Atualizar
          </Button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      <div className="space-y-3">
        {loading ? (
          [1, 2, 3].map((idx) => (
            <div key={idx} className="h-28 animate-pulse rounded-xl bg-slate-200/70" />
          ))
        ) : incidents.length === 0 ? (
          <Card>
            <CardContent className="p-8 text-center text-sm text-slate-500">
              Nenhum incidente registrado.
            </CardContent>
          </Card>
        ) : (
          incidents.map((incident) => {
            const isOpen = incident.status.toLowerCase() === "open";
            return (
              <Card key={incident.id}>
                <CardHeader className="pb-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      {isOpen ? (
                        <AlertTriangle className="h-4 w-4 text-rose-600" />
                      ) : (
                        <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                      )}
                      <CardTitle>{incident.title}</CardTitle>
                    </div>
                    <div className="flex items-center gap-2">
                      <Badge variant={severityBadge(incident.severity)}>
                        {incident.severity.toUpperCase()}
                      </Badge>
                      <Badge variant={isOpen ? "danger" : "success"}>
                        {isOpen ? "ABERTO" : "RESOLVIDO"}
                      </Badge>
                    </div>
                  </div>
                  <CardDescription>{incident.description}</CardDescription>
                </CardHeader>
                <CardContent className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
                  <span>
                    Pipeline:{" "}
                    <strong className="text-slate-700">{incident.pipeline_name ?? "—"}</strong>
                  </span>
                  <span>Aberto em: {formatDateTime(incident.opened_at)}</span>
                  {incident.root_cause && (
                    <span className="w-full text-slate-700">
                      <strong>Causa raiz:</strong> {incident.root_cause}
                    </span>
                  )}
                </CardContent>
              </Card>
            );
          })
        )}
      </div>
    </div>
  );
}
