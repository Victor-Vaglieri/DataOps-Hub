"use client";

import * as React from "react";
import { Clock, GitBranch, RefreshCw } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { fetchPipelines, type PipelineItem } from "@/lib/api";

export default function PipelinesPage() {
  const [pipelines, setPipelines] = React.useState<PipelineItem[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  const loadPipelines = React.useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchPipelines();
      setPipelines(res.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Erro ao carregar pipelines.");
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void loadPipelines();
  }, [loadPipelines]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Pipelines</h1>
          <p className="mt-1 text-sm text-slate-600">
            Leitura ativa dos pipelines configurados (criação e execução via Worker entram nos
            Slices 2 e 3).
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Badge variant="info">Leitura Slice 1 · Execução Slice 3</Badge>
          <Button variant="outline" size="sm" onClick={() => void loadPipelines()}>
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

      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
        {loading ? (
          [1, 2, 3].map((idx) => (
            <div key={idx} className="h-44 animate-pulse rounded-xl bg-slate-200/70" />
          ))
        ) : pipelines.length === 0 ? (
          <Card className="md:col-span-2 lg:col-span-3">
            <CardContent className="p-8 text-center text-sm text-slate-500">
              Nenhum pipeline cadastrado no banco.
            </CardContent>
          </Card>
        ) : (
          pipelines.map((pipeline) => (
            <Card key={pipeline.id}>
              <CardHeader>
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <GitBranch className="h-4 w-4 text-slate-500" />
                    <CardTitle>{pipeline.name}</CardTitle>
                  </div>
                  <Badge variant={pipeline.is_active ? "success" : "secondary"}>
                    {pipeline.is_active ? "Ativo" : "Inativo"}
                  </Badge>
                </div>
                <CardDescription>{pipeline.description ?? "Sem descrição."}</CardDescription>
              </CardHeader>
              <CardContent className="space-y-2 text-xs text-slate-600">
                <div className="flex items-center justify-between">
                  <span className="text-slate-500">Fonte</span>
                  <span className="font-medium text-slate-900">
                    {pipeline.data_source_name ?? "—"} ({pipeline.source_type ?? "n/a"})
                  </span>
                </div>
                <div className="flex items-center justify-between">
                  <span className="flex items-center gap-1 text-slate-500">
                    <Clock className="h-3.5 w-3.5" /> Cron
                  </span>
                  <code className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-800">
                    {pipeline.schedule_cron ?? "manual"}
                  </code>
                </div>
              </CardContent>
            </Card>
          ))
        )}
      </div>
    </div>
  );
}
