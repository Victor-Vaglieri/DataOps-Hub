import { Bot, ShieldCheck, Sparkles } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export default function AssistantPage() {
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Assistente IA</h1>
          <p className="mt-1 text-sm text-slate-600">
            Diagnóstico operacional de falhas e quarentena via <code>google-genai</code> (
            <code>gemini-2.5-flash</code>) com fallback determinístico <code>mock</code>.
          </p>
        </div>
        <Badge variant="info">Previsto no Slice 4</Badge>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader>
            <div className="flex items-center gap-2">
              <Sparkles className="h-5 w-5 text-slate-700" />
              <CardTitle>Provedor Oficial google-genai</CardTitle>
            </div>
            <CardDescription>Modelo padrão: gemini-2.5-flash · Fallback: mock</CardDescription>
          </CardHeader>
          <CardContent className="text-sm text-slate-600">
            No Slice 4, o Assistente IA lerá automaticamente logs estruturados, relatórios de
            qualidade e amostras da quarentena para propor causas raiz e correções de contrato
            Pandera, mantendo resposta determinística em modo <code>AI_PROVIDER=mock</code>.
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-5 w-5 text-slate-700" />
              <CardTitle>Auditoria e Rate Limiting</CardTitle>
            </div>
            <CardDescription>
              Tabelas <code>ai_audit_logs</code> e <code>rate_limit_windows</code> prontas na
              migração 0001.
            </CardDescription>
          </CardHeader>
          <CardContent className="text-sm text-slate-600">
            Todas as interações terão trilha persistida em PostgreSQL, redação de dados sensíveis e
            controle de cota por janela para evitar abuso em ambientes públicos.
          </CardContent>
        </Card>
      </div>

      <Card className="bg-slate-50/70">
        <CardContent className="flex items-center gap-3 p-5 text-sm text-slate-700">
          <Bot className="h-5 w-5 shrink-0 text-slate-500" />
          <span>
            A interface conversacional será ativada no Slice 4 sem alterar o contrato de banco ou
            autenticação estabelecido neste Slice 1.
          </span>
        </CardContent>
      </Card>
    </div>
  );
}
